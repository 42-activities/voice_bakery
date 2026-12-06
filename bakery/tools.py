"""Tools the voice agent can call: delivery-area check, pricing, quotes, orders, callbacks.

All money math and business rules live here, never in the model: the model collects
details from the caller and the tools compute prices, check rules and save orders.
Tool inputs are validated with pydantic before anything runs.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta
from typing import Any, Callable, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import catalog as C
from .db import DUBAI_TZ, Database, now_dubai


class ToolError(Exception):
    """A business-rule problem the agent should explain to the caller."""


# ---------------------------------------------------------------------------- helpers
def normalize_uae_phone(raw: str) -> str:
    """'050 123 4567', '+971 50 123 4567', '00971501234567' -> '+971501234567'."""
    digits = re.sub(r"\D", "", raw or "")
    # Arabic-Indic digits arrive already converted by most STT engines; map just in case
    digits = digits.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    if digits.startswith("00971"):
        digits = digits[5:]
    elif digits.startswith("971"):
        digits = digits[3:]
    elif digits.startswith("0"):
        digits = digits[1:]
    if re.fullmatch(r"5[024568]\d{7}", digits) or re.fullmatch(r"[234679]\d{7}", digits):
        return "+971" + digits
    raise ToolError(f"'{raw}' is not a valid UAE phone number. Ask the caller to repeat it.")


def _aed(x: float) -> float:
    return round(x, 2)


def _join_notes(*parts: Optional[str]) -> Optional[str]:
    joined = "; ".join(p for p in parts if p)
    return joined or None


FEE_TBC = "confirmed by the team after the order (it depends on the district)"


def _delivery_fee(subtotal: float, fulfilment: str, custom: bool = False) -> Optional[float]:
    """Delivery fee in AED; None when the bakery hasn't published it (the team confirms it)."""
    r = C.DELIVERY_RULES
    if fulfilment == "pickup":
        return 0
    if custom and r.get("custom_order_fee") is not None:
        return r["custom_order_fee"]
    if subtotal >= r["free_over"]:
        return 0
    return r.get("fee")


def _parse_local(ts: str) -> datetime:
    try:
        dt = datetime.fromisoformat(ts.strip())
    except ValueError:
        raise ToolError(f"Could not read the time '{ts}'. Use the format YYYY-MM-DDTHH:MM (Dubai time).")
    return dt.replace(tzinfo=DUBAI_TZ) if dt.tzinfo is None else dt.astimezone(DUBAI_TZ)


def _within_window(dt: datetime) -> bool:
    start, end = C.DELIVERY_RULES["window"]
    return start <= dt.strftime("%H:%M") <= end


def _next_window_slot(dt: datetime) -> datetime:
    """Round up to the next half hour inside the delivery window."""
    dt = dt.replace(second=0, microsecond=0)
    if dt.minute not in (0, 30):
        dt += timedelta(minutes=30 - dt.minute % 30)
    start_h, start_m = map(int, C.DELIVERY_RULES["window"][0].split(":"))
    if dt.strftime("%H:%M") < C.DELIVERY_RULES["window"][0]:
        dt = dt.replace(hour=start_h, minute=start_m)
    elif dt.strftime("%H:%M") > C.DELIVERY_RULES["window"][1]:
        dt = (dt + timedelta(days=1)).replace(hour=start_h, minute=start_m)
    return dt


# ----------------------------------------------------------------------- input models
class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LineItem(_Strict):
    item_id: str
    quantity: int = Field(ge=1, le=100)


class CheckAreaInput(_Strict):
    area: str = Field(min_length=2)
    emirate: Optional[str] = None


class FindDesignsInput(_Strict):
    query: str = Field(min_length=2)
    theme: Optional[str] = None


class PriceItemsInput(_Strict):
    items: List[LineItem] = Field(min_length=1)
    fulfilment: Literal["delivery", "pickup"]


