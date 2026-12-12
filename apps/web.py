"""Web app: owner chat UI (direct demo link for judges) + invoice pages + mock JoFotara endpoint.

Run:  uvicorn apps.web:app --host 0.0.0.0 --port 8000
"""
import asyncio
import csv
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fawtirni import config, invoice, jofotara, reports  # noqa: E402
from fawtirni.agent import FawtirniAgent, Reply, customer_key  # noqa: E402
from fawtirni.catalog import product_from_row  # noqa: E402
from fawtirni.llm import GeminiLLM, LLMError, UnavailableLLM  # noqa: E402

STATIC = Path(__file__).parent / "static"
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "8"))
RATE_LIMIT_PER_MIN = int(os.getenv("RATE_LIMIT_PER_MIN", "20"))
CLEANUP_DAYS = int(os.getenv("CLEANUP_DAYS", "7"))

@asynccontextmanager
async def lifespan(_app):
    try:
        maybe_cleanup(force=True)
    except Exception:  # noqa: BLE001
        pass
    yield


app = FastAPI(title="Fawtirni", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
_agent = None
_agent_lock = threading.Lock()
_BASE_FROM_ENV = bool(os.getenv("PUBLIC_BASE_URL"))


@app.middleware("http")
async def detect_base_url(request: Request, call_next):
    """Invoice links use the address the visitor actually used, unless PUBLIC_BASE_URL is set."""
    if not _BASE_FROM_ENV:
        proto = request.headers.get("x-forwarded-proto", request.url.scheme)
        host = request.headers.get("x-forwarded-host", request.headers.get("host", request.url.netloc))
        config.PUBLIC_BASE_URL = f"{proto}://{host}"
    return await call_next(request)


def agent() -> FawtirniAgent:
    global _agent
    with _agent_lock:
        if _agent is None:
            try:
                llm = GeminiLLM()
            except Exception as exc:  # noqa: BLE001  (no key: the rest of the site still works)
                llm = UnavailableLLM(str(exc))
            _agent = FawtirniAgent(llm)
    return _agent


# ---------------------------------------------------------------- protection for the public demo
class RateLimiter:
    """At most N chat messages per minute per shop and per IP, so nobody burns the free Gemini quota."""

    def __init__(self, per_minute):
        self.per_minute = per_minute
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, *keys) -> bool:
        now = time.time()
        with self.lock:
            for k in keys:
                q = self.hits[k]
                while q and q[0] < now - 60:
                    q.popleft()
                if len(q) >= self.per_minute:
                    return False
            for k in keys:
                self.hits[k].append(now)
            if len(self.hits) > 5000:  # forget idle keys
                for k in [k for k, q in self.hits.items() if not q or q[-1] < now - 60]:
                    self.hits.pop(k, None)
        return True


limiter = RateLimiter(RATE_LIMIT_PER_MIN)
_last_cleanup = 0.0


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?")


def maybe_cleanup(force=False):
    """Delete demo shops (web-*) idle for more than CLEANUP_DAYS days. Runs at most once an hour."""
    global _last_cleanup
    if not force and time.time() - _last_cleanup < 3600:
        return []
    _last_cleanup = time.time()
    a = agent()
    removed = a.store.cleanup_old_web_sessions(CLEANUP_DAYS)
    for sid in removed:
        a.sessions.pop(sid, None)
        a.traces.pop(sid, None)
        a.invalidate_catalog(sid)
        for f in config.INVOICE_DIR.glob(f"{sid}_*.html"):
            f.unlink(missing_ok=True)
    a.forget_idle_sessions()
    return removed


