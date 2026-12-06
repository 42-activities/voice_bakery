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


class PriceItemsInput(_Strict):
    items: List[LineItem] = Field(min_length=1)
    fulfilment: Literal["delivery", "pickup"]


class CustomSpec(_Strict):
    product: Literal["cake", "pie"]
    # cake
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
            "properties": {"area": {"type": "string", "description": "Area or neighbourhood name, preferably in English (e.g. 'JLT', 'Al Nahda Sharjah')."}},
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
        match = C.find_area(a.area)
        if not match:
            return {
                "served": False,
                "message": "We don't deliver there. Offer pickup from a branch, or ask for a nearby area name.",
                "branches": {bid: f"{b['name']}, {b['emirate']}" for bid, b in C.BRANCHES.items()},
            }
        key, info = match
        branch = C.BRANCHES[info["branch"]]
        r = C.DELIVERY_RULES
        return {
            "served": True,
            "area": key,
            "branch_id": info["branch"],
            "branch_name": branch["name"],
            "asap_eta_minutes": f"{info['eta_min']}-{info['eta_min'] + 15}",
            "delivery_fee": r["fee"],
            "free_delivery_from": r["free_over"],
            "minimum_order": r["min_order"],
            "custom_order_delivery_fee": r["custom_order_fee"],
        }

    def _price_lines(self, items: List[LineItem]) -> tuple[list[dict], float]:
        lines, subtotal = [], 0.0
        unknown = [i.item_id for i in items if i.item_id not in C.MENU]
        if unknown:
            raise ToolError(f"Unknown item ids: {', '.join(unknown)}. Use ids from the menu.")
        for i in items:
            m = C.MENU[i.item_id]
            total = m["price"] * i.quantity
            subtotal += total
            lines.append({"item_id": i.item_id, "name": m["en"], "name_ar": m["ar"], "quantity": i.quantity,
                          "unit_price": m["price"], "line_total": _aed(total)})
        return lines, _aed(subtotal)

    def price_items(self, a: PriceItemsInput) -> dict:
        lines, subtotal = self._price_lines(a.items)
        r = C.DELIVERY_RULES
        fee = 0 if a.fulfilment == "pickup" or subtotal >= r["free_over"] else r["fee"]
        out = {"lines": lines, "subtotal": subtotal, "delivery_fee": fee, "total": _aed(subtotal + fee),
               "currency": C.CURRENCY}
        if a.fulfilment == "delivery" and subtotal < r["min_order"]:
            out["below_minimum"] = f"Delivery needs at least {r['min_order']} AED of items; short by {_aed(r['min_order'] - subtotal)} AED."
        elif a.fulfilment == "delivery" and fee:
            out["free_delivery_hint"] = f"Add {_aed(r['free_over'] - subtotal)} AED more for free delivery."
        return out

    def quote_custom_order(self, s: CustomSpec) -> dict:
        return self._quote(s)

    def _quote(self, s: CustomSpec) -> dict:
        breakdown: list[str] = []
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
            "delivery_fee_if_delivered": C.DELIVERY_RULES["custom_order_fee"],
        }

    # ---- placing orders
    def _location(self, a: _OrderBase) -> tuple[str, Optional[str], Optional[int]]:
        if a.fulfilment == "pickup":
            if a.branch_id not in C.BRANCHES:
                raise ToolError(f"For pickup choose a branch_id: {', '.join(C.BRANCHES)}.")
            return a.branch_id, None, None
        if not a.area or not a.address:
            raise ToolError("Delivery needs both the area and the full address (building, flat, street, landmark).")
        match = C.find_area(a.area)
        if not match:
            raise ToolError(f"We don't deliver to '{a.area}'. Offer pickup instead.")
        key, info = match
        return info["branch"], key, info["eta_min"]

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
        fee = 0 if a.fulfilment == "pickup" or subtotal >= r["free_over"] else r["fee"]
        now = self.now()
        if a.scheduled_for:
            when = _parse_local(a.scheduled_for)
            self._check_time(when, now + timedelta(minutes=45))
            scheduled = when.strftime("%Y-%m-%dT%H:%M")
            eta_text = f"scheduled for {when.strftime('%A %d %B %H:%M')}"
        else:
            if not _within_window(now):
                raise ToolError("We're outside delivery hours, so the order must be scheduled. Offer the next morning.")
            scheduled = None
            eta_text = f"about {eta}-{eta + 15} minutes" if eta else "ready for pickup in about 20 minutes"
        order = self.db.create_order(
            kind="standard", fulfilment=a.fulfilment, branch_id=branch_id, customer_name=a.customer_name,
            phone=phone, area=area, address=a.address, items=lines, subtotal=subtotal, delivery_fee=fee,
            total=_aed(subtotal + fee), payment_method=a.payment_method, scheduled_for=scheduled,
            notes=a.notes, language=self.language,
        )
        return {
            "order_code": order["code"], "total": order["total"], "delivery_fee": fee, "timing": eta_text,
            "branch": C.BRANCHES[branch_id]["name"],
            "say": "Give the caller the order code letter by letter, the total and the timing.",
        }

    def place_custom_order(self, a: PlaceCustomOrderInput) -> dict:
        phone = normalize_uae_phone(a.phone)
        branch_id, area, _ = self._location(a)
        quote = self._quote(a.spec)
        when = _parse_local(a.ready_at)
        earliest = datetime.fromisoformat(quote["earliest_ready_at"]).replace(tzinfo=DUBAI_TZ)
        self._check_time(when, earliest)
        fee = C.DELIVERY_RULES["custom_order_fee"] if a.fulfilment == "delivery" else 0
        total = _aed(quote["price"] + fee)
        order = self.db.create_order(
            kind="custom", fulfilment=a.fulfilment, branch_id=branch_id, customer_name=a.customer_name,
            phone=phone, area=area, address=a.address, custom={"spec": a.spec.model_dump(exclude_none=True), "quote": quote},
            subtotal=quote["price"], delivery_fee=fee, total=total, deposit_due=quote["deposit"],
            payment_method=a.payment_method, scheduled_for=when.strftime("%Y-%m-%dT%H:%M"),
            notes=a.notes, language=self.language,
        )
        branch = C.BRANCHES[branch_id]
        return {
            "order_code": order["code"], "total": total, "deposit_due": quote["deposit"],
            "ready_at": when.strftime("%A %d %B %H:%M"), "branch": branch["name"],
            "deposit_link": f"SMS with payment link will be sent to {phone}",
            "reference_photos_whatsapp": branch["whatsapp"],
            "say": "Give the order code, the total, the deposit and that the SMS link confirms the order. Mention photos can be sent on WhatsApp.",
        }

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