class CustomSpec(_Strict):
    product: Literal["cake", "pie"]
    # cake
    design_id: Optional[str] = None
    weight_kg: Optional[float] = None
    tiers: Optional[int] = 1
    flavor: Optional[str] = None
    filling: Optional[str] = None
    design_style: Optional[Literal["simple", "photo_print", "fondant_figures", "sculpted_3d"]] = None
    design_notes: Optional[str] = None
    message_on_cake: Optional[str] = None
    eggless: Optional[bool] = False
    sugar_free: Optional[bool] = False
    # pie
    pie_flavor: Optional[str] = None
    pie_size: Optional[Literal["9 inch", "12 inch"]] = None
    lattice_top: Optional[bool] = False
    quantity: Optional[int] = Field(default=1, ge=1, le=20)


class _OrderBase(_Strict):
    customer_name: str = Field(min_length=1)
    phone: str
    fulfilment: Literal["delivery", "pickup"]
    area: Optional[str] = None
    emirate: Optional[str] = None
    address: Optional[str] = None
    branch_id: Optional[str] = None
    payment_method: Literal["cash_on_delivery", "card_on_delivery", "payment_link"]
    notes: Optional[str] = None
    caller_confirmed: bool

    @field_validator("caller_confirmed")
    @classmethod
    def _must_confirm(cls, v: bool) -> bool:
        if not v:
            raise ValueError("read the full order back to the caller and get a clear yes before placing it")
        return v


class PlaceOrderInput(_OrderBase):
    items: List[LineItem] = Field(min_length=1)
    scheduled_for: Optional[str] = None


class PlaceCustomOrderInput(_OrderBase):
    spec: CustomSpec
    ready_at: str


class LookupInput(_Strict):
    order_code: Optional[str] = None
    phone: Optional[str] = None


class CallbackInput(_Strict):
    phone: str
    reason: str = Field(min_length=3)
    customer_name: Optional[str] = None
    branch_id: Optional[str] = None


# ------------------------------------------------------------------ tool definitions
_LINE_ITEMS_SCHEMA = {
    "type": "array",
    "minItems": 1,
    "items": {
        "type": "object",
        "properties": {
            "item_id": {"type": "string", "description": "Menu item id from the menu in the system prompt"},
            "quantity": {"type": "integer", "minimum": 1},
        },
        "required": ["item_id", "quantity"],
        "additionalProperties": False,
    },
}

_CUSTOM_SPEC_SCHEMA = {
    "type": "object",
    "properties": {
        "product": {"type": "string", "enum": ["cake", "pie"]},
        "design_id": {"type": "string", "description": "Cake only, when the bakery sells catalogue designs: the design_id from find_cake_designs. Omit for the caller's own design."},
        "weight_kg": {"type": "number", "description": "Cake only. Total weight in kg (about 8 servings per kg)."},
        "tiers": {"type": "integer", "enum": [1, 2, 3], "description": "Cake only."},
        "flavor": {"type": "string", "description": "Cake only. One of the custom cake flavors."},
        "filling": {"type": "string", "description": "Cake only. One of the custom cake fillings."},
        "design_style": {"type": "string", "enum": ["simple", "photo_print", "fondant_figures", "sculpted_3d"]},
        "design_notes": {"type": "string", "description": "Colours, theme, decorations, in English."},
        "message_on_cake": {"type": "string", "description": "Exact text to write, in the language/script the caller wants."},
        "eggless": {"type": "boolean"},
        "sugar_free": {"type": "boolean"},
        "pie_flavor": {"type": "string", "description": "Pie only."},
        "pie_size": {"type": "string", "enum": ["9 inch", "12 inch"], "description": "Pie only."},
        "lattice_top": {"type": "boolean", "description": "Pie only, sweet pies."},
        "quantity": {"type": "integer", "minimum": 1, "description": "Pie only. Number of identical pies."},
    },
    "required": ["product"],
    "additionalProperties": False,
}

_ORDER_COMMON = {
    "customer_name": {"type": "string"},
    "phone": {"type": "string", "description": "Caller's UAE phone number as they said it."},
    "fulfilment": {"type": "string", "enum": ["delivery", "pickup"]},
    "area": {"type": "string", "description": "Delivery only. Area name, as accepted by check_delivery_area."},
    "emirate": {"type": "string", "description": "Delivery only. The emirate, as confirmed by check_delivery_area."},
    "address": {"type": "string", "description": "Delivery only. Building/villa, flat number, street and a landmark."},
    "branch_id": {"type": "string", "description": "Pickup only. Branch id from the system prompt."},
    "payment_method": {"type": "string", "enum": C.PAYMENT_METHODS},
    "notes": {"type": "string", "description": "Anything else the kitchen or driver should know, in English."},
    "caller_confirmed": {"type": "boolean", "description": "True only after you read the whole order back and the caller said yes."},
}