def to_ogg(data: bytes, mime: str) -> tuple[bytes, str]:
    """Chrome records webm/opus and Safari records mp4/aac; convert anything the LLM doesn't take to ogg."""
    base = mime.split(";")[0]
    if base in ("audio/ogg", "audio/wav", "audio/mp3", "audio/mpeg", "audio/flac", "audio/aac") or not shutil.which("ffmpeg"):
        return data, base
    with tempfile.TemporaryDirectory() as d:
        src, dst = Path(d) / "in.bin", Path(d) / "out.ogg"
        src.write_bytes(data)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-c:a", "libopus", str(dst)],
                       check=True, timeout=30)
        return dst.read_bytes(), "audio/ogg"


def pack(replies, shop_id):
    a = agent()
    return {"replies": [{"text": r.text, "buttons": r.buttons, "links": r.links, "kind": r.kind, "data": r.data}
                        for r in replies],
            "trace": a.trace_for(shop_id)}


def notice(text, kind="error"):
    return {"replies": [{"text": text, "buttons": [], "links": [], "kind": kind, "data": None}], "trace": []}


async def read_media(file: UploadFile | None, transcript: str = ""):
    """Returns (media, error_message). For voice notes, `transcript` is the browser's own speech-to-text (may be empty)."""
    if file is None or not file.filename:
        return None, None
    limit = MAX_UPLOAD_MB * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        return None, f"📎 الملف كبير ({MAX_UPLOAD_MB}MB حد أقصى). جرّب صورة أصغر أو رسالة صوتية أقصر."
    if not data:
        return None, "📎 الملف فاضي، جرّب مرة ثانية."
    mime = file.content_type or "application/octet-stream"
    if mime.startswith("audio") or mime.startswith("video/webm"):
        try:
            data, mime = await run_in_threadpool(to_ogg, data, mime.replace("video/", "audio/"))
        except Exception:  # noqa: BLE001
            return None, "🎤 ما قدرت أقرأ التسجيل الصوتي، جرّب تسجّل مرة ثانية."
        return (data, mime, "audio", (transcript or "").strip()[:2000]), None
    if mime.startswith("image"):
        return (data, mime, "image"), None
    return None, "📎 نوع الملف غير مدعوم. ابعت صورة أو رسالة صوتية."


def guard(request: Request, shop_id: str):
    """Common checks for chat endpoints. Returns an error payload or None."""
    if not shop_id or len(shop_id) > 64:
        return notice("رقم الجلسة غير صالح. اعمل جلسة جديدة.")
    if not limiter.allow(f"shop:{shop_id}", f"ip:{client_ip(request)}"):
        return notice(f"⏳ رسائل كثيرة بدقيقة وحدة (الحد {RATE_LIMIT_PER_MIN}). استنى شوي وجرّب، "
                      "حتى نحافظ على حصة النموذج المجانية.", kind="rate_limited")
    maybe_cleanup()
    return None


# ---------------------------------------------------------------- chat
@app.post("/api/message")
async def api_message(request: Request, shop_id: str = Form(...), text: str = Form(""),
                      file: UploadFile | None = File(None), transcript: str = Form("")):
    err = guard(request, shop_id)
    if err:
        return err
    media, merr = await read_media(file, transcript)
    if merr:
        return notice(merr)
    a = agent()
    replies = await run_in_threadpool(a.handle_message, shop_id, text or None, media)
    return pack(replies, shop_id)


@app.post("/api/message/stream")
async def api_message_stream(request: Request, shop_id: str = Form(...), text: str = Form(""),
                             file: UploadFile | None = File(None), transcript: str = Form("")):
    """Same as /api/message, but streams the agent's steps as Server-Sent Events, then the final replies."""
    err, media = guard(request, shop_id), None
    if not err:
        media, merr = await read_media(file, transcript)
        if merr:
            err = notice(merr)

    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def put(kind, payload):
        loop.call_soon_threadsafe(queue.put_nowait, (kind, payload))

    def work():
        try:
            replies = agent().handle_message(shop_id, text or None, media, on_step=lambda ev: put("step", ev))
            put("final", pack(replies, shop_id))
        except Exception as exc:  # noqa: BLE001
            put("final", notice(f"صار خطأ غير متوقع: {exc}"))

    if err:
        put("final", err)
    else:
        loop.run_in_executor(None, work)

    async def events():
        yield ": stream open\n\n"
        while True:
            try:
                kind, payload = await asyncio.wait_for(queue.get(), timeout=10)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"   # keeps proxies from closing a slow request
                continue
            yield f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            if kind == "final":
                break

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class Action(BaseModel):
    shop_id: str
    action: str


