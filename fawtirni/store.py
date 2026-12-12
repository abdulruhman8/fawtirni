"""SQLite storage: invoices, audit log, and the owner's own data (quick replies, customers, catalog, settings).

Every table is created with CREATE TABLE IF NOT EXISTS and new columns are added inside try blocks,
so an existing database keeps working after an upgrade.
"""
import json
import sqlite3
import threading
from datetime import date, datetime, timedelta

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
CREATE TABLE IF NOT EXISTS quick_replies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id TEXT NOT NULL,
    text TEXT NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id TEXT NOT NULL,
    name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    customer_type TEXT NOT NULL DEFAULT 'consumer',
    tax_number TEXT,
    default_payment TEXT,
    last_seen TEXT
);
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id TEXT NOT NULL,
    sku TEXT NOT NULL,
    type TEXT NOT NULL,
    name TEXT NOT NULL,
    aliases TEXT NOT NULL DEFAULT '',
    size TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL DEFAULT '',
    price_jod REAL NOT NULL,
    tax_rate REAL NOT NULL DEFAULT 0.16
);
CREATE TABLE IF NOT EXISTS shop_settings (
    shop_id TEXT PRIMARY KEY,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shop_flags (
    shop_id TEXT NOT NULL,
    flag TEXT NOT NULL,
    PRIMARY KEY (shop_id, flag)
);
CREATE INDEX IF NOT EXISTS idx_invoices_shop ON invoices(shop_id);
CREATE INDEX IF NOT EXISTS idx_events_shop ON events(shop_id);
CREATE INDEX IF NOT EXISTS idx_qr_shop ON quick_replies(shop_id);
CREATE INDEX IF NOT EXISTS idx_customers_shop ON customers(shop_id);
CREATE INDEX IF NOT EXISTS idx_products_shop ON products(shop_id);
"""

# Columns added after the first release: (table, column definition)
_MIGRATIONS = [
    ("invoices", "seller TEXT"),            # snapshot of the seller details at submission time
    ("invoices", "updated_at TEXT"),
]

_JSON_FIELDS = ("lines", "totals", "flags", "seller")

DEFAULT_QUICK_REPLIES = [
    "بعت لأبو خالد 3 بناطيل جينز كل واحد بـ 15 ليرة وجاكيت بـ 30، دفع كاش",
    "بعت معطف ب40 بدل 45 عملتله خصم",
    "حط على حساب بوتيك النور 10 بلايز ب9، بدفعوا آخر الشهر",
    "بعت شوية قمصان الصبح",
    "سكّر اليوم",
    "أبو خالد رجّع الجاكيت",
    "كم بعنا اليوم؟",
]

DEFAULT_SETTINGS = {
    "seller_name": config.SELLER_NAME,
    "seller_tax_number": config.SELLER_TAX_NUMBER,
    "activity_number": config.SELLER_ACTIVITY_NUMBER,
    "close_time": "21:00",
    "default_payment": "cash",
    "price_flag_enabled": True,
    "price_tolerance_pct": 0.0,
}

# Tables that hold per-shop data (used by the cleanup of old demo sessions)
_SHOP_TABLES = ("invoices", "events", "quick_replies", "customers", "products", "shop_settings", "shop_flags")


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self, path=None):
        self.path = str(path or config.DB_PATH)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        for table, coldef in _MIGRATIONS:
            try:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {coldef}")
            except sqlite3.OperationalError:
                pass  # column already exists
        self.conn.commit()

    # ---------- helpers ----------
    def _row(self, r):
        if r is None:
            return None
        d = dict(r)
        for k in _JSON_FIELDS:
            if k not in d:
                continue
            if k == "seller":
                d[k] = json.loads(d[k]) if d.get(k) else None
            else:
                d[k] = json.loads(d[k]) if d.get(k) else ([] if k != "totals" else {})
        return d

    def _q(self, sql, args=()):
        with self._lock:
            return self.conn.execute(sql, args).fetchall()

    def _exec(self, sql, args=()):
        with self._lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    def log(self, shop_id, actor, action, detail=None):
        self._exec("INSERT INTO events (shop_id, ts, actor, action, detail) VALUES (?,?,?,?,?)",
                   (str(shop_id), now_iso(), actor, action,
                    json.dumps(detail, ensure_ascii=False) if detail is not None else None))

    # ---------- invoices ----------
    def create_invoice(self, shop_id, **f):
        cur = self._exec(
            """INSERT INTO invoices (shop_id, kind, status, customer_name, customer_type, buyer_tax_number,
               payment, lines, totals, flags, ref_invoice_id, source_text, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (str(shop_id), f.get("kind", "sale"), "draft", f.get("customer_name"), f.get("customer_type", "consumer"),
             f.get("buyer_tax_number"), f.get("payment", "cash"),
             json.dumps(f["lines"], ensure_ascii=False), json.dumps(f["totals"], ensure_ascii=False),
             json.dumps(f.get("flags", []), ensure_ascii=False), f.get("ref_invoice_id"),
             f.get("source_text"), now_iso()))
        return cur.lastrowid

    def update_invoice(self, invoice_id, **f):
        if not f:
            return
        sets, vals = [], []
        for k, v in f.items():
            sets.append(f"{k}=?")
            vals.append(json.dumps(v, ensure_ascii=False) if k in _JSON_FIELDS and v is not None else v)
        vals.append(invoice_id)
        self._exec(f"UPDATE invoices SET {', '.join(sets)} WHERE id=?", vals)

    def get(self, invoice_id, shop_id=None):
        q, args = "SELECT * FROM invoices WHERE id=?", [invoice_id]
        if shop_id is not None:
            q += " AND shop_id=?"
            args.append(str(shop_id))
        rows = self._q(q, args)
        return self._row(rows[0]) if rows else None

    def list(self, shop_id, status=None, day=None, customer=None, kind=None, since=None, until=None):
        q, args = "SELECT * FROM invoices WHERE shop_id=?", [str(shop_id)]
        if status:
            if isinstance(status, (list, tuple, set)):
                status = list(status)
                q += f" AND status IN ({','.join('?' * len(status))})"
                args += status
            else:
                q += " AND status=?"
                args.append(status)
        if day:
            q += " AND substr(created_at,1,10)=?"
            args.append(day if isinstance(day, str) else day.isoformat())
        if since:
            q += " AND substr(created_at,1,10)>=?"
            args.append(since if isinstance(since, str) else since.isoformat())
        if until:
            q += " AND substr(created_at,1,10)<=?"
            args.append(until if isinstance(until, str) else until.isoformat())
        if customer:
            q += " AND customer_name LIKE ?"
            args.append(f"%{customer}%")
        if kind:
            q += " AND kind=?"
            args.append(kind)
        q += " ORDER BY id"
        return [self._row(r) for r in self._q(q, args)]

    def events(self, shop_id, limit=50):
        rows = self._q("SELECT * FROM events WHERE shop_id=? ORDER BY id DESC LIMIT ?", (str(shop_id), limit))
        return [dict(r) for r in rows]

    def today(self):
        return date.today().isoformat()

    # ---------- quick replies ----------
    def quick_replies(self, shop_id, seed=True):
        rows = self._q("SELECT * FROM quick_replies WHERE shop_id=? ORDER BY pinned DESC, position, id", (str(shop_id),))
        if not rows and seed and not self._seeded(shop_id, "quick_replies"):
            self.reset_quick_replies(shop_id)
            return self.quick_replies(shop_id, seed=False)
        return [{**dict(r), "pinned": bool(r["pinned"])} for r in rows]

    def _seeded(self, shop_id, what):
        """True once defaults were planted, so deleting every quick reply does not bring them back."""
        return bool(self._q("SELECT 1 FROM shop_flags WHERE shop_id=? AND flag=?", (str(shop_id), f"seeded_{what}")))

    def reset_quick_replies(self, shop_id):
        with self._lock:
            self.conn.execute("DELETE FROM quick_replies WHERE shop_id=?", (str(shop_id),))
            for i, t in enumerate(DEFAULT_QUICK_REPLIES):
                self.conn.execute("INSERT INTO quick_replies (shop_id, text, pinned, position, created_at) VALUES (?,?,?,?,?)",
                                  (str(shop_id), t, 0, i, now_iso()))
            self.conn.commit()
        self._exec("INSERT OR IGNORE INTO shop_flags (shop_id, flag) VALUES (?, ?)", (str(shop_id), "seeded_quick_replies"))

    def add_quick_reply(self, shop_id, text, pinned=False):
        self.quick_replies(shop_id)  # make sure defaults exist first
        pos = self._q("SELECT COALESCE(MAX(position), -1) + 1 FROM quick_replies WHERE shop_id=?", (str(shop_id),))[0][0]
        cur = self._exec("INSERT INTO quick_replies (shop_id, text, pinned, position, created_at) VALUES (?,?,?,?,?)",
                         (str(shop_id), text, int(bool(pinned)), pos, now_iso()))
        return cur.lastrowid

    def get_quick_reply(self, qr_id, shop_id):
        rows = self._q("SELECT * FROM quick_replies WHERE id=? AND shop_id=?", (qr_id, str(shop_id)))
        return dict(rows[0]) if rows else None

    def update_quick_reply(self, qr_id, shop_id, **f):
        allowed = {k: v for k, v in f.items() if k in ("text", "pinned", "position") and v is not None}
        if "pinned" in allowed:
            allowed["pinned"] = int(bool(allowed["pinned"]))
        if not allowed:
            return
        sets = ", ".join(f"{k}=?" for k in allowed)
        self._exec(f"UPDATE quick_replies SET {sets} WHERE id=? AND shop_id=?", [*allowed.values(), qr_id, str(shop_id)])

    def move_quick_reply(self, qr_id, shop_id, direction):
        """Swap with the neighbour above (-1) or below (+1) in the displayed order, within the same pin group."""
        items = self.quick_replies(shop_id, seed=False)
        idx = next((i for i, x in enumerate(items) if x["id"] == qr_id), None)
        if idx is None:
            return
        j = idx + (1 if direction > 0 else -1)
        if not (0 <= j < len(items)) or items[j]["pinned"] != items[idx]["pinned"]:
            return
        items[idx], items[j] = items[j], items[idx]
        with self._lock:
            for pos, it in enumerate(items):
                self.conn.execute("UPDATE quick_replies SET position=? WHERE id=?", (pos, it["id"]))
            self.conn.commit()

    def delete_quick_reply(self, qr_id, shop_id):
        return self._exec("DELETE FROM quick_replies WHERE id=? AND shop_id=?", (qr_id, str(shop_id))).rowcount

    # ---------- customers ----------
    def customers(self, shop_id):
        return [dict(r) for r in self._q("SELECT * FROM customers WHERE shop_id=? ORDER BY last_seen DESC, id DESC",
                                         (str(shop_id),))]

    def get_customer(self, cid, shop_id):
        rows = self._q("SELECT * FROM customers WHERE id=? AND shop_id=?", (cid, str(shop_id)))
        return dict(rows[0]) if rows else None

    def upsert_customer(self, shop_id, name, normalized_name, customer_type, tax_number=None, default_payment=None):
        rows = self._q("SELECT * FROM customers WHERE shop_id=? AND normalized_name=?", (str(shop_id), normalized_name))
        if rows:
            c = dict(rows[0])
            self._exec("""UPDATE customers SET name=?, customer_type=?, tax_number=COALESCE(?, tax_number),
                          default_payment=COALESCE(?, default_payment), last_seen=? WHERE id=?""",
                       (name, customer_type, tax_number or None, default_payment, now_iso(), c["id"]))
            return c["id"]
        cur = self._exec("""INSERT INTO customers (shop_id, name, normalized_name, customer_type, tax_number,
                            default_payment, last_seen) VALUES (?,?,?,?,?,?,?)""",
                         (str(shop_id), name, normalized_name, customer_type, tax_number or None, default_payment,
                          now_iso()))
        return cur.lastrowid

    def update_customer(self, cid, shop_id, **f):
        allowed = {k: v for k, v in f.items()
                   if k in ("name", "normalized_name", "customer_type", "tax_number", "default_payment")}
        if not allowed:
            return
        sets = ", ".join(f"{k}=?" for k in allowed)
        self._exec(f"UPDATE customers SET {sets} WHERE id=? AND shop_id=?", [*allowed.values(), cid, str(shop_id)])

    def delete_customer(self, cid, shop_id):
        return self._exec("DELETE FROM customers WHERE id=? AND shop_id=?", (cid, str(shop_id))).rowcount

    # ---------- products (per-shop catalog) ----------
    def products(self, shop_id):
        return [dict(r) for r in self._q("SELECT * FROM products WHERE shop_id=? ORDER BY id", (str(shop_id),))]

    def has_products(self, shop_id):
        return bool(self._q("SELECT 1 FROM products WHERE shop_id=? LIMIT 1", (str(shop_id),)))

    def replace_products(self, shop_id, rows):
        with self._lock:
            self.conn.execute("DELETE FROM products WHERE shop_id=?", (str(shop_id),))
            for r in rows:
                self.conn.execute(
                    """INSERT INTO products (shop_id, sku, type, name, aliases, size, color, price_jod, tax_rate)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (str(shop_id), r["sku"], r["type"], r["name"], r.get("aliases", ""), r.get("size", ""),
                     r.get("color", ""), float(r["price_jod"]), float(r.get("tax_rate", 0.16))))
            self.conn.commit()

    def add_product(self, shop_id, r):
        cur = self._exec(
            """INSERT INTO products (shop_id, sku, type, name, aliases, size, color, price_jod, tax_rate)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (str(shop_id), r["sku"], r["type"], r["name"], r.get("aliases", ""), r.get("size", ""),
             r.get("color", ""), float(r["price_jod"]), float(r.get("tax_rate", 0.16))))
        return cur.lastrowid

    def update_product(self, pid, shop_id, **f):
        allowed = {k: v for k, v in f.items()
                   if k in ("type", "name", "aliases", "size", "color", "price_jod", "tax_rate") and v is not None}
        if not allowed:
            return
        sets = ", ".join(f"{k}=?" for k in allowed)
        self._exec(f"UPDATE products SET {sets} WHERE id=? AND shop_id=?", [*allowed.values(), pid, str(shop_id)])

    def delete_product(self, pid, shop_id):
        return self._exec("DELETE FROM products WHERE id=? AND shop_id=?", (pid, str(shop_id))).rowcount

    # ---------- shop settings ----------
    def settings(self, shop_id):
        rows = self._q("SELECT data FROM shop_settings WHERE shop_id=?", (str(shop_id),))
        data = dict(DEFAULT_SETTINGS)
        if rows:
            try:
                data.update(json.loads(rows[0]["data"]))
            except (ValueError, TypeError):
                pass
        return data

    def save_settings(self, shop_id, data):
        merged = {**self.settings(shop_id), **{k: v for k, v in data.items() if k in DEFAULT_SETTINGS}}
        self._exec("INSERT INTO shop_settings (shop_id, data) VALUES (?, ?) "
                   "ON CONFLICT(shop_id) DO UPDATE SET data=excluded.data",
                   (str(shop_id), json.dumps(merged, ensure_ascii=False)))
        return merged

    # ---------- housekeeping ----------
    def shops_with_activity(self):
        return [r[0] for r in self._q("SELECT DISTINCT shop_id FROM events")]

    def cleanup_old_web_sessions(self, days=7, prefix="web-"):
        """Delete demo shops (web-*) with no activity in the last `days` days. Returns the removed shop ids."""
        cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        like = prefix + "%"
        old = [r[0] for r in self._q(
            """SELECT shop_id FROM (
                 SELECT shop_id, MAX(ts) AS last FROM events WHERE shop_id LIKE ? GROUP BY shop_id
                 UNION ALL
                 SELECT shop_id, MAX(created_at) AS last FROM invoices WHERE shop_id LIKE ? GROUP BY shop_id
               ) GROUP BY shop_id HAVING MAX(last) < ?""", (like, like, cutoff))]
        if not old:
            return []
        with self._lock:
            for table in _SHOP_TABLES:
                self.conn.executemany(f"DELETE FROM {table} WHERE shop_id=?", [(s,) for s in old])
            self.conn.commit()
        return old
