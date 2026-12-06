"""Design-catalogue bakeries (Katrina-style): design search and quotes, quote requests,
unpublished delivery fees, no same-day outside some emirates, pickup only at shops."""
from __future__ import annotations

import json

import pytest

from bakery import catalog

DESIGNS = {
    "unicorn-pink": {"name": "UNICORN PINK CAKE", "themes": ["Cakes for Girls"], "price_1_5kg": 275.63, "extra_per_half_kg": 78.75},
    "spider-man": {"name": "SPIDER MAN CAKE", "themes": ["Superhero Cakes"], "price_1_5kg": 307.13, "extra_per_half_kg": None},
    "design-cake-104": {"name": "DESIGN CAKE 104", "themes": ["Cakes for Girls"], "price_1_5kg": None, "extra_per_half_kg": None},
}


@pytest.fixture(autouse=True)
def designs_bakery(monkeypatch):
    monkeypatch.setattr(catalog, "CUSTOM_CAKE", {"mode": "designs", "min_kg": 1.5, "max_kg": 15, "step_kg": 0.5,
                                                "servings_per_kg": 10, "lead_h": 48, "deposit_rate": 0.5, "rules": []})
    monkeypatch.setattr(catalog, "DESIGN_CAKES", DESIGNS)
    monkeypatch.setattr(catalog, "CUSTOM_PIE", {})
    monkeypatch.setattr(catalog, "DELIVERY_RULES", {**catalog.DELIVERY_RULES, "fee": None, "custom_order_fee": None})
    areas = dict(catalog.DELIVERY_AREAS)
    areas["al nahda sharjah"] = {"branch": "shj-majaz", "emirate": "Sharjah", "eta_min": None, "aliases": []}
    monkeypatch.setattr(catalog, "DELIVERY_AREAS", areas)
    branches = dict(catalog.BRANCHES)
    branches["kiosk-mall"] = {**branches["dxb-deira"], "name": "Kiosk", "pickup": False}
    monkeypatch.setattr(catalog, "BRANCHES", branches)


def run(tb, name, args):
    out, err = tb.run(name, args)
    return json.loads(out), err


def test_find_designs(toolbox):
    out, err = run(toolbox, "find_cake_designs", {"query": "spiderman"})  # "spider man" in the catalogue
    assert not err and out["designs"][0]["design_id"] == "spider-man"
    out, _ = run(toolbox, "find_cake_designs", {"query": "pink girl"})
    assert out["designs"][0]["design_id"] == "unicorn-pink"  # priced designs first
    out, _ = run(toolbox, "find_cake_designs", {"query": "tractor"})
    assert out["found"] == 0 and "Superhero Cakes" in out["themes"]


def test_design_quote_with_extra_weight(toolbox):
    out, err = run(toolbox, "quote_custom_order", {"product": "cake", "design_id": "unicorn-pink", "weight_kg": 2.3})
    assert not err and out["weight_kg"] == 2.5 and out["servings"] == 25
    assert out["price"] == round(275.63 + 2 * 78.75, 2) and out["deposit"] == round(out["price"] / 2, 2)
    assert out["earliest_ready_at"] == "2026-12-08T10:00" and not out["quote_required"]


def test_design_quote_rules(toolbox):
    out, err = run(toolbox, "quote_custom_order", {"product": "cake", "design_id": "unicorn-pink", "weight_kg": 1})
    assert err and "1.5 kg" in out["error"]
    out, _ = run(toolbox, "quote_custom_order", {"product": "cake", "design_id": "spider-man", "weight_kg": 2})
    assert out["price"] is None and out["quote_required"] and "2.0 kg" in out["price_note"]
    out, _ = run(toolbox, "quote_custom_order", {"product": "cake", "weight_kg": 1.5, "design_notes": "my photo"})
    assert out["quote_required"] and out["design_name"] == "caller's own design"
    out, err = run(toolbox, "quote_custom_order", {"product": "pie", "pie_flavor": "apple", "pie_size": "9 inch"})
    assert err and "don't make custom pies" in out["error"]


ORDER = {"customer_name": "Fatima", "phone": "050 123 4567", "payment_method": "cash_on_delivery", "caller_confirmed": True}


def test_quote_request_order(toolbox, db):
    out, err = run(toolbox, "place_custom_order", {**ORDER, "fulfilment": "pickup", "branch_id": "dxb-deira",
                                                   "spec": {"product": "cake", "design_id": "design-cake-104", "weight_kg": 2},
                                                   "ready_at": "2026-12-09T16:00"})
    assert not err and out["status"] == "quote request" and "total" not in out
    saved = db.get_order(out["order_code"])
    assert saved["total"] == 0 and "PRICE TO BE QUOTED" in saved["notes"]


def test_unknown_delivery_fee(toolbox, db):
    out, _ = run(toolbox, "price_items", {"items": [{"item_id": "cake-choc", "quantity": 1}], "fulfilment": "delivery"})
    assert out["delivery_fee"].startswith("confirmed by the team") and out["total_before_delivery"] == 95
    out, err = run(toolbox, "place_order", {**ORDER, "fulfilment": "delivery", "area": "JLT", "address": "Tower 1, flat 2",
                                            "items": [{"item_id": "cake-choc", "quantity": 1}]})
    assert not err and "total" not in out and out["items_total"] == 95
    assert db.get_order(out["order_code"])["notes"] == "Delivery fee to be confirmed"


def test_no_same_day_outside_dubai(toolbox):
    out, _ = run(toolbox, "check_delivery_area", {"area": "Al Nahda", "emirate": "Sharjah"})
    assert out["emirate"] == "Sharjah" and out["same_day_asap"].startswith("not available")
    base = {**ORDER, "fulfilment": "delivery", "area": "Al Nahda", "emirate": "Sharjah", "address": "Villa 3",
            "items": [{"item_id": "kunafa-tray", "quantity": 1}]}
    out, err = run(toolbox, "place_order", base)
    assert err and "Same-day delivery isn't available" in out["error"]
    out, err = run(toolbox, "place_order", {**base, "scheduled_for": "2026-12-07T12:00"})
    assert not err


def test_pickup_only_at_shops(toolbox):
    out, err = run(toolbox, "place_order", {**ORDER, "fulfilment": "pickup", "branch_id": "kiosk-mall",
                                            "items": [{"item_id": "croissant", "quantity": 1}]})
    assert err and "kiosk-mall" not in out["error"]


def test_real_katrina_catalog_file():
    """The committed catalog must load and be internally consistent."""
    path = catalog.os.path.join(catalog.os.path.dirname(catalog.__file__), "data", "catalog.json")
    d = json.load(open(path, encoding="utf-8"))
    assert len(d["menu"]) > 100 and len(d["design_cakes"]) > 100 and d["demo_notice"]
    assert all(a["branch"] in d["branches"] for a in d["delivery_areas"].values())
    assert all(isinstance(m["price"], (int, float)) and m["price"] > 0 for m in d["menu"].values())
    assert all(m["cat"] in d["category_titles"] for m in d["menu"].values())
