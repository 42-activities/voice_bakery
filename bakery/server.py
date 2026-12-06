"""FastAPI app: browser call simulator (/), staff dashboard (/admin) and their JSON APIs.

Run:  uvicorn bakery.server:app --reload
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel

from . import catalog as C
from . import security as sec
from . import tts
from .agent import BakeryAgent
from .db import ORDER_STATUSES, Database
from .prompts import GREETINGS
from .tools import Toolbox, ToolError, normalize_uae_phone

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
STATIC = Path(__file__).parent / "static"
SESSION_IDLE_SECONDS = 30 * 60

app = FastAPI(title=f"{C.BAKERY_NAME} voice agent", docs_url=None, redoc_url=None, openapi_url=None)
staff = [Depends(sec.require_staff)]
db = Database()


class _Session:
    def __init__(self, agent: BakeryAgent):
        self.agent = agent
        self.lock = threading.Lock()  # one turn at a time per call
        self.last_used = time.time()
        self.turns = 0
        self.tts_chars = 0


_sessions: dict[str, _Session] = {}
_sessions_lock = threading.Lock()


def _gc_sessions() -> None:
    cutoff = time.time() - SESSION_IDLE_SECONDS
    with _sessions_lock:
        for sid in [s for s, v in _sessions.items() if v.last_used < cutoff]:
            del _sessions[sid]


# ----------------------------------------------------------------------- pages
@app.get("/")
def call_page():
    return FileResponse(STATIC / "call.html")


@app.get("/api/public")
def public_info():
    return {"bakery": C.BAKERY_NAME, "demo_notice": C.DEMO_NOTICE}


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/admin", dependencies=staff)
def admin_page():
    return FileResponse(STATIC / "admin.html")


# ------------------------------------------------------------------- call API
class StartCall(BaseModel):
    language: str = "en"
    caller_phone: Optional[str] = None


class Turn(BaseModel):
    text: str


@app.post("/api/calls", dependencies=[Depends(sec.require_access_code)])
def start_call(body: StartCall, request: Request):
    _gc_sessions()
    if len(_sessions) >= sec.MAX_ACTIVE_CALLS:
        raise HTTPException(503, "Too many calls in progress, try again in a few minutes")
    if not sec.calls_per_ip.hit(sec.client_ip(request)):
        raise HTTPException(429, "Too many calls from your address, try again later")
    lang = body.language if body.language in GREETINGS else "en"
    phone = None
    if body.caller_phone:
        try:
            phone = normalize_uae_phone(body.caller_phone)
        except ToolError as e:
            raise HTTPException(400, str(e))
    agent = BakeryAgent(Toolbox(db, language=lang), caller_phone=phone, language=lang)
    sid = uuid.uuid4().hex
    with _sessions_lock:
        _sessions[sid] = _Session(agent)
    return {"call_id": sid, "greeting": GREETINGS[lang], "language": lang,
            "voice": "neural" if tts.enabled() else "browser"}


@app.post("/api/calls/{call_id}/turns")
def take_turn(call_id: str, body: Turn, request: Request):
    session = _sessions.get(call_id)
    if not session:
        raise HTTPException(404, "call not found or expired")
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "empty utterance")
    if len(text) > sec.MAX_UTTERANCE_CHARS:
        raise HTTPException(413, "utterance too long")
    if session.turns >= sec.TURNS_PER_CALL:
        raise HTTPException(429, "This call has reached its length limit, please start a new call")
    if not sec.turns_per_ip.hit(sec.client_ip(request)):
        raise HTTPException(429, "Too many requests from your address, try again later")
    if not sec.daily_turns.hit("global"):
        raise HTTPException(503, "The demo has reached its daily limit, please try again tomorrow")
    if not session.lock.acquire(blocking=False):
        raise HTTPException(409, "the agent is still answering the previous utterance")
    session.turns += 1

    def events():  # newline-delimited JSON, streamed as the agent speaks
        try:
            for ev in session.agent.respond(text):
                yield json.dumps(ev, ensure_ascii=False, default=str) + "\n"
            yield json.dumps({"type": "done"}) + "\n"
        finally:
            session.last_used = time.time()
            session.lock.release()

    return StreamingResponse(events(), media_type="application/x-ndjson")


class SpeakRequest(BaseModel):
    text: str
    lang: Optional[str] = None
    previous_text: Optional[str] = None


@app.post("/api/calls/{call_id}/speech")
def speech(call_id: str, body: SpeakRequest):
    """Audio for one sentence of the agent's reply (ElevenLabs, streamed as MP3)."""
    if not tts.enabled():
        raise HTTPException(404, "neural voice not configured")
    session = _sessions.get(call_id)
    if not session:
        raise HTTPException(404, "call not found or expired")
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "empty text")
    if len(text) > tts.MAX_CHARS_PER_REQUEST:
        raise HTTPException(413, "text too long")
    if session.tts_chars + len(text) > sec.TTS_CHARS_PER_CALL:
        raise HTTPException(429, "voice limit for this call reached")
    if not sec.daily_tts_chars.take("global", len(text)):
        raise HTTPException(429, "daily voice limit reached")
    session.tts_chars += len(text)
    session.last_used = time.time()
    try:
        resp = tts.stream(text, body.lang, body.previous_text)
    except (tts.TTSError, tts.httpx.HTTPError) as e:
        logging.getLogger(__name__).warning("tts failed: %s", e)
        session.tts_chars -= len(text)
        sec.daily_tts_chars.refund("global", len(text))
        if isinstance(e, tts.TTSError) and e.quota:
            raise HTTPException(429, "voice quota exhausted")
        if isinstance(e, tts.TTSError) and e.permanent:
            raise HTTPException(503, "voice service rejected the request (check key and voice)")
        raise HTTPException(502, "voice service unavailable")
    return StreamingResponse(resp.iter_bytes(), media_type="audio/mpeg", background=BackgroundTask(resp.close))


@app.delete("/api/calls/{call_id}")
def end_call(call_id: str):
    with _sessions_lock:
        _sessions.pop(call_id, None)
    return {"ok": True}


# ------------------------------------------------------------------ staff API
@app.get("/api/meta", dependencies=staff)
def meta():
    return {
        "bakery": C.BAKERY_NAME,
        "branches": {k: v["name"] for k, v in C.BRANCHES.items()},
        "statuses": ORDER_STATUSES,
    }


@app.get("/api/orders", dependencies=staff)
def list_orders(branch: Optional[str] = None, status: Optional[str] = None):
    return db.list_orders(branch_id=branch or None, status=status or None)


class StatusUpdate(BaseModel):
    status: str


@app.patch("/api/orders/{code}", dependencies=staff)
def update_order(code: str, body: StatusUpdate):
    try:
        order = db.set_status(code, body.status)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not order:
        raise HTTPException(404, "order not found")
    return order


@app.get("/api/callbacks", dependencies=staff)
def list_callbacks():
    return db.list_callbacks()


@app.patch("/api/callbacks/{callback_id}", dependencies=staff)
def update_callback(callback_id: int, body: StatusUpdate):
    if body.status not in ("open", "done"):
        raise HTTPException(400, "status must be open or done")
    db.set_callback_status(callback_id, body.status)
    return {"ok": True}
