from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from bakery import security as sec
from bakery import server
from bakery.agent import BakeryAgent
from tests.conftest import FakeClient, message, text_block

CODE = {"X-Access-Code": "letmein"}
STAFF = ("staff", "pw")


@pytest.fixture
def client(monkeypatch, db):
    monkeypatch.setattr(server, "db", db)
    monkeypatch.setattr(server, "_sessions", {})
    monkeypatch.setattr(sec, "STAFF_PASSWORD", "pw")
    monkeypatch.setattr(sec, "DEMO_ACCESS_CODE", "letmein")
    monkeypatch.setattr(sec, "calls_per_ip", sec.SlidingWindow(3, 3600))
    monkeypatch.setattr(sec, "turns_per_ip", sec.SlidingWindow(100, 3600))
    monkeypatch.setattr(sec, "daily_turns", sec.SlidingWindow(100, 86400))
    fake = FakeClient([message(text_block("Sure. What would you like?")) for _ in range(5)])
    monkeypatch.setattr(server, "BakeryAgent", lambda toolbox, **kw: BakeryAgent(toolbox, client=fake, **kw))
    return TestClient(server.app)


def test_call_flow(client):
    r = client.post("/api/calls", json={"language": "hi", "caller_phone": "050 123 4567"}, headers=CODE)
    assert r.status_code == 200 and "शुक्रिया" in r.json()["greeting"]
    call_id = r.json()["call_id"]
    r = client.post(f"/api/calls/{call_id}/turns", json={"text": "I want a cake"})
    events = [json.loads(line) for line in r.text.splitlines()]
    assert events[0] == {"type": "text", "delta": "Sure. What would you like?"} and events[-1]["type"] == "done"
    assert client.post("/api/calls/nope/turns", json={"text": "hi"}).status_code == 404
    assert client.post(f"/api/calls/{call_id}/turns", json={"text": "x" * 5000}).status_code == 413


def test_access_code_required(client):
    assert client.post("/api/calls", json={}).status_code == 403
    assert client.post("/api/calls", json={}, headers={"X-Access-Code": "guess"}).status_code == 403


