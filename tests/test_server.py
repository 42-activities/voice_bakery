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