@app.post("/api/action")
async def api_action(body: Action):
    a = agent()
    replies = await run_in_threadpool(a.handle_action, body.shop_id, body.action)
    return pack(replies, body.shop_id)


@app.get("/api/state")
def api_state(shop_id: str):
    a = agent()
    rows = a.store.list(shop_id)
    settings = a.settings(shop_id)
    order = {"draft": 0, "approved": 1, "submitted": 2, "cancelled": 3}
    rows.sort(key=lambda r: (order.get(r["status"], 4), -r["id"]))   # drafts first, then newest submitted
    return {
        "summary": a.day_summary(shop_id),
        "invoices": [{**a._brief(r), "flags": r["flags"], "uuid": r["uuid"], "error": r["error"],
                      "customer_type": r["customer_type"], "ref_invoice_id": r["ref_invoice_id"],
                      "url": a.invoice_url(shop_id, r["id"]) if r["status"] == "submitted" else None,
                      "validation": invoice.validate(r, settings) if r["status"] == "draft" else []}
                     for r in rows],
        "events": a.store.events(shop_id, 30),
        "llm_ready": not isinstance(a.llm, UnavailableLLM),
    }


# ---------------------------------------------------------------- owner edits a draft before approving (P1.3)
class DraftEdit(BaseModel):
    shop_id: str
    customer_name: str | None = None
    customer_type: str | None = None
    buyer_tax_number: str | None = None
    payment: str | None = None
    lines: list[dict] | None = None


@app.post("/api/drafts/{inv_id}")
def api_edit_draft(inv_id: int, body: DraftEdit):
    """Saves the owner's corrections. Never submits: the draft stays waiting for approval."""
    changes = body.model_dump(exclude_unset=True)
    shop_id = changes.pop("shop_id")
    res = agent().owner_edit_draft(shop_id, inv_id, changes)
    if res.get("error"):
        return JSONResponse(res, status_code=400)
    return res


# ---------------------------------------------------------------- quick replies (P1.1)
class QuickReplyIn(BaseModel):
    shop_id: str
    text: str
    pinned: bool = False


class QuickReplyPatch(BaseModel):
    shop_id: str
    text: str | None = None
    pinned: bool | None = None
    position: int | None = None
    move: int | None = None      # -1 up, +1 down


class ShopOnly(BaseModel):
    shop_id: str


@app.get("/api/quick-replies")
def qr_list(shop_id: str):
    return {"items": agent().store.quick_replies(shop_id)}


@app.post("/api/quick-replies")
def qr_add(body: QuickReplyIn):
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "النص فاضي")
    if len(text) > 300:
        raise HTTPException(400, "الرسالة الجاهزة طويلة (300 حرف حد أقصى)")
    store = agent().store
    store.add_quick_reply(body.shop_id, text, body.pinned)
    return {"items": store.quick_replies(body.shop_id)}


@app.patch("/api/quick-replies/{qr_id}")
def qr_patch(qr_id: int, body: QuickReplyPatch):
    store = agent().store
    if not store.get_quick_reply(qr_id, body.shop_id):
        raise HTTPException(404, "غير موجودة")
    if body.text is not None and not body.text.strip():
        raise HTTPException(400, "النص فاضي")
    store.update_quick_reply(qr_id, body.shop_id, text=body.text.strip() if body.text else None,
                             pinned=body.pinned, position=body.position)
    if body.move:
        store.move_quick_reply(qr_id, body.shop_id, body.move)
    return {"items": store.quick_replies(body.shop_id)}