def test_calls_rate_limited(client):
    codes = [client.post("/api/calls", json={}, headers=CODE).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_turns_per_call_limit(client, monkeypatch):
    monkeypatch.setattr(sec, "TURNS_PER_CALL", 1)
    call_id = client.post("/api/calls", json={}, headers=CODE).json()["call_id"]
    assert client.post(f"/api/calls/{call_id}/turns", json={"text": "hi"}).status_code == 200
    assert client.post(f"/api/calls/{call_id}/turns", json={"text": "hi"}).status_code == 429


def test_bad_caller_id(client):
    assert client.post("/api/calls", json={"caller_phone": "123"}, headers=CODE).status_code == 400


def test_staff_auth(client, monkeypatch):
    for path in ("/admin", "/api/orders", "/api/callbacks", "/api/meta"):
        assert client.get(path).status_code == 401
        assert client.get(path, auth=("staff", "wrong")).status_code == 401
        assert client.get(path, auth=STAFF).status_code == 200
    monkeypatch.setattr(sec, "STAFF_PASSWORD", "")
    assert client.get("/api/orders", auth=STAFF).status_code == 503  # no password = disabled
    assert client.get("/").status_code == 200 and client.get("/healthz").status_code == 200
    assert client.get("/docs").status_code == 404


def test_admin_endpoints(client, db):
    db.create_order(kind="standard", fulfilment="pickup", branch_id="dxb-deira", customer_name="A", phone="+971501234567",
                    items=[], subtotal=10, total=10, payment_method="cash_on_delivery")
    assert client.get("/api/orders?branch=dxb-deira", auth=STAFF).json()[0]["code"] == "B1001"
    assert client.patch("/api/orders/B1001", json={"status": "ready"}, auth=STAFF).json()["status"] == "ready"
    assert client.patch("/api/orders/B1001", json={"status": "eaten"}, auth=STAFF).status_code == 400
    assert client.patch("/api/orders/B1001", json={"status": "ready"}).status_code == 401


@pytest.fixture
def fake_elevenlabs(monkeypatch):
    from bakery import tts
    import httpx
    seen = []

    def handler(req):
        seen.append(req)
        if b"FAIL" in req.content:
            return httpx.Response(401, json={"detail": "bad key"})
        return httpx.Response(200, content=b"ID3fake-mp3", headers={"content-type": "audio/mpeg"})

    monkeypatch.setattr(tts, "API_KEY", "xi-test")
    monkeypatch.setattr(tts, "VOICE_ID", "voice123")
    monkeypatch.setattr(tts, "_client", httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(sec, "daily_tts_chars", sec.Budget(1000, 86400))
    return seen


def test_speech_proxy(client, fake_elevenlabs):
    call = client.post("/api/calls", json={"language": "ar"}, headers=CODE).json()
    assert call["voice"] == "neural"
    r = client.post(f"/api/calls/{call['call_id']}/speech", json={"text": "أهلاً وسهلاً", "lang": "ar", "previous_text": "Hi"})
    assert r.status_code == 200 and r.content == b"ID3fake-mp3" and r.headers["content-type"] == "audio/mpeg"
    req = fake_elevenlabs[0]
    body = json.loads(req.content)
    assert req.url.path == "/v1/text-to-speech/voice123/stream" and req.headers["xi-api-key"] == "xi-test"
    assert body["language_code"] == "ar" and body["previous_text"] == "Hi" and body["model_id"] == "eleven_v4_turbo"


def test_speech_limits_and_errors(client, fake_elevenlabs, monkeypatch):
    cid = client.post("/api/calls", json={}, headers=CODE).json()["call_id"]
    assert client.post("/api/calls/nope/speech", json={"text": "hi"}).status_code == 404
    assert client.post(f"/api/calls/{cid}/speech", json={"text": "x" * 600}).status_code == 413
    assert client.post(f"/api/calls/{cid}/speech", json={"text": "FAIL"}).status_code == 503
    monkeypatch.setattr(sec, "TTS_CHARS_PER_CALL", 10)
    assert client.post(f"/api/calls/{cid}/speech", json={"text": "more than ten chars"}).status_code == 429


def test_speech_disabled_without_key(client):
    call = client.post("/api/calls", json={}, headers=CODE).json()
    assert call["voice"] == "browser"
    assert client.post(f"/api/calls/{call['call_id']}/speech", json={"text": "hi"}).status_code == 404


def test_russian_call(client):
    r = client.post("/api/calls", json={"language": "ru"}, headers=CODE)
    assert r.json()["language"] == "ru" and "Чем могу помочь" in r.json()["greeting"]


def test_public_info_and_demo_notice(client, monkeypatch):
    from bakery import catalog
    monkeypatch.setattr(catalog, "DEMO_NOTICE", "Demo, not affiliated")
    assert client.get("/api/public").json()["demo_notice"] == "Demo, not affiliated"


def test_speech_retries_when_busy_and_reports_quota(client, monkeypatch):
    import httpx
    from bakery import tts
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        text = json.loads(request.content)["text"]
        if text == "quota":
            return httpx.Response(401, json={"detail": {"status": "quota_exceeded"}})
        if calls["n"] < 3:  # concurrency limit twice, then fine
            return httpx.Response(429, json={"detail": {"status": "too_many_concurrent_requests"}})
        return httpx.Response(200, content=b"mp3")

    monkeypatch.setattr(tts, "_client", httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(tts, "API_KEY", "k"); monkeypatch.setattr(tts, "VOICE_ID", "v")
    monkeypatch.setattr(tts, "RETRY_DELAYS", (0, 0, 0))
    cid = client.post("/api/calls", json={"language": "en"}, headers=CODE).json()["call_id"]
    r = client.post(f"/api/calls/{cid}/speech", json={"text": "hello"})
    assert r.status_code == 200 and r.content == b"mp3" and calls["n"] == 3
    calls["n"] = 10
    r = client.post(f"/api/calls/{cid}/speech", json={"text": "quota"})
    assert r.status_code == 429 and calls["n"] == 11  # no retry on quota
    calls["n"] = 0
    monkeypatch.setattr(tts, "RETRY_DELAYS", ())
    assert client.post(f"/api/calls/{cid}/speech", json={"text": "busy"}).status_code == 502  # transient: page retries
