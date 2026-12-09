"""Invoice maths, validation, UBL 2.1 XML and the printable HTML invoice.

The XML follows the general UBL 2.1 Invoice structure. It is a simplified profile for the prototype,
not a certified implementation of the national e-invoicing technical guide.
"""
import base64
import html
import io
from datetime import datetime
from xml.etree import ElementTree as ET

from . import config

NS = {
    "": "urn:oasis:names:specification:ubl:schema:xsd:Invoice-2",
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
}
for _p, _u in NS.items():
    ET.register_namespace(_p, _u)


def r3(x: float) -> float:
    """Jordanian dinar has 3 decimal places (fils)."""
    return round(x + 1e-9, 3)


def build_lines(raw_lines, catalog):
    """raw_lines: [{sku, qty, unit_price}] -> priced lines + flags for anything unusual."""
    lines, flags = [], []
    for i, rl in enumerate(raw_lines, 1):
        p = catalog.get(rl.get("sku", ""))
        qty = float(rl.get("qty") or 0)
        price = rl.get("unit_price")
        if p is None:
            flags.append(f"البند {i}: الصنف غير موجود في الكتالوج ({rl.get('sku')})")
            continue
        if price in (None, ""):
            price = p.price_jod
        price = float(price)
        if abs(price - p.price_jod) > 0.001:
            flags.append(f"البند {i} ({p.name}): السعر {price:g} يختلف عن سعر الكتالوج {p.price_jod:g}")
        gross = qty * price
        if config.PRICES_INCLUDE_TAX:
            net = gross / (1 + p.tax_rate)
        else:
            net = gross
        tax = net * p.tax_rate
        lines.append({
            "sku": p.sku, "name": p.name, "size": p.size, "color": p.color,
            "qty": qty, "unit_price": r3(price), "tax_rate": p.tax_rate,
            "net": r3(net), "tax": r3(tax), "total": r3(net + tax),
        })
    return lines, flags


def totals(lines):
    net = r3(sum(l["net"] for l in lines))
    tax = r3(sum(l["tax"] for l in lines))
    return {"net": net, "tax": tax, "total": r3(net + tax), "currency": "JOD"}


def validate(inv: dict) -> list[str]:
    """Rules checked before an invoice can be sent for approval / submission."""
    errs = []
    if not config.SELLER_TAX_NUMBER:
        errs.append("الرقم الضريبي للبائع غير مضبوط")
    if not inv.get("lines"):
        errs.append("الفاتورة بدون بنود")
    for i, l in enumerate(inv.get("lines", []), 1):
        if l["qty"] <= 0:
            errs.append(f"البند {i}: الكمية يجب أن تكون أكبر من صفر")
        if l["unit_price"] <= 0:
            errs.append(f"البند {i}: السعر يجب أن يكون أكبر من صفر")
        if l["tax_rate"] not in config.ALLOWED_TAX_RATES:
            errs.append(f"البند {i}: نسبة ضريبة غير معروفة {l['tax_rate']}")
    if inv.get("customer_type") == "business":
        tin = (inv.get("buyer_tax_number") or "").strip()
        if not tin.isdigit() or not (8 <= len(tin) <= 10):
            errs.append("فاتورة لمنشأة تحتاج الرقم الضريبي للمشتري (8 إلى 10 أرقام)")
    if inv.get("payment") not in ("cash", "credit"):
        errs.append("طريقة الدفع غير معروفة")
    if inv.get("kind") == "credit_note" and not inv.get("ref_invoice_id"):
        errs.append("الإشعار الدائن يجب أن يرتبط بفاتورة أصلية مرفوعة")
    t = totals(inv.get("lines", []))
    if inv.get("totals") and abs(t["total"] - inv["totals"].get("total", 0)) > 0.002:
        errs.append("المجاميع غير متطابقة مع البنود")
    return errs


def _el(parent, tag, text=None, **attrs):
    prefix, name = tag.split(":") if ":" in tag else ("", tag)
    e = ET.SubElement(parent, f"{{{NS[prefix]}}}{name}", attrs)
    if text is not None:
        e.text = str(text)
    return e


