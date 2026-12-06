from __future__ import annotations

import json

import pytest

from bakery import catalog
from bakery.tools import ToolError, normalize_uae_phone


def run(tb, name, args):
    out, err = tb.run(name, args)
    return json.loads(out), err


@pytest.mark.parametrize("raw", ["050 123 4567", "+971 50 123 4567", "00971501234567", "971501234567", "0501234567"])
def test_phone_normalization(raw):
    assert normalize_uae_phone(raw) == "+971501234567"


def test_landline_and_invalid_phone():
    assert normalize_uae_phone("04 123 4567") == "+97141234567"
    with pytest.raises(ToolError):
        normalize_uae_phone("12345")


@pytest.mark.parametrize("said,branch", [("JLT", "dxb-marina"), ("النهدة", "shj-majaz"), ("reem island", "auh-khalidiya"),
                                         ("Deira, near the clock tower", "dxb-deira")])
def test_area_matching(said, branch):
    assert catalog.find_area(said)[1]["branch"] == branch


def test_unknown_area(toolbox):
    out, err = run(toolbox, "check_delivery_area", {"area": "Fujairah"})
    assert not err and out["served"] is False


def test_price_items_fees_and_minimum(toolbox):
    out, _ = run(toolbox, "price_items", {"items": [{"item_id": "croissant", "quantity": 2}], "fulfilment": "delivery"})
    assert out["subtotal"] == 18 and "below_minimum" in out
    out, _ = run(toolbox, "price_items", {"items": [{"item_id": "cake-choc", "quantity": 1}], "fulfilment": "delivery"})
    assert out["delivery_fee"] == 15 and out["total"] == 110
    out, _ = run(toolbox, "price_items", {"items": [{"item_id": "kunafa-tray", "quantity": 2}], "fulfilment": "delivery"})
    assert out["delivery_fee"] == 0 and out["total"] == 240


def test_unknown_item_is_error(toolbox):
    out, err = run(toolbox, "price_items", {"items": [{"item_id": "pizza", "quantity": 1}], "fulfilment": "pickup"})
    assert err and "pizza" in out["error"]


def test_cake_quote(toolbox):
    out, err = run(toolbox, "quote_custom_order", {"product": "cake", "weight_kg": 3, "tiers": 2, "flavor": "Chocolate",
                                                   "design_style": "fondant_figures", "eggless": True})
    assert not err
    # 3kg*110 + eggless 3*20 + 2 tiers 100 + fondant 80
    assert out["price"] == 570 and out["deposit"] == 285 and out["servings"] == 24
    assert out["lead_time_hours"] == 72 and out["earliest_ready_at"] == "2026-12-09T10:00"


def test_cake_quote_rules(toolbox):
    out, err = run(toolbox, "quote_custom_order", {"product": "cake", "weight_kg": 2, "tiers": 2, "flavor": "vanilla"})
    assert err and "at least 3 kg" in out["error"]
    out, err = run(toolbox, "quote_custom_order", {"product": "cake", "weight_kg": 2, "flavor": "bubblegum"})
    assert err and "isn't available" in out["error"]
    out, err = run(toolbox, "quote_custom_order", {"product": "cake", "flavor": "vanilla"})
    assert err and "weight_kg" in out["error"]


def test_pie_quote(toolbox):
    out, err = run(toolbox, "quote_custom_order", {"product": "pie", "pie_flavor": "chicken and mushroom", "pie_size": "12 inch", "quantity": 2})
    assert not err and out["price"] == 280 and out["earliest_ready_at"] == "2026-12-07T10:00"


ORDER = {
    "customer_name": "Fatima", "phone": "050 123 4567", "fulfilment": "delivery", "area": "JLT",
    "address": "Cluster D, Lake View Tower, flat 1203, near the metro", "payment_method": "cash_on_delivery",
    "items": [{"item_id": "cake-date", "quantity": 1}, {"item_id": "luqaimat", "quantity": 2}],
}


def test_place_order_requires_confirmation(toolbox, db):
    out, err = run(toolbox, "place_order", {**ORDER, "caller_confirmed": False})
    assert err and "read the full order back" in json.dumps(out)
    assert db.list_orders() == []


def test_place_order_delivery(toolbox, db):
    out, err = run(toolbox, "place_order", {**ORDER, "caller_confirmed": True})
    assert not err and out["order_code"] == "B1001" and out["total"] == 160  # 110+50, free delivery
    saved = db.get_order("b1001")
    assert saved["branch_id"] == "dxb-marina" and saved["phone"] == "+971501234567" and saved["scheduled_for"] is None


def test_place_order_schedule_window(toolbox):
    out, err = run(toolbox, "place_order", {**ORDER, "caller_confirmed": True, "scheduled_for": "2026-12-07T23:30"})
    assert err and "between" in out["error"]
    out, err = run(toolbox, "place_order", {**ORDER, "caller_confirmed": True, "scheduled_for": "2026-12-07T09:00"})
    assert not err and "Monday 07 December 09:00" in out["timing"]


def test_place_order_pickup_needs_branch(toolbox):
    out, err = run(toolbox, "place_order", {**ORDER, "fulfilment": "pickup", "caller_confirmed": True})
    assert err and "branch_id" in out["error"]


CUSTOM = {
    "customer_name": "Ravi", "phone": "+971 55 765 4321", "fulfilment": "pickup", "branch_id": "shj-majaz",
    "payment_method": "card_on_delivery",
    "spec": {"product": "cake", "weight_kg": 2, "flavor": "red velvet", "filling": "salted caramel",
             "design_style": "simple", "message_on_cake": "Happy Birthday Anya"},
}


def test_custom_order_too_early_then_ok(toolbox, db):
    out, err = run(toolbox, "place_custom_order", {**CUSTOM, "ready_at": "2026-12-07T18:00", "caller_confirmed": True})
    assert err and "earliest" in out["error"]
    out, err = run(toolbox, "place_custom_order", {**CUSTOM, "ready_at": "2026-12-08T18:00", "caller_confirmed": True})
    assert not err and out["total"] == 230 and out["deposit_due"] == 115
    saved = db.get_order(out["order_code"])
    assert saved["kind"] == "custom" and saved["custom"]["spec"]["message_on_cake"] == "Happy Birthday Anya"


def test_lookup_and_callback(toolbox):
    run(toolbox, "place_order", {**ORDER, "caller_confirmed": True})
    out, _ = run(toolbox, "lookup_orders", {"phone": "0501234567"})
    assert out["found"] and out["orders"][0]["status"] == "new"
    out, err = run(toolbox, "request_callback", {"phone": "0501234567", "reason": "Cake arrived damaged"})
    assert not err and out["callback_id"] == 1


def test_extra_fields_rejected(toolbox):
    out, err = run(toolbox, "check_delivery_area", {"area": "JLT", "discount": 50})
    assert err and out["error"] == "invalid input"