TOOL_DEFINITIONS: list[dict] = [
    {
        "name": "check_delivery_area",
        "description": "Check whether we deliver to an area and which branch serves it. Call this as soon as the caller says where they are, before quoting delivery times.",
        "input_schema": {
            "type": "object",
            "properties": {
                "area": {"type": "string", "description": "Area or neighbourhood name, preferably in English (e.g. 'JLT', 'Al Nahda')."},
                "emirate": {"type": "string", "description": "Emirate, if known (e.g. 'Dubai', 'Sharjah'). Helps when a district name exists in several emirates."},
            },
            "required": ["area"],
            "additionalProperties": False,
        },
    },
    {
        "name": "price_items",
        "description": "Price a list of ready-made menu items, including delivery fee and the minimum-order check. Use this before telling the caller any total.",
        "input_schema": {
            "type": "object",
            "properties": {"items": _LINE_ITEMS_SCHEMA, "fulfilment": {"type": "string", "enum": ["delivery", "pickup"]}},
            "required": ["items", "fulfilment"],
            "additionalProperties": False,
        },
    },
    {
        "name": "quote_custom_order",
        "description": "Price a custom cake or custom pie and get its earliest possible ready time and deposit. Call it once you know the main choices; call it again when they change.",
        "input_schema": _CUSTOM_SPEC_SCHEMA,
    },
    {
        "name": "find_cake_designs",
        "description": "Search the bakery's catalogue of custom cake designs by what the caller describes (theme, character, occasion, colours). Returns design ids with prices for the base weight. Only for bakeries with a design catalogue.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Words in English, e.g. 'unicorn pink', 'football', 'baby shower boy', 'graduation'."},
                "theme": {"type": "string", "description": "Optional theme name from the list in the system prompt."},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "place_order",
        "description": "Place an order for ready-made menu items (delivery or pickup). Only after the caller confirmed the full read-back.",
        "input_schema": {
            "type": "object",
            "properties": {
                **_ORDER_COMMON,
                "items": _LINE_ITEMS_SCHEMA,
                "scheduled_for": {"type": "string", "description": "Omit for ASAP. Otherwise Dubai local time, YYYY-MM-DDTHH:MM."},
            },
            "required": ["customer_name", "phone", "fulfilment", "items", "payment_method", "caller_confirmed"],
            "additionalProperties": False,
        },
    },
    {
        "name": "place_custom_order",
        "description": "Place a custom cake or pie order. Only after quoting it and after the caller confirmed the full read-back. The deposit link is sent by SMS automatically.",
        "input_schema": {
            "type": "object",
            "properties": {
                **_ORDER_COMMON,
                "spec": _CUSTOM_SPEC_SCHEMA,
                "ready_at": {"type": "string", "description": "When the caller needs it (pickup or delivery time), Dubai local time, YYYY-MM-DDTHH:MM."},
                "payment_method": {"type": "string", "enum": C.PAYMENT_METHODS, "description": "How the balance after the deposit is paid."},
            },
            "required": ["customer_name", "phone", "fulfilment", "spec", "ready_at", "payment_method", "caller_confirmed"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lookup_orders",
        "description": "Look up existing orders by order code (e.g. B1004) or by phone number, to tell the caller their status.",
        "input_schema": {
            "type": "object",
            "properties": {"order_code": {"type": "string"}, "phone": {"type": "string"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "request_callback",
        "description": "Ask a human team member to call the customer back: complaints, refunds, changes to an existing order, corporate or bulk orders over 15 kg, or whenever the caller asks for a person or you cannot help.",
        "input_schema": {
            "type": "object",
            "properties": {
                "phone": {"type": "string"},
                "reason": {"type": "string", "description": "Short summary in English for the staff member."},
                "customer_name": {"type": "string"},
                "branch_id": {"type": "string"},
            },
            "required": ["phone", "reason"],
            "additionalProperties": False,
        },
    },
]


# ------------------------------------------------------------------- implementation
class Toolbox:
    def __init__(self, db: Database, now_fn: Callable[[], datetime] = now_dubai, language: Optional[str] = None):
        self.db = db
        self.now = now_fn
        self.language = language
        self._handlers = {
            "check_delivery_area": (CheckAreaInput, self.check_delivery_area),
            "price_items": (PriceItemsInput, self.price_items),
            "quote_custom_order": (CustomSpec, self.quote_custom_order),
            "find_cake_designs": (FindDesignsInput, self.find_cake_designs),
            "place_order": (PlaceOrderInput, self.place_order),
            "place_custom_order": (PlaceCustomOrderInput, self.place_custom_order),
            "lookup_orders": (LookupInput, self.lookup_orders),
            "request_callback": (CallbackInput, self.request_callback),
        }

    def run(self, name: str, raw_input: Any) -> tuple[str, bool]:
        """Validate and run one tool call. Returns (json_result, is_error)."""
        if name not in self._handlers:
            return json.dumps({"error": f"unknown tool {name}"}), True
        model, fn = self._handlers[name]
        try:
            args = model.model_validate(raw_input if isinstance(raw_input, dict) else {})
            return json.dumps(fn(args), ensure_ascii=False), False
        except ValidationError as e:
            problems = [f"{'.'.join(str(p) for p in err['loc']) or 'input'}: {err['msg']}" for err in e.errors()]
            return json.dumps({"error": "invalid input", "problems": problems}, ensure_ascii=False), True
        except ToolError as e:
            return json.dumps({"error": str(e)}, ensure_ascii=False), True

    # ---- area & pricing
    def check_delivery_area(self, a: CheckAreaInput) -> dict:
        match = C.find_area(a.area, a.emirate)
        if not match:
            return {
                "served": False,
                "message": "Area not found. Ask for the district name and emirate again, or offer pickup from a branch.",
                "pickup_branches": {bid: f"{b['name']}, {b['emirate']}" for bid, b in C.BRANCHES.items() if b.get("pickup", True)},
            }
        key, info = match
        branch = C.BRANCHES[info["branch"]]
        r = C.DELIVERY_RULES
        eta = info.get("eta_min")
        out = {
            "served": True,
            "area": key,
            "emirate": info.get("emirate"),
            "branch_id": info["branch"],
            "branch_name": branch["name"],
            "same_day_asap": f"about {eta}-{eta + 15} minutes" if eta else "not available here: schedule the delivery",
            "delivery_fee": r["fee"] if r.get("fee") is not None else FEE_TBC,
            "free_delivery_from": r["free_over"],
            "minimum_order": r["min_order"],
        }
        if r.get("custom_order_fee") is not None:
            out["custom_order_delivery_fee"] = r["custom_order_fee"]
        return out

    def _price_lines(self, items: List[LineItem]) -> tuple[list[dict], float]:
        lines, subtotal = [], 0.0
        unknown = [i.item_id for i in items if i.item_id not in C.MENU]
        if unknown:
            raise ToolError(f"Unknown item ids: {', '.join(unknown)}. Use ids from the menu.")
        for i in items:
            m = C.MENU[i.item_id]
            total = m["price"] * i.quantity
            subtotal += total
            lines.append({"item_id": i.item_id, "name": m["en"], "name_ar": m.get("ar"), "quantity": i.quantity,
                          "unit_price": m["price"], "line_total": _aed(total)})
        return lines, _aed(subtotal)

    def price_items(self, a: PriceItemsInput) -> dict:
        lines, subtotal = self._price_lines(a.items)
        r = C.DELIVERY_RULES
        fee = _delivery_fee(subtotal, a.fulfilment)
        out = {"lines": lines, "subtotal": subtotal, "currency": C.CURRENCY}
        if fee is None:
            out.update(delivery_fee=FEE_TBC, total_before_delivery=subtotal)
        else:
            out.update(delivery_fee=fee, total=_aed(subtotal + fee))
        if a.fulfilment == "delivery" and subtotal < r["min_order"]:
            out["below_minimum"] = f"Delivery needs at least {r['min_order']} AED of items; short by {_aed(r['min_order'] - subtotal)} AED."
        elif a.fulfilment == "delivery" and fee != 0:
            out["free_delivery_hint"] = f"Add {_aed(r['free_over'] - subtotal)} AED more for free delivery."
        return out

    def quote_custom_order(self, s: CustomSpec) -> dict:
        return self._quote(s)

    def find_cake_designs(self, a: FindDesignsInput) -> dict:
        if not C.DESIGN_CAKES:
            raise ToolError("There is no design catalogue. Take the caller's design description in design_notes.")
        words = [w for w in re.findall(r"[a-z0-9]+", a.query.lower()) if len(w) > 1 and w not in {"cake", "cakes", "design"}]
        theme = (a.theme or "").lower()
        scored = []
        for did, d in C.DESIGN_CAKES.items():
            themes = " ".join(d.get("themes", [])).lower()
            if theme and theme not in themes:
                continue
            text = f"{d['name']} {themes} {d.get('desc') or ''}".lower()
            squashed = text.replace(" ", "")
            score = sum(2 if w in text else 1 if w in squashed else 0 for w in words)
            if score or (theme and not words):
                scored.append((score, d.get("price_1_5kg") is not None, did, d))
        scored.sort(key=lambda x: (-x[0], not x[1], x[2]))
        if not scored:
            all_themes = sorted({t for d in C.DESIGN_CAKES.values() for t in d.get("themes", [])})
            return {"found": 0, "themes": all_themes,
                    "message": "No matching design. Offer a theme from the list, or take the caller's own design (photo on WhatsApp) as a quote request."}
        return {"found": len(scored), "designs": [
            {"design_id": did, "name": d["name"], "themes": d.get("themes", []),
             "price_for_1_5kg": d.get("price_1_5kg") or "on request (team quotes)",
             "per_extra_half_kg": d.get("extra_per_half_kg"), **({"desc": d["desc"]} if d.get("desc") else {})}
            for _, _, did, d in scored[:8]]}

    def _quote_design(self, s: CustomSpec) -> dict:
        cfg = C.CUSTOM_CAKE
        if s.weight_kg is None:
            raise ToolError(f"Still need: weight_kg (from {cfg['min_kg']} kg, about {cfg['servings_per_kg']} servings per kg).")
        step = cfg["step_kg"]
        kg = round(math.ceil(s.weight_kg / step - 1e-9) * step, 2)
        if kg < cfg["min_kg"]:
            raise ToolError(f"Custom cakes start at {cfg['min_kg']} kg (about {int(cfg['min_kg'] * cfg['servings_per_kg'])} servings). "
                            "For a smaller cake suggest a ready-made one from the menu.")
        if kg > cfg["max_kg"]:
            raise ToolError("Very large cakes are handled by the events team: use request_callback.")
        design = None
        if s.design_id:
            design = C.DESIGN_CAKES.get(s.design_id)
            if not design:
                raise ToolError("Unknown design_id. Use find_cake_designs to get one.")
        price, note, breakdown = None, None, []
        base_kg = cfg["min_kg"]
        if design and design.get("price_1_5kg"):
            steps = round((kg - base_kg) / step)
            if steps == 0:
                price = design["price_1_5kg"]
                breakdown.append(f"{design['name']}, {base_kg} kg: {price}")
            elif design.get("extra_per_half_kg"):
                price = design["price_1_5kg"] + design["extra_per_half_kg"] * steps
                breakdown += [f"{design['name']}, {base_kg} kg: {design['price_1_5kg']}",
                              f"+{steps} x 0.5 kg at {design['extra_per_half_kg']}"]
            else:
                note = f"Listed price is {design['price_1_5kg']} AED for {base_kg} kg; the team confirms the price for {kg} kg."
        else:
            note = "This design is priced by the team: they send the price and the deposit link after the call."
        extras = [x for x, on in (("eggless", s.eggless), ("sugar-free", s.sugar_free)) if on]
        if extras:
            note = ((note or "") + f" Requested {', '.join(extras)}: the team confirms availability and any price change.").strip()
        earliest = _next_window_slot(self.now() + timedelta(hours=cfg["lead_h"]))
        out = {
            "product": "cake", "design_id": s.design_id, "design_name": design["name"] if design else "caller's own design",
            "weight_kg": kg, "servings": int(kg * cfg["servings_per_kg"]),
            "price": _aed(price) if price is not None else None,
            "quote_required": price is None,
            "deposit": _aed(price * C.DEPOSIT_RATE) if price is not None else None,
            "breakdown": breakdown,
            "lead_time_hours": cfg["lead_h"],
            "earliest_ready_at": earliest.strftime("%Y-%m-%dT%H:%M"),
            "earliest_ready_spoken": earliest.strftime("%A %d %B, %H:%M"),
            "currency": C.CURRENCY,
        }
        if note:
            out["price_note"] = note
        return out

    def _quote(self, s: CustomSpec) -> dict:
        breakdown: list[str] = []
        if s.product == "cake" and C.CUSTOM_CAKE.get("mode") == "designs":
            return self._quote_design(s)
        if s.product == "pie" and not C.CUSTOM_PIE:
            raise ToolError("We don't make custom pies. Suggest pies or pastries from the menu, or a custom cake.")
        if s.product == "cake":
            cfg = C.CUSTOM_CAKE
            missing = [f for f in ("weight_kg", "flavor") if getattr(s, f) in (None, "")]
            if missing:
                raise ToolError(f"Still need: {', '.join(missing)}.")
            flavor = s.flavor.lower().strip()
            if flavor not in cfg["flavors"]:
                raise ToolError(f"Flavor '{s.flavor}' isn't available. Options: {', '.join(cfg['flavors'])}.")
            if s.filling and s.filling.lower().strip() not in cfg["fillings"]:
                raise ToolError(f"Filling '{s.filling}' isn't available. Options: {', '.join(cfg['fillings'])}.")
            kg = s.weight_kg
            if not cfg["min_kg"] <= kg <= cfg["max_kg"]:
                raise ToolError(f"Custom cakes are {cfg['min_kg']} to {cfg['max_kg']} kg. Bigger orders: request_callback for the events team.")
            kg = math.ceil(kg * 2) / 2  # half-kg steps
            tiers = s.tiers or 1
            tier_cfg = cfg["tiers"].get(tiers)
            if not tier_cfg:
                raise ToolError("We make 1, 2 or 3 tier cakes.")
            if kg < tier_cfg["min_kg"]:
                raise ToolError(f"A {tiers}-tier cake needs at least {tier_cfg['min_kg']} kg.")
            design = s.design_style or "simple"
            d = cfg["designs"][design]
            per_kg = cfg["flavors"][flavor]
            price = per_kg * kg
            breakdown.append(f"{flavor} {kg} kg x {per_kg} = {_aed(per_kg * kg)}")
            if s.eggless:
                price += cfg["eggless_per_kg"] * kg
                breakdown.append(f"eggless +{_aed(cfg['eggless_per_kg'] * kg)}")
            if s.sugar_free:
                price += cfg["sugar_free_per_kg"] * kg
                breakdown.append(f"sugar-free +{_aed(cfg['sugar_free_per_kg'] * kg)}")
            if tier_cfg["extra"]:
                price += tier_cfg["extra"]
                breakdown.append(f"{tiers} tiers +{tier_cfg['extra']}")
            if d["extra"]:
                price += d["extra"]
                breakdown.append(f"{design} design +{d['extra']}")
            lead_h = max(d["lead_h"], cfg["tiered_lead_h"] if tiers > 1 else 0)
            summary = {"weight_kg": kg, "servings": int(kg * cfg["servings_per_kg"]), "tiers": tiers,
                       "flavor": flavor, "filling": s.filling, "design_style": design}
        else:
            cfg = C.CUSTOM_PIE
            missing = [f for f in ("pie_flavor", "pie_size") if getattr(s, f) in (None, "")]
            if missing:
                raise ToolError(f"Still need: {', '.join(missing)}.")
            flavor = s.pie_flavor.lower().strip()
            if flavor not in cfg["flavors"]:
                raise ToolError(f"Pie flavor '{s.pie_flavor}' isn't available. Options: {', '.join(cfg['flavors'])}.")
            size = cfg["sizes"][s.pie_size]
            qty = s.quantity or 1
            unit = size["price"]
            breakdown.append(f"{flavor} pie {s.pie_size} {unit}")
            if cfg["flavors"][flavor] == "savoury":
                unit += cfg["savoury_extra"]
                breakdown.append(f"savoury +{cfg['savoury_extra']}")
            if s.lattice_top:
                unit += cfg["lattice_top_extra"]
                breakdown.append(f"lattice top +{cfg['lattice_top_extra']}")
            price = unit * qty
            if qty > 1:
                breakdown.append(f"x {qty} pies")
            lead_h = cfg["lead_h"]
            summary = {"pie_flavor": flavor, "pie_size": s.pie_size, "quantity": qty,
                       "servings": size["serves"] * qty}
        earliest = _next_window_slot(self.now() + timedelta(hours=lead_h))
        price = _aed(price)
        return {
            "product": s.product,
            **summary,
            "price": price,
            "breakdown": breakdown,
            "deposit": _aed(price * C.DEPOSIT_RATE),
            "lead_time_hours": lead_h,
            "earliest_ready_at": earliest.strftime("%Y-%m-%dT%H:%M"),
            "earliest_ready_spoken": earliest.strftime("%A %d %B, %H:%M"),
            "currency": C.CURRENCY,
            "delivery_fee_if_delivered": C.DELIVERY_RULES["custom_order_fee"]
            if C.DELIVERY_RULES.get("custom_order_fee") is not None else FEE_TBC,
        }

    # ---- placing orders
    def _location(self, a: _OrderBase) -> tuple[str, Optional[str], Optional[int]]:
        if a.fulfilment == "pickup":
            shops = [bid for bid, b in C.BRANCHES.items() if b.get("pickup", True)]
            if a.branch_id not in shops:
                raise ToolError(f"For pickup choose one of these branch_ids: {', '.join(shops)}.")
            return a.branch_id, None, None
        if not a.area or not a.address:
            raise ToolError("Delivery needs both the area and the full address (building, flat, street, landmark).")
        match = C.find_area(a.area, a.emirate)
        if not match:
            raise ToolError(f"We don't deliver to '{a.area}'. Offer pickup instead.")
        key, info = match
        return info["branch"], key, info.get("eta_min")

    def _check_time(self, dt: datetime, earliest: datetime) -> None:
        now = self.now()
        if dt < earliest:
            raise ToolError(f"Too early. The earliest possible time is {earliest.strftime('%A %d %B %H:%M')}.")
        if dt > now + timedelta(days=C.DELIVERY_RULES["max_days_ahead"]):
            raise ToolError(f"We take orders up to {C.DELIVERY_RULES['max_days_ahead']} days ahead.")
        if not _within_window(dt):
            start, end = C.DELIVERY_RULES["window"]
            raise ToolError(f"Pickup and delivery times must be between {start} and {end}.")

    def place_order(self, a: PlaceOrderInput) -> dict:
        phone = normalize_uae_phone(a.phone)
        branch_id, area, eta = self._location(a)
        lines, subtotal = self._price_lines(a.items)
        r = C.DELIVERY_RULES
        if a.fulfilment == "delivery" and subtotal < r["min_order"]:
            raise ToolError(f"Delivery minimum is {r['min_order']} AED of items; this order is {subtotal} AED.")
        fee = _delivery_fee(subtotal, a.fulfilment)
        now = self.now()
        if a.scheduled_for:
            when = _parse_local(a.scheduled_for)
            self._check_time(when, now + timedelta(minutes=45))
            scheduled = when.strftime("%Y-%m-%dT%H:%M")
            eta_text = f"scheduled for {when.strftime('%A %d %B %H:%M')}"
        else:
            if not _within_window(now):
                raise ToolError("We're outside delivery hours, so the order must be scheduled. Offer the next morning.")
            if a.fulfilment == "delivery" and not eta:
                raise ToolError("Same-day delivery isn't available in this area. Ask for a delivery date and time (scheduled_for).")
            scheduled = None
            eta_text = f"about {eta}-{eta + 15} minutes" if eta else "ready for pickup in about 20 minutes"
        order = self.db.create_order(
            kind="standard", fulfilment=a.fulfilment, branch_id=branch_id, customer_name=a.customer_name,
            phone=phone, area=area, address=a.address, items=lines, subtotal=subtotal, delivery_fee=fee or 0,
            total=_aed(subtotal + (fee or 0)), payment_method=a.payment_method, scheduled_for=scheduled,
            notes=_join_notes(a.notes, "Delivery fee to be confirmed" if fee is None else None), language=self.language,
        )
        out = {
            "order_code": order["code"], "timing": eta_text, "branch": C.BRANCHES[branch_id]["name"],
            "say": "Give the caller the order code letter by letter, the total and the timing.",
        }
        if fee is None:
            out.update(items_total=subtotal, delivery_fee=FEE_TBC)
        else:
            out.update(total=order["total"], delivery_fee=fee)
        return out

    def place_custom_order(self, a: PlaceCustomOrderInput) -> dict:
        phone = normalize_uae_phone(a.phone)
        branch_id, area, _ = self._location(a)
        quote = self._quote(a.spec)
        when = _parse_local(a.ready_at)
        earliest = datetime.fromisoformat(quote["earliest_ready_at"]).replace(tzinfo=DUBAI_TZ)
        self._check_time(when, earliest)
        price = quote.get("price")
        fee = _delivery_fee(price or 0, a.fulfilment, custom=True) if price is not None or a.fulfilment == "pickup" else None
        total = _aed(price + (fee or 0)) if price is not None else 0
        order = self.db.create_order(
            kind="custom", fulfilment=a.fulfilment, branch_id=branch_id, customer_name=a.customer_name,
            phone=phone, area=area, address=a.address, custom={"spec": a.spec.model_dump(exclude_none=True), "quote": quote},
            subtotal=price or 0, delivery_fee=fee or 0, total=total, deposit_due=quote.get("deposit") or 0,
            payment_method=a.payment_method, scheduled_for=when.strftime("%Y-%m-%dT%H:%M"),
            notes=_join_notes(a.notes, "PRICE TO BE QUOTED" if price is None else None,
                              "Delivery fee to be confirmed" if fee is None and a.fulfilment == "delivery" else None),
            language=self.language,
        )
        branch = C.BRANCHES[branch_id]
        whatsapp = branch.get("whatsapp") or (C.BRANCHES.get(C.CENTRAL_BRANCH or "", {}).get("whatsapp"))
        out = {"order_code": order["code"], "ready_at": when.strftime("%A %d %B %H:%M"), "branch": branch["name"],
               **({"reference_photos_whatsapp": whatsapp} if whatsapp else {})}
        if price is None:
            out.update(status="quote request",
                       say="Give the order code. Explain the team will send the price and the deposit link by SMS or WhatsApp, "
                           "and the order is confirmed once the deposit is paid. Mention design photos can be sent on WhatsApp.")
        else:
            out.update(total=total, deposit_due=quote["deposit"], deposit_link=f"SMS with payment link will be sent to {phone}",
                       say="Give the order code, the total, the deposit and that the SMS link confirms the order. Mention photos can be sent on WhatsApp.")
            if fee is None:
                out["delivery_fee"] = FEE_TBC
        return out

    # ---- lookups & handoff
    def lookup_orders(self, a: LookupInput) -> dict:
        if a.order_code:
            o = self.db.get_order(a.order_code)
            orders = [o] if o else []
        elif a.phone:
            orders = self.db.orders_by_phone(normalize_uae_phone(a.phone))
        else:
            raise ToolError("Need an order code or a phone number.")
        if not orders:
            return {"found": False}
        return {"found": True, "orders": [
            {"order_code": o["code"], "status": o["status"], "kind": o["kind"], "fulfilment": o["fulfilment"],
             "scheduled_for": o["scheduled_for"] or "ASAP", "total": o["total"], "created_at": o["created_at"],
             "branch": C.BRANCHES[o["branch_id"]]["name"]} for o in orders]}

    def request_callback(self, a: CallbackInput) -> dict:
        phone = normalize_uae_phone(a.phone)
        branch_id = a.branch_id if a.branch_id in C.BRANCHES else None
        cb = self.db.create_callback(phone=phone, reason=a.reason, customer_name=a.customer_name, branch_id=branch_id)
        return {"callback_id": cb["id"], "message": "A team member will call back within 30 minutes during opening hours."}