def to_ubl_xml(inv: dict) -> str:
    root = ET.Element(f"{{{NS['']}}}Invoice")
    _el(root, "cbc:ProfileID", "reporting:1.0")
    _el(root, "cbc:ID", f"FWT-{inv['id']:06d}")
    _el(root, "cbc:IssueDate", (inv.get("created_at") or datetime.now().isoformat())[:10])
    type_code = "381" if inv.get("kind") == "credit_note" else "388"
    _el(root, "cbc:InvoiceTypeCode", type_code, name="012" if inv.get("payment") == "cash" else "022")
    _el(root, "cbc:DocumentCurrencyCode", "JOD")
    _el(root, "cbc:TaxCurrencyCode", "JOD")
    if inv.get("kind") == "credit_note":
        br = _el(root, "cac:BillingReference")
        ref = _el(br, "cac:InvoiceDocumentReference")
        _el(ref, "cbc:ID", f"FWT-{inv['ref_invoice_id']:06d}")
    sup = _el(_el(root, "cac:AccountingSupplierParty"), "cac:Party")
    _el(_el(sup, "cac:PartyTaxScheme"), "cbc:CompanyID", config.SELLER_TAX_NUMBER)
    _el(_el(sup, "cac:PartyLegalEntity"), "cbc:RegistrationName", config.SELLER_NAME)
    cus = _el(_el(root, "cac:AccountingCustomerParty"), "cac:Party")
    pid = _el(cus, "cac:PartyIdentification")
    _el(pid, "cbc:ID", inv.get("buyer_tax_number") or "", schemeID="TN" if inv.get("buyer_tax_number") else "NIN")
    _el(_el(cus, "cac:PartyLegalEntity"), "cbc:RegistrationName", inv.get("customer_name") or "زبون نقدي")
    t = inv["totals"]
    tt = _el(root, "cac:TaxTotal")
    _el(tt, "cbc:TaxAmount", f"{t['tax']:.3f}", currencyID="JO")
    lmt = _el(root, "cac:LegalMonetaryTotal")
    _el(lmt, "cbc:TaxExclusiveAmount", f"{t['net']:.3f}", currencyID="JO")
    _el(lmt, "cbc:TaxInclusiveAmount", f"{t['total']:.3f}", currencyID="JO")
    _el(lmt, "cbc:PayableAmount", f"{t['total']:.3f}", currencyID="JO")
    for i, l in enumerate(inv["lines"], 1):
        il = _el(root, "cac:InvoiceLine")
        _el(il, "cbc:ID", i)
        _el(il, "cbc:InvoicedQuantity", f"{l['qty']:g}", unitCode="PCE")
        _el(il, "cbc:LineExtensionAmount", f"{l['net']:.3f}", currencyID="JO")
        ltt = _el(il, "cac:TaxTotal")
        _el(ltt, "cbc:TaxAmount", f"{l['tax']:.3f}", currencyID="JO")
        _el(ltt, "cbc:RoundingAmount", f"{l['total']:.3f}", currencyID="JO")
        sub = _el(ltt, "cac:TaxSubtotal")
        _el(_el(sub, "cac:TaxCategory"), "cbc:Percent", f"{l['tax_rate'] * 100:g}")
        item = _el(il, "cac:Item")
        _el(item, "cbc:Name", f"{l['name']} {l['color']} {l['size']}".strip())
        net_unit = l["net"] / l["qty"] if l["qty"] else 0
        _el(_el(il, "cac:Price"), "cbc:PriceAmount", f"{net_unit:.3f}", currencyID="JO")
    return ET.tostring(root, encoding="unicode", xml_declaration=True)


def qr_png_b64(data: str) -> str:
    import qrcode
    img = qrcode.make(data)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def render_html(inv: dict) -> str:
    """Printable Arabic invoice page with the QR returned by the invoicing system."""
    e = html.escape
    title = "إشعار دائن" if inv.get("kind") == "credit_note" else "فاتورة ضريبية"
    rows = "".join(
        f"<tr><td>{i}</td><td>{e(l['name'])} - {e(l['color'])} - {e(l['size'])}</td><td>{l['qty']:g}</td>"
        f"<td>{l['unit_price']:.3f}</td><td>{l['net']:.3f}</td><td>{l['tax']:.3f}</td><td>{l['total']:.3f}</td></tr>"
        for i, l in enumerate(inv["lines"], 1))
    t = inv["totals"]
    qr = f'<img alt="QR" src="data:image/png;base64,{qr_png_b64(inv["qr"])}" width="150">' if inv.get("qr") else ""
    status = {"submitted": "مرفوعة على نظام الفوترة (محاكاة)", "draft": "مسودة - لم تُرفع"}.get(inv["status"], inv["status"])
    return f"""<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<title>{title} FWT-{inv['id']:06d}</title>
<style>body{{font-family:Tahoma,Arial,sans-serif;max-width:800px;margin:24px auto;color:#222}}
table{{width:100%;border-collapse:collapse;margin:16px 0}}td,th{{border:1px solid #ccc;padding:6px;text-align:center}}
th{{background:#f3f3f3}}.top{{display:flex;justify-content:space-between;align-items:flex-start}}
.muted{{color:#666;font-size:13px}}.tot td{{font-weight:bold}}</style></head><body>
<div class="top"><div><h2>{title}</h2>
<div>رقم الفاتورة: FWT-{inv['id']:06d}</div><div>التاريخ: {e((inv.get('created_at') or '')[:10])}</div>
<div>البائع: {e(config.SELLER_NAME)} · الرقم الضريبي: {e(config.SELLER_TAX_NUMBER)}</div>
<div>المشتري: {e(inv.get('customer_name') or 'زبون نقدي')}{' · الرقم الضريبي: ' + e(inv['buyer_tax_number']) if inv.get('buyer_tax_number') else ''}</div>
<div>الدفع: {'نقدي' if inv.get('payment') == 'cash' else 'آجل (ذمم)'}</div>
{f"<div>مرجع الفاتورة الأصلية: FWT-{inv['ref_invoice_id']:06d}</div>" if inv.get('ref_invoice_id') else ''}
</div><div>{qr}</div></div>
<table><tr><th>#</th><th>الصنف</th><th>الكمية</th><th>سعر الوحدة (شامل)</th><th>قبل الضريبة</th><th>الضريبة</th><th>المجموع</th></tr>
{rows}<tr class="tot"><td colspan="4">المجموع</td><td>{t['net']:.3f}</td><td>{t['tax']:.3f}</td><td>{t['total']:.3f} د.أ</td></tr></table>
<div class="muted">الحالة: {e(status)}{' · الرقم الموحد: ' + e(inv['uuid']) if inv.get('uuid') else ''}</div>
<div class="muted">نموذج أولي لمسابقة RoboCraft 2.0.0 · بيانات مصطنعة · الرفع على نسخة محاكاة لنظام الفوترة الوطني</div>
</body></html>"""