@app.delete("/api/quick-replies/{qr_id}")
def qr_delete(qr_id: int, shop_id: str):
    store = agent().store
    if not store.delete_quick_reply(qr_id, shop_id):
        raise HTTPException(404, "غير موجودة")
    return {"items": store.quick_replies(shop_id)}


@app.post("/api/quick-replies/reset")
def qr_reset(body: ShopOnly):
    store = agent().store
    store.reset_quick_replies(body.shop_id)
    return {"items": store.quick_replies(body.shop_id)}


# ---------------------------------------------------------------- customers memory (P1.4)
class CustomerIn(BaseModel):
    shop_id: str
    name: str | None = None
    customer_type: str | None = None
    tax_number: str | None = None
    default_payment: str | None = None


def _check_customer(body: CustomerIn):
    if body.customer_type is not None and body.customer_type not in ("consumer", "business"):
        raise HTTPException(400, "نوع الزبون غير صالح")
    if body.default_payment not in (None, "", "cash", "credit"):
        raise HTTPException(400, "طريقة الدفع غير صالحة")
    tin = (body.tax_number or "").strip()
    if tin and (not tin.isdigit() or not 8 <= len(tin) <= 10):
        raise HTTPException(400, "الرقم الضريبي لازم يكون 8 إلى 10 أرقام")


@app.get("/api/customers")
def customers_list(shop_id: str):
    return {"items": agent().store.customers(shop_id)}


@app.post("/api/customers")
def customers_add(body: CustomerIn):
    _check_customer(body)
    if not (body.name or "").strip():
        raise HTTPException(400, "اسم الزبون فاضي")
    store = agent().store
    store.upsert_customer(body.shop_id, body.name.strip(), customer_key(body.name), body.customer_type or "consumer",
                          (body.tax_number or "").strip() or None, body.default_payment or None)
    return {"items": store.customers(body.shop_id)}


@app.patch("/api/customers/{cid}")
def customers_patch(cid: int, body: CustomerIn):
    _check_customer(body)
    store = agent().store
    if not store.get_customer(cid, body.shop_id):
        raise HTTPException(404, "غير موجود")
    f = body.model_dump(exclude_unset=True)
    f.pop("shop_id")
    if "name" in f:
        if not (f["name"] or "").strip():
            raise HTTPException(400, "اسم الزبون فاضي")
        f["name"] = f["name"].strip()
        f["normalized_name"] = customer_key(f["name"])
    if "tax_number" in f:
        f["tax_number"] = (f["tax_number"] or "").strip() or None
    if "default_payment" in f:
        f["default_payment"] = f["default_payment"] or None
    store.update_customer(cid, body.shop_id, **f)
    store.log(body.shop_id, "owner", "customer_edited", {"customer_id": cid})
    return {"items": store.customers(body.shop_id)}


@app.delete("/api/customers/{cid}")
def customers_delete(cid: int, shop_id: str):
    store = agent().store
    if not store.delete_customer(cid, shop_id):
        raise HTTPException(404, "غير موجود")
    store.log(shop_id, "owner", "customer_deleted", {"customer_id": cid})
    return {"items": store.customers(shop_id)}


# ---------------------------------------------------------------- catalog management (P2.1)
class ProductIn(BaseModel):
    shop_id: str
    name: str | None = None
    type: str | None = None
    aliases: str | None = None
    size: str | None = None
    color: str | None = None
    price_jod: float | None = None
    tax_rate: float | None = None


def _product_rows(shop_id):
    a = agent()
    rows = a.store.products(shop_id)
    if rows:
        return rows, True
    return [{"id": None, **p.public(), "aliases": "|".join(p.aliases)} for p in a.catalog.products], False


