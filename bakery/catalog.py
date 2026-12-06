"""Business data for the bakery chain: branches, delivery areas, menu, custom-order rules.

Everything here is SAMPLE DATA for the prototype. Replace it with the chain's real
branches, menu, prices and policies before going live. The system prompt and the
pricing tools both read from this module, so it is the single place to edit.
"""
from __future__ import annotations

import os

BAKERY_NAME = os.environ.get("BAKERY_NAME", "Golden Crust Bakery")
CURRENCY = "AED"
# Shown on the call page and given to the agent. Set it whenever the page uses a real
# business's name without being that business's official channel.
DEMO_NOTICE = os.environ.get("BAKERY_DEMO_NOTICE", "")

# --------------------------------------------------------------------------- branches
BRANCHES = {
    "dxb-marina": {
        "name": "Dubai Marina",
        "emirate": "Dubai",
        "address": "Marina Walk, Tower 3, Ground Floor, Dubai Marina",
        "phone": "+971 4 000 0001",
        "whatsapp": "+971 50 000 0001",
        "hours": "07:00-23:00",
    },
    "dxb-deira": {
        "name": "Deira",
        "emirate": "Dubai",
        "address": "Al Rigga Street, near Al Rigga Metro, Deira",
        "phone": "+971 4 000 0002",
        "whatsapp": "+971 50 000 0002",
        "hours": "07:00-23:00",
    },
    "auh-khalidiya": {
        "name": "Al Khalidiya",
        "emirate": "Abu Dhabi",
        "address": "Khalidiya Street, opposite Khalidiya Mall, Abu Dhabi",
        "phone": "+971 2 000 0003",
        "whatsapp": "+971 50 000 0003",
        "hours": "07:00-23:00",
    },
    "shj-majaz": {
        "name": "Al Majaz",
        "emirate": "Sharjah",
        "address": "Corniche Street, Al Majaz 2, Sharjah",
        "phone": "+971 6 000 0004",
        "whatsapp": "+971 50 000 0004",
        "hours": "07:00-23:00",
    },
}

# ---------------------------------------------------------------------- delivery areas
# area key -> serving branch + ASAP delivery estimate. Aliases cover common spellings
# and Arabic names so a caller's words still match.
DELIVERY_AREAS = {
    "dubai marina": {"branch": "dxb-marina", "eta_min": 30, "aliases": ["marina", "مرسى دبي", "دبي مارينا"]},
    "jbr": {"branch": "dxb-marina", "eta_min": 35, "aliases": ["jumeirah beach residence", "جي بي آر"]},
    "jlt": {"branch": "dxb-marina", "eta_min": 35, "aliases": ["jumeirah lake towers", "أبراج بحيرات جميرا"]},
    "palm jumeirah": {"branch": "dxb-marina", "eta_min": 45, "aliases": ["the palm", "palm", "نخلة جميرا"]},
    "al barsha": {"branch": "dxb-marina", "eta_min": 40, "aliases": ["barsha", "البرشاء"]},
    "deira": {"branch": "dxb-deira", "eta_min": 30, "aliases": ["ديرة", "al rigga", "rigga", "الرقة"]},
    "bur dubai": {"branch": "dxb-deira", "eta_min": 40, "aliases": ["بر دبي", "al fahidi"]},
    "karama": {"branch": "dxb-deira", "eta_min": 40, "aliases": ["al karama", "الكرامة"]},
    "al qusais": {"branch": "dxb-deira", "eta_min": 45, "aliases": ["qusais", "القصيص"]},
    "downtown dubai": {"branch": "dxb-deira", "eta_min": 50, "aliases": ["downtown", "business bay", "وسط دبي", "الخليج التجاري"]},
    "al khalidiya": {"branch": "auh-khalidiya", "eta_min": 30, "aliases": ["khalidiya", "الخالدية"]},
    "corniche abu dhabi": {"branch": "auh-khalidiya", "eta_min": 35, "aliases": ["corniche", "كورنيش أبوظبي"]},
    "al reem island": {"branch": "auh-khalidiya", "eta_min": 40, "aliases": ["reem island", "reem", "جزيرة الريم"]},
    "al bateen": {"branch": "auh-khalidiya", "eta_min": 35, "aliases": ["bateen", "البطين"]},
    "al majaz": {"branch": "shj-majaz", "eta_min": 30, "aliases": ["majaz", "المجاز"]},
    "al nahda sharjah": {"branch": "shj-majaz", "eta_min": 40, "aliases": ["al nahda", "nahda", "النهدة"]},
    "al khan": {"branch": "shj-majaz", "eta_min": 35, "aliases": ["khan", "الخان"]},
    "al taawun": {"branch": "shj-majaz", "eta_min": 35, "aliases": ["taawun", "التعاون"]},
}

