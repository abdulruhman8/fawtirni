"""Settings, read from environment variables (or a .env file)."""
import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # dotenv is optional
    pass

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
RUNTIME_DIR = Path(os.getenv("FAWTIRNI_RUNTIME_DIR", ROOT / "runtime"))
RUNTIME_DIR.mkdir(parents=True, exist_ok=True)

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
# Model names change over time. Check the current free models in Google AI Studio.
# 3.1 Flash-Lite answered in about 1-3 s in our tests; bigger models were often overloaded (503) on the free tier.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
GEMINI_FALLBACK_MODELS = [m.strip() for m in os.getenv(
    "GEMINI_FALLBACK_MODELS", "gemini-3.5-flash-lite,gemini-3.5-flash").split(",") if m.strip()]

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")

# "mock" = in-process simulation of the national invoicing system (default for the prototype)
# "http" = send to JOFOTARA_URL (our FastAPI mock, or the real endpoint once credentials exist)
JOFOTARA_MODE = os.getenv("JOFOTARA_MODE", "mock")
JOFOTARA_URL = os.getenv("JOFOTARA_URL", "http://localhost:8000/core/invoices/")
JOFOTARA_CLIENT_ID = os.getenv("JOFOTARA_CLIENT_ID", "")
JOFOTARA_SECRET_KEY = os.getenv("JOFOTARA_SECRET_KEY", "")

PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000")

# Synthetic seller used in the demo (fictional shop)
SELLER_NAME = os.getenv("SELLER_NAME", "بوتيك الياسمين (محل تجريبي)")
SELLER_TAX_NUMBER = os.getenv("SELLER_TAX_NUMBER", "99999999")
SELLER_ACTIVITY_NUMBER = os.getenv("SELLER_ACTIVITY_NUMBER", "1234567")

# Catalog prices are retail prices that already include the 16% general sales tax.
PRICES_INCLUDE_TAX = True
ALLOWED_TAX_RATES = {0.0, 0.01, 0.02, 0.04, 0.05, 0.07, 0.08, 0.10, 0.16}

MAX_AGENT_STEPS = int(os.getenv("MAX_AGENT_STEPS", "8"))
DB_PATH = Path(os.getenv("FAWTIRNI_DB", RUNTIME_DIR / "fawtirni.db"))
INVOICE_DIR = RUNTIME_DIR / "invoices"
INVOICE_DIR.mkdir(parents=True, exist_ok=True)