def _check_product(body: ProductIn, partial=False):
    if not partial and not (body.name or "").strip():
        raise HTTPException(400, "اسم الصنف فاضي")
    if body.price_jod is not None and not (0 < body.price_jod < 100000):
        raise HTTPException(400, "السعر لازم يكون أكبر من صفر")
    if body.tax_rate is not None and body.tax_rate not in config.ALLOWED_TAX_RATES:
        raise HTTPException(400, "نسبة الضريبة غير معروفة")
    if not partial and body.price_jod is None:
        raise HTTPException(400, "السعر مطلوب")


@app.get("/api/products")
def products_list(shop_id: str):
    rows, custom = _product_rows(shop_id)
    return {"items": rows, "custom": custom}


@app.post("/api/products")
def products_add(body: ProductIn):
    _check_product(body)
    a = agent()
    a.ensure_shop_catalog(body.shop_id)
    existing = {r["sku"] for r in a.store.products(body.shop_id)}
    n = len(existing) + 1
    while f"SKU-{n:03d}" in existing:
        n += 1
    name = body.name.strip()
    aliases = (body.aliases or "").strip()
    a.store.add_product(body.shop_id, {
        "sku": f"SKU-{n:03d}", "type": (body.type or "").strip() or customer_key(name).replace(" ", "_"),
        "name": name, "aliases": aliases, "size": (body.size or "").strip(), "color": (body.color or "").strip(),
        "price_jod": body.price_jod, "tax_rate": body.tax_rate if body.tax_rate is not None else 0.16})
    a.invalidate_catalog(body.shop_id)
    a.store.log(body.shop_id, "owner", "product_added", {"name": name, "price": body.price_jod})
    return {"items": a.store.products(body.shop_id), "custom": True}


@app.patch("/api/products/{pid}")
def products_patch(pid: int, body: ProductIn):
    _check_product(body, partial=True)
    a = agent()
    f = body.model_dump(exclude_unset=True)
    f.pop("shop_id")
    for k in ("name", "type", "aliases", "size", "color"):
        if k in f and f[k] is not None:
            f[k] = f[k].strip()
    if "name" in f and not f["name"]:
        raise HTTPException(400, "اسم الصنف فاضي")
    a.store.update_product(pid, body.shop_id, **f)
    a.invalidate_catalog(body.shop_id)
    a.store.log(body.shop_id, "owner", "product_edited", {"product_id": pid, **f})
    return {"items": a.store.products(body.shop_id), "custom": True}


@app.post("/api/products/customize")
def products_customize(body: ShopOnly):
    """Make the shop's own editable copy of the default catalog."""
    a = agent()
    a.ensure_shop_catalog(body.shop_id)
    return {"items": a.store.products(body.shop_id), "custom": True}


@app.delete("/api/products/{pid}")
def products_delete(pid: int, shop_id: str):
    a = agent()
    if not a.store.delete_product(pid, shop_id):
        raise HTTPException(404, "غير موجود")
    a.invalidate_catalog(shop_id)
    a.store.log(shop_id, "owner", "product_deleted", {"product_id": pid})
    return {"items": a.store.products(shop_id), "custom": True}


@app.post("/api/products/reset")
def products_reset(body: ShopOnly):
    a = agent()
    a.store.replace_products(body.shop_id, [])
    a.invalidate_catalog(body.shop_id)
    a.store.log(body.shop_id, "owner", "catalog_reset")
    rows, custom = _product_rows(body.shop_id)
    return {"items": rows, "custom": custom}


CSV_FIELDS = ["sku", "type", "name", "aliases", "size", "color", "price_jod", "tax_rate"]