DELIVERY_RULES = {
    "min_order": 50,          # AED, before delivery fee
    "fee": 15,                # AED
    "free_over": 150,         # subtotal at or above this ships free
    "custom_order_fee": 25,   # custom cakes/pies need careful handling
    "window": ("08:00", "22:00"),  # scheduled delivery/pickup window
    "max_days_ahead": 30,
}

PAYMENT_METHODS = ["cash_on_delivery", "card_on_delivery", "payment_link"]

# -------------------------------------------------------------------------------- menu
CATEGORY_TITLES = {"bread": "Breads and breakfast", "sweets": "Arabic sweets",
                   "cake": "Ready-made cakes (serve 8)", "pie": "Pies and savouries"}

# price is per unit; unit says what one unit is.
MENU = {
    # breads & breakfast
    "khubz": {"en": "Arabic bread (khubz), pack of 6", "ar": "خبز عربي، ٦ حبات", "cat": "bread", "price": 4},
    "manakish-zaatar": {"en": "Zaatar manakish", "ar": "مناقيش زعتر", "cat": "bread", "price": 8},
    "manakish-cheese": {"en": "Cheese manakish", "ar": "مناقيش جبنة", "cat": "bread", "price": 10},
    "sourdough": {"en": "Sourdough loaf", "ar": "خبز العجين المخمر", "cat": "bread", "price": 22},
    "croissant": {"en": "Butter croissant", "ar": "كرواسون بالزبدة", "cat": "bread", "price": 9},
    "croissant-choc": {"en": "Chocolate croissant", "ar": "كرواسون بالشوكولاتة", "cat": "bread", "price": 11},
    # Arabic sweets
    "kunafa-slice": {"en": "Kunafa Nabulsiya, slice", "ar": "كنافة نابلسية، قطعة", "cat": "sweets", "price": 18},
    "kunafa-tray": {"en": "Kunafa Nabulsiya, family tray", "ar": "كنافة نابلسية، صينية عائلية", "cat": "sweets", "price": 120},
    "basbousa": {"en": "Basbousa, box of 12", "ar": "بسبوسة، علبة ١٢ قطعة", "cat": "sweets", "price": 35},
    "maamoul": {"en": "Date maamoul, box of 20", "ar": "معمول بالتمر، علبة ٢٠ قطعة", "cat": "sweets", "price": 45, "nuts": True},
    "luqaimat": {"en": "Luqaimat with date syrup, box", "ar": "لقيمات بدبس التمر، علبة", "cat": "sweets", "price": 25},
    # ready-made cakes (1 kg, serves 8)
    "cake-choc": {"en": "Chocolate fudge cake, 1 kg", "ar": "كيكة شوكولاتة فدج، ١ كغ", "cat": "cake", "price": 95},
    "cake-redvelvet": {"en": "Red velvet cake, 1 kg", "ar": "كيكة ريد فيلفت، ١ كغ", "cat": "cake", "price": 105},
    "cake-saffron": {"en": "Saffron pistachio cake, 1 kg", "ar": "كيكة الزعفران والفستق، ١ كغ", "cat": "cake", "price": 120, "nuts": True},
    "cake-date": {"en": "Date and caramel cake, 1 kg", "ar": "كيكة التمر والكراميل، ١ كغ", "cat": "cake", "price": 110},
    # pies & savouries
    "pie-apple": {"en": "Apple pie, whole 9 inch", "ar": "فطيرة تفاح، كاملة ٩ إنش", "cat": "pie", "price": 75},
    "pie-chicken": {"en": "Chicken and mushroom pie, whole 9 inch", "ar": "فطيرة دجاج وفطر، كاملة ٩ إنش", "cat": "pie", "price": 85},
    "fatayer-spinach": {"en": "Spinach fatayer, box of 6", "ar": "فطائر سبانخ، علبة ٦", "cat": "pie", "price": 30},
    "sambousek-cheese": {"en": "Cheese sambousek, box of 6", "ar": "سمبوسك جبنة، علبة ٦", "cat": "pie", "price": 28},
}

