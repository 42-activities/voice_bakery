from __future__ import annotations

import anthropic
import httpx

from bakery.agent import BakeryAgent
from tests.conftest import FakeClient, message, text_block, tool_block


def texts(events):
    return "".join(e["delta"] for e in events if e["type"] == "text")


def test_tool_loop(toolbox):
    client = FakeClient([
        message(text_block("Let me check. "), tool_block("check_delivery_area", {"area": "JLT"})),
        message(text_block("Yes, we deliver to JLT in about 35 minutes.")),
    ])
    agent = BakeryAgent(toolbox, client=client, caller_phone="+971501234567", language="en")
    events = list(agent.respond("Do you deliver to JLT?"))
    assert texts(events) == "Let me check. Yes, we deliver to JLT in about 35 minutes."
    result = next(e for e in events if e["type"] == "tool_result")
    assert '"served": true' in result["result"] and not result["is_error"]
    # history: user, assistant(tool_use), user(tool_result), assistant(text)
    assert [m["role"] for m in agent.messages] == ["user", "assistant", "user", "assistant"]
    assert agent.messages[2]["content"][0]["tool_use_id"] == "tu_1"
    req = client.requests[0]
    assert req["model"] == "claude-opus-5-5" and req["thinking"] == {"type": "adaptive"}
    assert req["fallbacks"] == "default" and all(t["eager_input_streaming"] for t in req["tools"])
    assert "+971501234567" in req["system"][1]["text"]


def test_tool_error_is_reported(toolbox):
    client = FakeClient([
        message(tool_block("price_items", {"items": [{"item_id": "pizza", "quantity": 1}], "fulfilment": "pickup"})),
        message(text_block("Sorry, we don't have pizza.")),
    ])
    agent = BakeryAgent(toolbox, client=client)
    list(agent.respond("One pizza please"))
    assert agent.messages[2]["content"][0]["is_error"] is True


def test_api_failure_rolls_back(toolbox):
    err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    client = FakeClient([err, message(text_block("Hello again."))])
    agent = BakeryAgent(toolbox, client=client, language="ar")
    events = list(agent.respond("مرحبا"))
    assert events[0]["type"] == "error" and "تقنية" in texts(events)
    assert agent.messages == []  # rolled back, history stays valid
    assert texts(agent.respond("مرحبا")) == "Hello again."


def test_failure_after_order_keeps_history(toolbox, db):
    order = {"customer_name": "Ali", "phone": "0501234567", "fulfilment": "pickup", "branch_id": "dxb-deira",
             "payment_method": "cash_on_delivery", "items": [{"item_id": "kunafa-tray", "quantity": 1}], "caller_confirmed": True}
    err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    client = FakeClient([message(tool_block("place_order", order)), err])
    agent = BakeryAgent(toolbox, client=client)
    list(agent.respond("Yes, confirm"))
    assert len(db.list_orders()) == 1
    assert agent.messages[-1]["role"] == "assistant"  # order stays in history, never placed twice


def test_refusal_is_declined_and_rolled_back(toolbox):
    client = FakeClient([message(stop_reason="refusal")])
    agent = BakeryAgent(toolbox, client=client)
    events = list(agent.respond("something off-policy"))
    assert "team member" in texts(events) and agent.messages == []


def test_russian_apology_on_failure(toolbox):
    err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    agent = BakeryAgent(toolbox, client=FakeClient([err]), language="ru")
    assert "Извините" in texts(agent.respond("Здравствуйте"))