@app.get("/api/products/export.csv")
def products_export(shop_id: str):
    rows, _ = _product_rows(shop_id)
    buf = io.StringIO()
    buf.write("﻿")
    w = csv.DictWriter(buf, fieldnames=CSV_FIELDS, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=catalog.csv"})


@app.post("/api/products/import")
async def products_import(shop_id: str = Form(...), file: UploadFile = File(...)):
    data = await file.read(2 * 1024 * 1024 + 1)
    if len(data) > 2 * 1024 * 1024:
        raise HTTPException(400, "الملف كبير (2MB حد أقصى)")
    try:
        text = data.decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(text)))
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "الملف لازم يكون CSV بترميز UTF-8")
    if not rows or not {"name", "price_jod"} <= set(rows[0].keys()):
        raise HTTPException(400, "لازم يكون فيه أعمدة name و price_jod على الأقل (والأفضل: " + ", ".join(CSV_FIELDS) + ")")
    clean, seen = [], set()
    for i, r in enumerate(rows, 1):
        try:
            name = (r.get("name") or "").strip()
            price = float(r.get("price_jod") or 0)
            tax = float(r.get("tax_rate") or 0.16)
        except ValueError:
            raise HTTPException(400, f"السطر {i}: السعر أو الضريبة مش رقم")
        if not name or price <= 0:
            raise HTTPException(400, f"السطر {i}: الاسم فاضي أو السعر غير صالح")
        if tax not in config.ALLOWED_TAX_RATES:
            raise HTTPException(400, f"السطر {i}: نسبة الضريبة غير معروفة")
        sku = (r.get("sku") or "").strip() or f"SKU-{i:03d}"
        if sku in seen:
            sku = f"{sku}-{i}"
        seen.add(sku)
        row = {"sku": sku, "type": (r.get("type") or "").strip() or customer_key(name).replace(" ", "_"), "name": name,
               "aliases": (r.get("aliases") or "").strip(), "size": (r.get("size") or "").strip(),
               "color": (r.get("color") or "").strip(), "price_jod": price, "tax_rate": tax}
        product_from_row(row)  # raises on anything odd
        clean.append(row)
    if len(clean) > 5000:
        raise HTTPException(400, "الحد الأقصى 5000 صنف")
    a = agent()
    a.store.replace_products(shop_id, clean)
    a.invalidate_catalog(shop_id)
    a.store.log(shop_id, "owner", "catalog_imported", {"count": len(clean)})
    return {"items": a.store.products(shop_id), "custom": True, "imported": len(clean)}


# ---------------------------------------------------------------- shop settings (P2.2)
class SettingsIn(BaseModel):
    shop_id: str
    seller_name: str | None = None
    seller_tax_number: str | None = None
    activity_number: str | None = None
    close_time: str | None = None
    default_payment: str | None = None
    price_flag_enabled: bool | None = None
    price_tolerance_pct: float | None = None


@app.get("/api/settings")
def settings_get(shop_id: str):
    a = agent()
    return {"settings": a.settings(shop_id),
            "accountant_url": f"{config.PUBLIC_BASE_URL}/accountant/{shop_id}/{a.shop_token(shop_id)}"}


@app.put("/api/settings")
def settings_put(body: SettingsIn):
    f = {k: v for k, v in body.model_dump(exclude_unset=True).items() if k != "shop_id" and v is not None}
    if "seller_name" in f and not f["seller_name"].strip():
        raise HTTPException(400, "اسم المحل فاضي")
    if "seller_tax_number" in f:
        t = f["seller_tax_number"].strip()
        if not t.isdigit() or not 8 <= len(t) <= 10:
            raise HTTPException(400, "الرقم الضريبي للمحل لازم يكون 8 إلى 10 أرقام")
        f["seller_tax_number"] = t
    if "close_time" in f:
        try:
            hh, mm = (int(x) for x in f["close_time"].split(":")[:2])
            assert 0 <= hh <= 23 and 0 <= mm <= 59
            f["close_time"] = f"{hh:02d}:{mm:02d}"
        except Exception:  # noqa: BLE001
            raise HTTPException(400, "وقت الإغلاق لازم يكون بصيغة 21:00")
    if "default_payment" in f and f["default_payment"] not in ("cash", "credit"):
        raise HTTPException(400, "طريقة الدفع غير صالحة")
    if "price_tolerance_pct" in f and not 0 <= f["price_tolerance_pct"] <= 50:
        raise HTTPException(400, "نسبة التسامح بين 0 و 50%")
    a = agent()
    saved = a.store.save_settings(body.shop_id, f)
    a.store.log(body.shop_id, "owner", "settings_saved", {k: v for k, v in f.items()})
    return {"settings": saved}