# ------------------------------------------------------------------- custom orders
CUSTOM_CAKE = {
    "flavors": {  # AED per kg
        "vanilla": 110, "chocolate": 110, "red velvet": 115, "carrot": 115,
        "date caramel": 120, "lotus": 130, "saffron pistachio": 135,
    },
    "fillings": ["buttercream", "chocolate ganache", "fresh cream and berries",
                 "salted caramel", "lotus spread", "pistachio cream"],
    "min_kg": 1, "max_kg": 15,
    "servings_per_kg": 8,
    "tiers": {1: {"min_kg": 1, "extra": 0}, 2: {"min_kg": 3, "extra": 100}, 3: {"min_kg": 5, "extra": 200}},
    "designs": {  # extra AED, lead time hours
        "simple": {"extra": 0, "lead_h": 48, "desc": "smooth cream finish, piped border, colour of choice"},
        "photo_print": {"extra": 40, "lead_h": 48, "desc": "edible photo print on top"},
        "fondant_figures": {"extra": 80, "lead_h": 48, "desc": "fondant covering with handmade figures or toppers"},
        "sculpted_3d": {"extra": 250, "lead_h": 72, "desc": "fully shaped 3D cake (car, castle, character-free shapes)"},
    },
    "eggless_per_kg": 20,
    "sugar_free_per_kg": 15,
    "tiered_lead_h": 72,
}

CUSTOM_PIE = {
    "flavors": {  # sweet vs savoury affects price
        "apple": "sweet", "cherry": "sweet", "pecan": "sweet", "blueberry": "sweet",
        "chicken and mushroom": "savoury", "beef and potato": "savoury", "spinach and feta": "savoury",
    },
    "sizes": {"9 inch": {"price": 85, "serves": 6}, "12 inch": {"price": 130, "serves": 10}},
    "savoury_extra": 10,
    "lattice_top_extra": 10,
    "lead_h": 24,
}

DEPOSIT_RATE = 0.5  # custom orders: 50% deposit via payment link

POLICIES = [
    "All products are halal.",
    "Our kitchen handles nuts, gluten, dairy and eggs; we cannot guarantee any item is allergen-free.",
    "Custom orders need a 50% deposit by payment link (sent by SMS) to be confirmed; the balance is paid on pickup or delivery.",
    "Custom orders can be changed or cancelled free of charge up to 24 hours before the ready time.",
    "Reference photos for custom cakes can be sent on WhatsApp to the branch number after the call.",
    "Ready-made items can be delivered ASAP or scheduled; custom orders are always scheduled.",
]


def find_area(text: str, emirate: str | None = None) -> tuple[str, dict] | None:
    """Match a caller-provided area name (English or Arabic) to a delivery area.
    `emirate` narrows the search where the same district name exists in several emirates."""
    t = " ".join(text.lower().replace(",", " ").split())
    em = (emirate or "").lower().strip()
    areas = [(k, v) for k, v in DELIVERY_AREAS.items() if not em or not v.get("emirate") or v["emirate"].lower() == em]
    for key, info in areas:
        if t == key or t in info["aliases"]:
            return key, info
    for key, info in areas:  # looser: contained matches
        for name in [key, *info["aliases"]]:
            if (len(name) >= 4 and name in t) or (len(t) >= 4 and t in name):
                return key, info
    return None


# ------------------------------------------------------------- real catalog file
# bakery/data/catalog.json (built by scripts/build_katrina_catalog.py) replaces the
# sample data above. Set BAKERY_CATALOG=sample to use the sample instead.
DESIGN_CAKES: dict = {}
ABOUT = ""
CENTRAL_BRANCH: str | None = None
CATALOG_PATH = os.environ.get("BAKERY_CATALOG", os.path.join(os.path.dirname(__file__), "data", "catalog.json"))


def _load_catalog(path: str) -> None:
    import json
    global BAKERY_NAME, DEMO_NOTICE, ABOUT, CATEGORY_TITLES, MENU, BRANCHES, CENTRAL_BRANCH, DELIVERY_AREAS
    global DELIVERY_RULES, CUSTOM_CAKE, DESIGN_CAKES, CUSTOM_PIE, DEPOSIT_RATE, POLICIES
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    BAKERY_NAME = d["name"]  # the catalog decides whose bakery this is
    DEMO_NOTICE = os.environ.get("BAKERY_DEMO_NOTICE") or d.get("demo_notice", "")
    ABOUT = d.get("about") or ""
    CATEGORY_TITLES, MENU = d["category_titles"], d["menu"]
    BRANCHES, CENTRAL_BRANCH = d["branches"], d.get("central_branch")
    DELIVERY_AREAS = d["delivery_areas"]
    DELIVERY_RULES = {**d["delivery_rules"], "window": tuple(d["delivery_rules"]["window"])}
    CUSTOM_CAKE, DESIGN_CAKES, CUSTOM_PIE = d["custom_cake"], d.get("design_cakes", {}), d.get("custom_pie", {})
    DEPOSIT_RATE = CUSTOM_CAKE.get("deposit_rate", DEPOSIT_RATE)
    POLICIES = d.get("policies", [])


if CATALOG_PATH != "sample" and os.path.exists(CATALOG_PATH):
    _load_catalog(CATALOG_PATH)
