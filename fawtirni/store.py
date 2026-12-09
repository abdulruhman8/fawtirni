"""SQLite storage: draft invoices, submitted invoices, and an audit log of every action."""
import json
import sqlite3
import threading
from datetime import datetime, date

from . import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'sale',          -- sale | credit_note
    status TEXT NOT NULL DEFAULT 'draft',       -- draft | approved | submitted | rejected | cancelled
    customer_name TEXT,
    customer_type TEXT NOT NULL DEFAULT 'consumer',  -- consumer | business
    buyer_tax_number TEXT,
    payment TEXT NOT NULL DEFAULT 'cash',       -- cash (paid now, incl. card) | credit (pay later)
    lines TEXT NOT NULL,                        -- JSON list
    totals TEXT NOT NULL,                       -- JSON
    flags TEXT NOT NULL DEFAULT '[]',           -- JSON list of reasons the owner must look at
    ref_invoice_id INTEGER,                     -- for credit notes
    source_text TEXT,
    uuid TEXT,
    qr TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    submitted_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,        -- owner | agent | system
    action TEXT NOT NULL,
    detail TEXT
);
"""

_JSON_FIELDS = ("lines", "totals", "flags")


class Store:
    def __init__(self, path=None):
        self.path = str(path or config.DB_PATH)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    # ---------- helpers ----------
    def _row(self, r):
        if r is None:
            return None
        d = dict(r)
        for k in _JSON_FIELDS:
            d[k] = json.loads(d[k]) if d.get(k) else ([] if k != "totals" else {})
        return d

    def log(self, shop_id, actor, action, detail=None):
        with self._lock:
            self.conn.execute(
                "INSERT INTO events (shop_id, ts, actor, action, detail) VALUES (?,?,?,?,?)",
                (shop_id, datetime.now().isoformat(timespec="seconds"), actor, action,
                 json.dumps(detail, ensure_ascii=False) if detail is not None else None))
            self.conn.commit()

    # ---------- invoices ----------
    def create_invoice(self, shop_id, **f):
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            cur = self.conn.execute(
                """INSERT INTO invoices (shop_id, kind, status, customer_name, customer_type, buyer_tax_number,
                   payment, lines, totals, flags, ref_invoice_id, source_text, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (shop_id, f.get("kind", "sale"), "draft", f.get("customer_name"), f.get("customer_type", "consumer"),
                 f.get("buyer_tax_number"), f.get("payment", "cash"),
                 json.dumps(f["lines"], ensure_ascii=False), json.dumps(f["totals"], ensure_ascii=False),
                 json.dumps(f.get("flags", []), ensure_ascii=False), f.get("ref_invoice_id"),
                 f.get("source_text"), now))
            self.conn.commit()
            return cur.lastrowid

    def update_invoice(self, invoice_id, **f):
        if not f:
            return
        sets, vals = [], []
        for k, v in f.items():
            sets.append(f"{k}=?")
            vals.append(json.dumps(v, ensure_ascii=False) if k in _JSON_FIELDS else v)
        vals.append(invoice_id)
        with self._lock:
            self.conn.execute(f"UPDATE invoices SET {', '.join(sets)} WHERE id=?", vals)
            self.conn.commit()

    def get(self, invoice_id, shop_id=None):
        q, args = "SELECT * FROM invoices WHERE id=?", [invoice_id]
        if shop_id is not None:
            q += " AND shop_id=?"
            args.append(shop_id)
        return self._row(self.conn.execute(q, args).fetchone())

    def list(self, shop_id, status=None, day=None, customer=None, kind=None):
        q, args = "SELECT * FROM invoices WHERE shop_id=?", [shop_id]
        if status:
            if isinstance(status, (list, tuple)):
                q += f" AND status IN ({','.join('?' * len(status))})"
                args += list(status)
            else:
                q += " AND status=?"
                args.append(status)
        if day:
            q += " AND substr(created_at,1,10)=?"
            args.append(day if isinstance(day, str) else day.isoformat())
        if customer:
            q += " AND customer_name LIKE ?"
            args.append(f"%{customer}%")
        if kind:
            q += " AND kind=?"
            args.append(kind)
        q += " ORDER BY id"
        return [self._row(r) for r in self.conn.execute(q, args).fetchall()]

    def events(self, shop_id, limit=50):
        rows = self.conn.execute(
            "SELECT * FROM events WHERE shop_id=? ORDER BY id DESC LIMIT ?", (shop_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def today(self):
        return date.today().isoformat()
