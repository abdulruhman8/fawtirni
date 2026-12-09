"""Web app: owner chat UI (direct demo link for judges) + invoice pages + mock JoFotara endpoint.

Run:  uvicorn apps.web:app --host 0.0.0.0 --port 8000
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fawtirni import config, invoice, jofotara  # noqa: E402
from fawtirni.agent import FawtirniAgent  # noqa: E402
from fawtirni.llm import GeminiLLM  # noqa: E402

app = FastAPI(title="Fawtirni")
_agent = None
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
    if _agent is None:
        _agent = FawtirniAgent(GeminiLLM())
    return _agent


def to_ogg(data: bytes, mime: str) -> tuple[bytes, str]:
    """Browsers record webm/opus; convert to ogg (well supported by the LLM) when ffmpeg exists."""
    if "webm" not in mime or not shutil.which("ffmpeg"):
        return data, mime.split(";")[0]
    with tempfile.TemporaryDirectory() as d:
        src, dst = Path(d) / "in.webm", Path(d) / "out.ogg"
        src.write_bytes(data)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-c:a", "libopus", str(dst)], check=True)
        return dst.read_bytes(), "audio/ogg"


def pack(replies):
    a = agent()
    return {"replies": [{"text": r.text, "buttons": r.buttons, "links": r.links} for r in replies],
            "trace": a.last_trace}


@app.post("/api/message")
async def api_message(shop_id: str = Form(...), text: str = Form(""), file: UploadFile | None = File(None)):
    media = None
    if file is not None and file.filename:
        data = await file.read()
        mime = file.content_type or "application/octet-stream"
        if mime.startswith("audio") or mime.startswith("video/webm"):
            data, mime = to_ogg(data, mime.replace("video/", "audio/"))
            media = (data, mime, "audio")
        elif mime.startswith("image"):
            media = (data, mime, "image")
        else:
            raise HTTPException(400, "نوع الملف غير مدعوم")
    a = agent()
    a.last_trace = []
    return pack(a.handle_message(shop_id, text or None, media))


class Action(BaseModel):
    shop_id: str
    action: str


@app.post("/api/action")
def api_action(body: Action):
    a = agent()
    a.last_trace = []
    return pack(a.handle_action(body.shop_id, body.action))


@app.get("/api/state")
def api_state(shop_id: str):
    a = agent()
    rows = a.store.list(shop_id)
    return {
        "invoices": [{**a._brief(r), "flags": r["flags"], "uuid": r["uuid"], "error": r["error"],
                      "url": a.invoice_url(shop_id, r["id"]) if r["status"] == "submitted" else None,
                      "validation": invoice.validate(r) if r["status"] == "draft" else []}
                     for r in reversed(rows)],
        "events": a.store.events(shop_id, 30),
    }


@app.get("/invoice/{inv_id}/{token}", response_class=HTMLResponse)
def invoice_page(inv_id: int, token: str):
    a = agent()
    d = a.store.get(inv_id)
    if not d or a.invoice_token(d["shop_id"], inv_id) != token:
        raise HTTPException(404, "غير موجودة")
    return invoice.render_html(d)


@app.post("/core/invoices/")
def mock_jofotara_endpoint(body: dict):
    """HTTP version of the simulated national invoicing system (JOFOTARA_MODE=http)."""
    return JSONResponse(jofotara.mock_submit(body.get("invoice", "")))


@app.get("/health")
def health():
    return {"ok": True, "model": config.GEMINI_MODEL, "jofotara_mode": config.JOFOTARA_MODE}


@app.get("/", response_class=HTMLResponse)
def index():
    return (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
