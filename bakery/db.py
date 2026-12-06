"""SQLite storage for orders and callback requests."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

DUBAI_TZ = timezone(timedelta(hours=4))  # UAE has no daylight saving
ORDER_STATUSES = ["new", "confirmed", "in_preparation", "ready", "out_for_delivery", "completed", "cancelled"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE,
    kind TEXT NOT NULL,              -- 'standard' | 'custom'
    fulfilment TEXT NOT NULL,        -- 'delivery' | 'pickup'
    status TEXT NOT NULL DEFAULT 'new',
    branch_id TEXT NOT NULL,
    customer_name TEXT NOT NULL,
    phone TEXT NOT NULL,
    area TEXT,
    address TEXT,
    items_json TEXT,                 -- standard orders: priced line items
    custom_json TEXT,                -- custom orders: the spec + quote
    subtotal REAL NOT NULL,
    delivery_fee REAL NOT NULL DEFAULT 0,
    total REAL NOT NULL,
    deposit_due REAL NOT NULL DEFAULT 0,
    payment_method TEXT NOT NULL,
    scheduled_for TEXT,              -- ISO local Dubai time, NULL = ASAP
    notes TEXT,
    language TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS callbacks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_name TEXT,
    phone TEXT NOT NULL,
    branch_id TEXT,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL
);
"""


def now_dubai() -> datetime:
    return datetime.now(DUBAI_TZ).replace(microsecond=0)


class Database:
    def __init__(self, path: Optional[str] = None):
        self.path = path or os.environ.get("BAKERY_DB", "bakery.db")
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)

    # ------------------------------------------------------------------ orders
    def create_order(self, **fields: Any) -> dict:
        fields = dict(fields)
        for key in ("items", "custom"):
            if key in fields:
                fields[f"{key}_json"] = json.dumps(fields.pop(key), ensure_ascii=False)
        fields["created_at"] = now_dubai().isoformat()
        cols = ", ".join(fields)
        marks = ", ".join("?" for _ in fields)
        with self._lock:
            cur = self._conn.execute(f"INSERT INTO orders ({cols}) VALUES ({marks})", list(fields.values()))
            code = f"B{1000 + cur.lastrowid}"
            self._conn.execute("UPDATE orders SET code = ? WHERE id = ?", (code, cur.lastrowid))
            self._conn.commit()
        return self.get_order(code)

    def get_order(self, code: str) -> Optional[dict]:
        row = self._conn.execute("SELECT * FROM orders WHERE code = ?", (code.strip().upper(),)).fetchone()
        return _order(row) if row else None

    def orders_by_phone(self, phone: str, limit: int = 5) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM orders WHERE phone = ? ORDER BY id DESC LIMIT ?", (phone, limit)
        ).fetchall()
        return [_order(r) for r in rows]

    def list_orders(self, branch_id: Optional[str] = None, status: Optional[str] = None, limit: int = 200) -> list[dict]:
        sql, args = "SELECT * FROM orders WHERE 1=1", []
        if branch_id:
            sql += " AND branch_id = ?"
            args.append(branch_id)
        if status:
            sql += " AND status = ?"
            args.append(status)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return [_order(r) for r in self._conn.execute(sql, args).fetchall()]

    def set_status(self, code: str, status: str) -> Optional[dict]:
        if status not in ORDER_STATUSES:
            raise ValueError(f"unknown status {status!r}")
        with self._lock:
            self._conn.execute("UPDATE orders SET status = ? WHERE code = ?", (status, code.upper()))
            self._conn.commit()
        return self.get_order(code)

    # --------------------------------------------------------------- callbacks
    def create_callback(self, phone: str, reason: str, customer_name: Optional[str] = None,
                        branch_id: Optional[str] = None) -> dict:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO callbacks (customer_name, phone, branch_id, reason, created_at) VALUES (?,?,?,?,?)",
                (customer_name, phone, branch_id, reason, now_dubai().isoformat()),
            )
            self._conn.commit()
        return dict(self._conn.execute("SELECT * FROM callbacks WHERE id = ?", (cur.lastrowid,)).fetchone())

    def list_callbacks(self, limit: int = 100) -> list[dict]:
        rows = self._conn.execute("SELECT * FROM callbacks ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def set_callback_status(self, callback_id: int, status: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE callbacks SET status = ? WHERE id = ?", (status, callback_id))
            self._conn.commit()


def _order(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["items"] = json.loads(d.pop("items_json") or "null")
    d["custom"] = json.loads(d.pop("custom_json") or "null")
    return d
