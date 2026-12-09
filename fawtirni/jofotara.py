"""Connection to the national invoicing system (JoFotara).

The prototype talks to a MOCK that checks the XML and returns a unique invoice ID + QR,
or a rejection reason. Real submission needs a registered taxpayer account and API
credentials (Client-Id / Secret-Key), which a student team does not have.
Switching to the real system = change JOFOTARA_MODE/URL and the two keys.
"""
import base64
import hashlib
import uuid
from xml.etree import ElementTree as ET

from . import config
from .invoice import NS

_seen_ids: set[str] = set()


def mock_submit(xml_b64: str) -> dict:
    """Simulated clearance: structural + arithmetic checks, then a UUID and QR payload."""
    errors = []
    try:
        xml = base64.b64decode(xml_b64).decode("utf-8")
        root = ET.fromstring(xml)
    except Exception as exc:  # noqa: BLE001
        return {"status": "REJECTED", "errors": [f"XML غير صالح: {exc}"]}

    def find(path):
        el = root.find(path, {"cac": NS["cac"], "cbc": NS["cbc"]})
        return el.text if el is not None else None

    inv_id = find("cbc:ID")
    if not inv_id:
        errors.append("رقم الفاتورة مفقود")
    elif inv_id in _seen_ids:
        errors.append("رقم الفاتورة مكرر: سبق رفع فاتورة بنفس الرقم")
    if not find("cac:AccountingSupplierParty/cac:Party/cac:PartyTaxScheme/cbc:CompanyID"):
        errors.append("الرقم الضريبي للبائع مفقود")
    lines = root.findall("cac:InvoiceLine", {"cac": NS["cac"]})
    if not lines:
        errors.append("لا توجد بنود")
    line_sum = 0.0
    for ln in lines:
        amt = ln.find("cbc:LineExtensionAmount", {"cbc": NS["cbc"]})
        line_sum += float(amt.text) if amt is not None else 0
    total_net = float(find("cac:LegalMonetaryTotal/cbc:TaxExclusiveAmount") or 0)
    if abs(line_sum - total_net) > 0.01:
        errors.append(f"مجموع البنود {line_sum:.3f} لا يساوي الإجمالي قبل الضريبة {total_net:.3f}")
    buyer_id = root.find("cac:AccountingCustomerParty/cac:Party/cac:PartyIdentification/cbc:ID",
                         {"cac": NS["cac"], "cbc": NS["cbc"]})
    if buyer_id is not None and buyer_id.get("schemeID") == "TN" and not (buyer_id.text or "").isdigit():
        errors.append("الرقم الضريبي للمشتري غير صالح")
    if errors:
        return {"status": "REJECTED", "errors": errors}
    _seen_ids.add(inv_id)
    inv_uuid = str(uuid.uuid4())
    digest = hashlib.sha256(xml.encode()).hexdigest()[:16]
    qr = f"JOFOTARA-MOCK|{inv_id}|{inv_uuid}|{find('cac:LegalMonetaryTotal/cbc:PayableAmount')}|{digest}"
    return {"status": "ACCEPTED", "uuid": inv_uuid, "qr": qr}


def submit(xml: str) -> dict:
    xml_b64 = base64.b64encode(xml.encode("utf-8")).decode()
    if config.JOFOTARA_MODE == "mock":
        return mock_submit(xml_b64)
    import httpx
    headers = {"Client-Id": config.JOFOTARA_CLIENT_ID, "Secret-Key": config.JOFOTARA_SECRET_KEY,
               "Content-Type": "application/json"}
    try:
        r = httpx.post(config.JOFOTARA_URL, json={"invoice": xml_b64}, headers=headers, timeout=30)
        return r.json()
    except Exception as exc:  # noqa: BLE001
        return {"status": "REJECTED", "errors": [f"تعذّر الاتصال بنظام الفوترة: {exc}"]}
