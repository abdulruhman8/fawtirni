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


def seller_info(settings=None) -> dict:
    """Seller details for one shop: its saved settings, or the defaults from config."""
    s = settings or {}
    return {"name": s.get("seller_name") or config.SELLER_NAME,
            "tax_number": s.get("seller_tax_number") or config.SELLER_TAX_NUMBER,
            "activity_number": s.get("activity_number") or config.SELLER_ACTIVITY_NUMBER}


def build_lines(raw_lines, catalog, settings=None):
    """raw_lines: [{sku, qty, unit_price}] -> priced lines + flags for anything unusual.

    settings (optional, per shop): price_flag_enabled (bool), price_tolerance_pct (float, e.g. 5 = 5%).
    """
    settings = settings or {}
    flag_prices = settings.get("price_flag_enabled", True)
    tolerance = max(0.0, float(settings.get("price_tolerance_pct") or 0)) / 100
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
        if flag_prices and abs(price - p.price_jod) > max(0.001, p.price_jod * tolerance):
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


def validate(inv: dict, settings=None) -> list[str]:
    """Rules checked before an invoice can be sent for approval / submission."""
    errs = []
    seller = inv.get("seller") or seller_info(settings)
    if not seller.get("tax_number"):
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


def to_ubl_xml(inv: dict, seller=None) -> str:
    seller = seller or inv.get("seller") or seller_info()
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
    _el(_el(sup, "cac:PartyTaxScheme"), "cbc:CompanyID", seller["tax_number"])
    _el(_el(sup, "cac:PartyLegalEntity"), "cbc:RegistrationName", seller["name"])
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


STATUS_LABELS = {"submitted": ("مرفوعة على نظام الفوترة (محاكاة)", "ok"), "draft": ("مسودة · لم تُرفع", "warn"),
                 "approved": ("معتمدة · قيد الرفع", "info"), "cancelled": ("ملغاة", "muted"),
                 "rejected": ("مرفوضة", "bad")}

_INVOICE_CSS = """
.sheet{max-width:860px;margin:24px auto;background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
overflow:hidden;box-shadow:0 8px 30px rgba(29,53,87,.08)}
.head{display:flex;justify-content:space-between;align-items:center;gap:16px;padding:20px 24px;background:var(--brand);color:#fff}
.head .brandbar b{color:#fff}.head .logo path:first-child{fill:#fff}.head .logo rect:first-of-type{fill:#1d3557}
.head h1{margin:0;font-size:22px}.head .sub{opacity:.85;font-size:13px}
.meta{display:grid;grid-template-columns:1fr auto;gap:20px;padding:20px 24px}
.meta dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 14px;margin:0;font-size:14px}
.meta dt{color:var(--muted)}.meta dd{margin:0;font-weight:500}
.qr{border:2px solid var(--brand);border-radius:12px;padding:8px;text-align:center;background:#fff}
.qr img{display:block;width:150px;height:150px}.qr small{color:var(--muted);font-size:11px}
.qr.empty{width:170px;height:170px;display:flex;align-items:center;justify-content:center;color:var(--muted);
border-style:dashed;font-size:13px}
.items{padding:0 24px}
.sum{display:flex;justify-content:flex-start;padding:16px 24px}
.sum table{width:auto;min-width:280px}.sum td{border:none;padding:4px 10px}
.sum tr.grand td{font-size:18px;font-weight:700;color:var(--brand);border-top:2px solid var(--brand)}
.actions{display:flex;flex-wrap:wrap;gap:10px;padding:0 24px 20px}
.foot{padding:14px 24px;border-top:1px solid var(--line);font-size:12px;color:var(--muted)}
.uuid{direction:ltr;font-family:monospace;font-size:12px;word-break:break-all}
@media (max-width:640px){.sheet{margin:0;border-radius:0}.meta{grid-template-columns:1fr}.qr{justify-self:center}
.items{padding:0 8px;overflow-x:auto}th,td{padding:6px;font-size:12px}.head{flex-direction:column;align-items:flex-start}}
@media print{.sheet{box-shadow:none;border:none;margin:0}.head{-webkit-print-color-adjust:exact;print-color-adjust:exact}
th{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
"""