# ---------------------------------------------------------------- reports (P2.4)
@app.get("/api/reports")
def api_reports(shop_id: str, days: int = 7):
    a = agent()
    return {**reports.build_report(a.store, shop_id, days), "price_suggestions": a.price_suggestions(shop_id)}


@app.get("/api/export.csv")
def api_export(shop_id: str, start: str | None = None, end: str | None = None, include_drafts: bool = False):
    status = None if include_drafts else ("submitted",)
    data = reports.export_csv(agent().store, shop_id, start or None, end or None, status)
    name = f"fawtirni_{start or 'all'}_{end or date.today().isoformat()}.csv"
    return Response(data, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f"attachment; filename={name}"})


@app.get("/report", response_class=HTMLResponse)
def report_page(shop_id: str, days: int = 7):
    a = agent()
    return reports.report_page(a.store, shop_id, days, a.settings(shop_id))


# ---------------------------------------------------------------- accountant read-only view (P3.7)
@app.get("/accountant/{shop_id}/{token}", response_class=HTMLResponse)
def accountant(shop_id: str, token: str):
    a = agent()
    if token != a.shop_token(shop_id):
        raise HTTPException(404, "غير موجود")
    return reports.accountant_page(a.store, shop_id, a.settings(shop_id), token,
                                   invoice_url=lambda i: a.invoice_url(shop_id, i))


@app.get("/accountant/{shop_id}/{token}/export.csv")
def accountant_csv(shop_id: str, token: str):
    a = agent()
    if token != a.shop_token(shop_id):
        raise HTTPException(404, "غير موجود")
    return Response(reports.export_csv(a.store, shop_id), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=fawtirni_accountant.csv"})


# ---------------------------------------------------------------- accuracy dashboard (P2.5)
@app.get("/eval", response_class=HTMLResponse)
def eval_page():
    report = None
    for p in (config.RUNTIME_DIR / "eval_report.json", config.ROOT / "docs" / "eval_report.json"):
        if p.exists():
            try:
                report = json.loads(p.read_text(encoding="utf-8"))
                break
            except ValueError:
                pass
    return reports.eval_page(report)


# ---------------------------------------------------------------- invoices + mock national system
@app.get("/invoice/{inv_id}/{token}", response_class=HTMLResponse)
def invoice_page(inv_id: int, token: str):
    a = agent()
    d = a.store.get(inv_id)
    if not d or a.invoice_token(d["shop_id"], inv_id) != token:
        raise HTTPException(404, "غير موجودة")
    seller = invoice.seller_info(a.settings(d["shop_id"]))
    return invoice.render_html(d, seller=seller, url=a.invoice_url(d["shop_id"], inv_id))


@app.post("/core/invoices/")
def mock_jofotara_endpoint(body: dict):
    """HTTP version of the simulated national invoicing system (JOFOTARA_MODE=http)."""
    return JSONResponse(jofotara.mock_submit(body.get("invoice", "")))


@app.get("/health")
def health():
    return {"ok": True, "model": config.GEMINI_MODEL, "jofotara_mode": config.JOFOTARA_MODE,
            "llm_ready": not isinstance(agent().llm, UnavailableLLM)}


def _asset_version() -> str:
    h = hashlib.sha1()
    for p in sorted(STATIC.glob("*.*")):
        h.update(p.read_bytes())
    return h.hexdigest()[:8]


_VERSION = _asset_version()


@app.get("/", response_class=HTMLResponse)
def index():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    return html.replace("{{V}}", _VERSION)


__all__ = ["app", "agent", "Reply", "LLMError"]
