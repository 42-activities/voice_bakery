"""Access control and spend limits for running the demo on the public internet.

- Staff pages and APIs (orders hold customer names, phones, addresses) need HTTP Basic
  auth. With no STAFF_PASSWORD set they are disabled, unless BAKERY_OPEN_ADMIN=1 (local dev).
- Starting a call needs DEMO_ACCESS_CODE when it is set, so strangers can't spend API credit.
- Rate limits per client IP, per call, and a global daily cap on model turns.
"""
from __future__ import annotations

import os
import secrets
import threading
import time
from collections import defaultdict, deque
from typing import Optional

from fastapi import Depends, Header, HTTPException, Request
from fastapi.security import HTTPBasic, HTTPBasicCredentials


def _int_env(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


STAFF_USER = os.environ.get("STAFF_USER", "staff")
STAFF_PASSWORD = os.environ.get("STAFF_PASSWORD", "")
OPEN_ADMIN = os.environ.get("BAKERY_OPEN_ADMIN") == "1"
DEMO_ACCESS_CODE = os.environ.get("DEMO_ACCESS_CODE", "")
TRUST_PROXY = os.environ.get("TRUST_PROXY") == "1"  # behind nginx: read X-Real-IP

CALLS_PER_IP_PER_HOUR = _int_env("CALLS_PER_IP_PER_HOUR", 10)
TURNS_PER_IP_PER_HOUR = _int_env("TURNS_PER_IP_PER_HOUR", 120)
TURNS_PER_CALL = _int_env("TURNS_PER_CALL", 40)
DAILY_TURN_BUDGET = _int_env("DAILY_TURN_BUDGET", 1000)
MAX_ACTIVE_CALLS = _int_env("MAX_ACTIVE_CALLS", 50)
MAX_UTTERANCE_CHARS = _int_env("MAX_UTTERANCE_CHARS", 600)
TTS_CHARS_PER_CALL = _int_env("TTS_CHARS_PER_CALL", 6000)
TTS_DAILY_CHAR_BUDGET = _int_env("TTS_DAILY_CHAR_BUDGET", 100000)

_basic = HTTPBasic(auto_error=False, realm="Bakery staff")


def require_staff(creds: Optional[HTTPBasicCredentials] = Depends(_basic)) -> None:
    if OPEN_ADMIN and not STAFF_PASSWORD:
        return
    if not STAFF_PASSWORD:
        raise HTTPException(503, "Staff area disabled: set STAFF_PASSWORD")
    ok = creds is not None and secrets.compare_digest(creds.username.encode(), STAFF_USER.encode()) \
        and secrets.compare_digest(creds.password.encode(), STAFF_PASSWORD.encode())
    if not ok:
        raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate": 'Basic realm="Bakery staff"'})


def require_access_code(x_access_code: str = Header(default="")) -> None:
    if DEMO_ACCESS_CODE and not secrets.compare_digest(x_access_code.encode(), DEMO_ACCESS_CODE.encode()):
        raise HTTPException(403, "Wrong or missing access code")


def client_ip(request: Request) -> str:
    if TRUST_PROXY:
        ip = request.headers.get("x-real-ip")
        if ip:
            return ip
    return request.client.host if request.client else "unknown"


class SlidingWindow:
    """At most `limit` events per `window` seconds for each key."""

    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self._events: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            q = self._events[key]
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True


calls_per_ip = SlidingWindow(CALLS_PER_IP_PER_HOUR, 3600)
turns_per_ip = SlidingWindow(TURNS_PER_IP_PER_HOUR, 3600)
daily_turns = SlidingWindow(DAILY_TURN_BUDGET, 86400)


class Budget:
    """At most `limit` units (e.g. characters) per `window` seconds for each key."""

    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self._events: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def take(self, key: str, amount: int) -> bool:
        now = time.time()
        with self._lock:
            q = self._events[key]
            while q and q[0][0] <= now - self.window:
                q.popleft()
            if sum(a for _, a in q) + amount > self.limit:
                return False
            q.append((now, amount))
            return True

    def refund(self, key: str, amount: int) -> None:
        with self._lock:
            self._events[key].append((time.time(), -amount))


daily_tts_chars = Budget(TTS_DAILY_CHAR_BUDGET, 86400)
