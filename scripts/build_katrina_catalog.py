"""Convert a crawl of katrina.ae (katrina.json) into bakery/data/catalog.json.

    python scripts/build_katrina_catalog.py path/to/katrina.json

Only facts from the site go in. Where the site is silent (delivery fees, payment
methods) the catalog says so, and the agent tells callers the team will confirm.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "bakery" / "data" / "catalog.json"
SAME_DAY_EMIRATES = {"Dubai": 60, "Abu Dhabi": 60}  # FAQ: ~1 hour in almost all Dubai areas and Abu Dhabi suburbs


def slug(text: str, used: set) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40].strip("-") or "item"
    s, n = base, 2
    while s in used:
        s, n = f"{base}-{n}", n + 1
    used.add(s)
    return s


def short(text, n=90):
    if not text:
        return None
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


SMALL = {"and", "with", "of", "in", "on", "the", "a", "for", "or"}
KEEP_UPPER = {"BBQ", "UAE", "DIY", "XL", "XXL", "VIP"}


def _word(w: str, first: bool) -> str:
    if w.upper() in KEEP_UPPER:
        return w.upper()
    if not first and w.lower() in SMALL:
        return w.lower()
    return w[:1].upper() + w[1:].lower()


def nice(raw: str) -> tuple[str, str | None]:
    """'TOFFEE CREAM COOKIES | 300G' -> ('Toffee Cream Cookies', '300 g'): names a person would say."""
    name, _, size = (" ".join(raw.split())).partition(" | ")
    words = re.split(r"(\s+|-|\()", name)
    out, first = [], True
    for w in words:
        if w and w.strip() and w not in "-(":
            out.append(_word(w, first)); first = False
        else:
            out.append(w)
    name = "".join(out)
    name = re.sub(r"\((\d+)\s*X\s*(\d+)\s*Pcs\)", r"(\1 x \2 pcs)", name, flags=re.I)
    name = re.sub(r"\((\d+)\s*Pcs?\)", lambda m: f"({m.group(1)} pc{'s' if m.group(1) != '1' else ''})", name, flags=re.I)
    size = size.strip() or None
    if size:
        size = re.sub(r"(\d)\s*(KG|GR?|ML|L)\b", lambda m: f"{m.group(1)} {m.group(2).lower().rstrip('r') if m.group(2).upper() in ('G','GR') else m.group(2).lower()}", size, flags=re.I)
    return name, size


def main(src: str) -> None:
    d = json.loads(Path(src).read_text())
    used: set = set()

    # ---- ready-made menu: every non-custom category with a price
    menu, titles = {}, {}
    for cat_name, items in d["categories"].items():
        if cat_name.startswith("Customiz") or not items:
            continue
        cat = slug(cat_name, set())
        titles[cat] = cat_name.replace(" > ", ": ")
        for it in items:
            if it.get("price_aed") in (None, 0):
                continue
            name, size = nice(it["name"])
            menu[slug(it["name"], used)] = {
                "en": name,
                "cat": cat,
                "price": it["price_aed"],
                **({"size": size} if size else {}),
                **({"desc": short(it.get("description"))} if it.get("description") else {}),
            }

    # ---- design cakes (deduplicated by URL across theme categories)
    designs, by_url = {}, {}
    for cat_name, items in d["categories"].items():
        if not cat_name.startswith("Customiz"):
            continue
        theme = cat_name.split(" > ")[-1] if " > " in cat_name else "Catalogue"
        for it in items:
            key = it.get("url") or it["name"]
            if key in by_url:
                if theme not in designs[by_url[key]]["themes"] and theme != "Catalogue":
                    designs[by_url[key]]["themes"].append(theme)
                continue
            desc = it.get("description") or ""
            m = re.search(r"additional\s*0[.,]5\s*kg\D{0,15}?([\d]+(?:[.,]\d+)?)", desc, re.I)
            did = slug(it["name"], used)
            by_url[key] = did
            designs[did] = {
                "name": nice(it["name"])[0],
                "themes": [] if theme == "Catalogue" else [theme],
                "price_1_5kg": it.get("price_aed") or None,
                "extra_per_half_kg": float(m.group(1).replace(",", ".")) if m else None,
                **({"desc": short(desc, 120)} if desc else {}),
                **({"url": it["url"]} if it.get("url") else {}),
            }

    # ---- branches
    branches, used_b = {}, set()
    for b in d["branches"]:
        bid = slug(b["name"].split("(")[0], used_b)
        phones = b.get("phone") or []
        branches[bid] = {
            "name": b["name"],
            "emirate": b.get("emirate"),
            "type": b.get("type"),
            "address": b.get("address"),
            "phone": ", ".join(phones) if isinstance(phones, list) else phones,
            "whatsapp": b.get("whatsapp"),
            "hours": b.get("hours"),
            "pickup": (b.get("type") or "").startswith("cake shop"),
        }
    central = next(k for k, v in branches.items() if "call center" in (v["type"] or ""))

    # ---- delivery areas: the site's own district list, emirate by emirate
    areas = {}
    for emirate, districts in d["delivery"]["web_shop_districts_min_amount"]["by_emirate"].items():
        for x in districts:
            name = " ".join(x["district"].split())
            key = name.lower()
            if key in areas:
                key = f"{key} {emirate.lower()}"
            areas[key] = {"branch": central, "emirate": emirate, "eta_min": SAME_DAY_EMIRATES.get(emirate),
                          "aliases": [f"{name.lower()} {emirate.lower()}"]}

    cc = d["custom_cakes"]
    catalog = {
        "name": "Katrina Sweets & Confectionery",
        "short_name": "Katrina",
        "demo_notice": "Demo prototype – not affiliated with or operated by Katrina Sweets & Confectionery. "
                       "Orders placed here are not sent to the bakery.",
        "source": "https://katrina.ae (public website)",
        "about": short(d.get("about"), 600),
        "category_titles": titles,
        "menu": menu,
        "branches": branches,
        "central_branch": central,
        "delivery_areas": areas,
        "delivery_rules": {
            "min_order": 50, "fee": None, "free_over": 150, "custom_order_fee": None,
            "window": ["11:00", "22:30"], "max_days_ahead": 30,
            "notes": [
                "Same day: items in stock at the nearest shop arrive within about an hour in almost all Dubai areas and Abu Dhabi suburbs; some districts only before 7 PM.",
                "Regular cakes are delivered the next day if ordered before 5 PM.",
                "Delivery to all emirates; outside Dubai and Abu Dhabi orders are scheduled.",
                "Minimum order is 50 or 70 AED depending on the district; free delivery above 150 AED (may vary by location).",
                "The delivery fee depends on the district and is confirmed by the team.",
                "Contactless delivery is possible: the driver can leave the order where the customer says.",
            ],
        },
        "custom_cake": {
            "mode": "designs",
            "min_kg": 1.5, "max_kg": 15, "step_kg": 0.5, "servings_per_kg": 10,
            "lead_h": 48,
            "deposit_rate": 0.5,
            "rules": [
                cc.get("portion_rule"), cc.get("weight_note"),
                "Lead time: usually at least 2 days, 1–4 days depending on the design and weekday; for Thursday–Friday order by Monday, and early for holidays.",
                "For an event tomorrow, suggest a ready-made signature cake; a message can be added.",
                cc.get("payment"), cc.get("changes_cancellation"), cc.get("messages"), cc.get("pickup"),
                "Customers can also send their own design picture on WhatsApp; the team quotes it.",
                "Catalogue wedding designs can be quoted like any design; for a full wedding service (tiers, tasting, venue delivery) the wedding team (weddingcake.ae) calls back: use request_callback.",
            ],
        },
        "design_cakes": designs,
        "custom_pie": {},
        "policies": [f"{p['topic']}: {p['text']}" for p in d.get("policies", [])],
        "contacts": d.get("other_contacts"),
        "unknown": ["delivery fees (site image missing)", "payment methods (not stated on the site)"],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(catalog, ensure_ascii=False, indent=1))
    priced = sum(1 for x in designs.values() if x["price_1_5kg"])
    extra = sum(1 for x in designs.values() if x["extra_per_half_kg"])
    print(f"menu {len(menu)} items in {len(titles)} categories; designs {len(designs)} "
          f"({priced} priced, {extra} with per-0.5kg price); branches {len(branches)}; areas {len(areas)} -> {OUT}")


if __name__ == "__main__":
    main(sys.argv[1])