def render_html(inv: dict, seller=None, base_url: str = "", url: str = "") -> str:
    """Printable Arabic invoice page with the QR returned by the invoicing system.

    seller: snapshot saved on the invoice at submission, else the shop's current details.
    base_url: where /static lives (absolute for files sent outside the site, e.g. Telegram).
    url: the public link of this page, used by the WhatsApp share button.
    """
    from urllib.parse import quote

    from . import brand
    e = html.escape
    seller = inv.get("seller") or seller or seller_info()
    is_cn = inv.get("kind") == "credit_note"
    title = "إشعار دائن" if is_cn else "فاتورة ضريبية"
    number = f"FWT-{inv['id']:06d}"
    rows = "".join(
        f"<tr><td>{i}</td><td>{e(l['name'])}<div class='muted' style='font-size:12px'>{e(l['color'])} · {e(str(l['size']))}"
        f"</div></td><td class='num'>{l['qty']:g}</td><td class='num'>{l['unit_price']:.3f}</td>"
        f"<td class='num'>{l['net']:.3f}</td><td class='num'>{l['tax']:.3f}</td><td class='num'><b>{l['total']:.3f}</b></td></tr>"
        for i, l in enumerate(inv["lines"], 1))
    t = inv["totals"]
    if inv.get("qr"):
        qr = (f'<div class="qr"><img alt="QR" src="data:image/png;base64,{qr_png_b64(inv["qr"])}">'
              f'<small>رمز التحقق من نظام الفوترة</small></div>')
    else:
        qr = '<div class="qr empty">الرمز يظهر بعد الرفع</div>'
    label, tone = STATUS_LABELS.get(inv["status"], (inv["status"], "muted"))
    buyer = e(inv.get("customer_name") or "زبون نقدي")
    tin = f"<dt>الرقم الضريبي للمشتري</dt><dd>{e(inv['buyer_tax_number'])}</dd>" if inv.get("buyer_tax_number") else ""
    ref = f"<dt>مرجع الفاتورة الأصلية</dt><dd>FWT-{inv['ref_invoice_id']:06d}</dd>" if inv.get("ref_invoice_id") else ""
    uuid_row = f"<dt>الرقم الموحد</dt><dd class='uuid'>{e(inv['uuid'])}</dd>" if inv.get("uuid") else ""
    share_text = f"{title} {number} من {seller['name']}\nالمجموع: {t['total']:.3f} د.أ"
    if url:
        share_text += f"\n{url}"
    wa = f"https://wa.me/?text={quote(share_text)}"
    body = f"""
<div class="sheet">
  <div class="head">
    <div class="brandbar">{brand.LOGO_SVG}<div><h1>{e(seller['name'])}</h1>
      <div class="sub">الرقم الضريبي {e(seller['tax_number'])} · رقم النشاط {e(seller.get('activity_number') or '-')}</div></div></div>
    <div style="text-align:left"><div style="font-size:20px;font-weight:700">{title}</div>
      <div class="sub" style="direction:ltr">{number}</div></div>
  </div>
  <div class="meta">
    <dl>
      <dt>الحالة</dt><dd><span class="badge {tone}">{e(label)}</span></dd>
      <dt>التاريخ</dt><dd>{e((inv.get('created_at') or '')[:10])}</dd>
      <dt>المشتري</dt><dd>{buyer}</dd>{tin}
      <dt>طريقة الدفع</dt><dd>{'نقدي (يشمل البطاقة وكليك)' if inv.get('payment') == 'cash' else 'آجل (ذمم)'}</dd>
      {ref}{uuid_row}
    </dl>
    {qr}
  </div>
  <div class="items"><table>
    <tr><th>#</th><th>الصنف</th><th>الكمية</th><th>سعر الوحدة (شامل)</th><th>قبل الضريبة</th><th>الضريبة</th><th>المجموع</th></tr>
    {rows}
  </table></div>
  <div class="sum"><table>
    <tr><td>المجموع قبل الضريبة</td><td class="num">{t['net']:.3f} د.أ</td></tr>
    <tr><td>ضريبة المبيعات</td><td class="num">{t['tax']:.3f} د.أ</td></tr>
    <tr class="grand"><td>{'قيمة الإشعار' if is_cn else 'المجموع الكلي'}</td><td class="num">{t['total']:.3f} د.أ</td></tr>
  </table></div>
  <div class="actions no-print">
    <button class="btn primary" onclick="window.print()">🖨️ طباعة / حفظ PDF</button>
    <a class="btn green" href="{e(wa)}" target="_blank" rel="noopener">💬 إرسال للزبون على واتساب</a>
    <a class="btn" href="{base_url}/">↩︎ رجوع لفوترني</a>
  </div>
  <div class="foot">نموذج أولي لمسابقة RoboCraft 2.0.0 · بيانات مصطنعة · الرفع على نسخة محاكاة لنظام الفوترة الوطني.
  رابط واتساب للمشاركة فقط، ما بيبعت إشي تلقائيًا.</div>
</div>"""
    return brand.page(f"{title} {number}", body, base_url, _INVOICE_CSS)
