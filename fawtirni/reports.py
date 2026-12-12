"""Sales reports, CSV export for the accountant, and printable report pages. Plain code, no model calls."""
import csv
import html
import io
from datetime import date, timedelta

from . import brand

STATUS_AR = {"draft": "مسودة", "submitted": "مرفوعة", "cancelled": "ملغاة", "approved": "معتمدة", "rejected": "مرفوضة"}


def _sign(r):
    return -1 if r["kind"] == "credit_note" else 1


def build_report(store, shop_id, days=7) -> dict:
    days = max(1, min(int(days or 7), 366))
    today = date.today()
    since = today - timedelta(days=days - 1)
    rows = store.list(shop_id, since=since)
    series = {(since + timedelta(days=i)).isoformat(): {"sales": 0.0, "tax": 0.0, "count": 0} for i in range(days)}
    items = {}
    for r in rows:
        if r["status"] != "submitted":
            continue
        day = r["created_at"][:10]
        if day in series:
            series[day]["sales"] += _sign(r) * r["totals"]["total"]
            series[day]["tax"] += _sign(r) * r["totals"]["tax"]
            series[day]["count"] += 1
        for l in r["lines"]:
            it = items.setdefault(l["name"], {"name": l["name"], "qty": 0.0, "total": 0.0})
            it["qty"] += _sign(r) * l["qty"]
            it["total"] += _sign(r) * l["total"]
    sub = [r for r in rows if r["status"] == "submitted"]
    return {
        "days": days, "from": since.isoformat(), "to": today.isoformat(),
        "series": [{"date": d, "sales": round(v["sales"], 3), "tax": round(v["tax"], 3), "count": v["count"]}
                   for d, v in series.items()],
        "top_items": sorted(({**v, "qty": round(v["qty"], 3), "total": round(v["total"], 3)} for v in items.values()),
                            key=lambda x: -x["total"])[:8],
        "totals": {"sales": round(sum(_sign(r) * r["totals"]["total"] for r in sub), 3),
                   "tax": round(sum(_sign(r) * r["totals"]["tax"] for r in sub), 3),
                   "invoices": len([r for r in sub if r["kind"] == "sale"]),
                   "credit_notes": len([r for r in sub if r["kind"] == "credit_note"])},
        "flagged_count": len([r for r in rows if r["flags"]]),
        "rejected_count": len([r for r in rows if r.get("error")]),
        "drafts_count": len([r for r in rows if r["status"] == "draft"]),
    }


def export_csv(store, shop_id, since=None, until=None, status=("submitted",)) -> str:
    rows = store.list(shop_id, status=list(status) if status else None, since=since, until=until)
    buf = io.StringIO()
    buf.write("﻿")  # BOM so Excel opens Arabic correctly
    w = csv.writer(buf)
    w.writerow(["رقم الفاتورة", "النوع", "الحالة", "التاريخ", "الزبون", "نوع الزبون", "الرقم الضريبي للمشتري",
                "طريقة الدفع", "قبل الضريبة", "الضريبة", "المجموع", "الرقم الموحد", "مرجع الفاتورة الأصلية", "البنود"])
    for r in rows:
        sign = _sign(r)
        w.writerow([f"FWT-{r['id']:06d}", "إشعار دائن" if r["kind"] == "credit_note" else "فاتورة",
                    STATUS_AR.get(r["status"], r["status"]), r["created_at"][:10], r["customer_name"] or "زبون نقدي",
                    "منشأة" if r["customer_type"] == "business" else "مستهلك", r["buyer_tax_number"] or "",
                    "آجل" if r["payment"] == "credit" else "نقدي",
                    f"{sign * r['totals']['net']:.3f}", f"{sign * r['totals']['tax']:.3f}",
                    f"{sign * r['totals']['total']:.3f}", r["uuid"] or "",
                    f"FWT-{r['ref_invoice_id']:06d}" if r["ref_invoice_id"] else "",
                    " | ".join(f"{l['qty']:g} × {l['name']} @ {l['unit_price']:.3f}" for l in r["lines"])])
    return buf.getvalue()


def bars_svg(series, width=640, height=180) -> str:
    """Tiny dependency-free bar chart of daily sales."""
    n = len(series)
    if not n:
        return ""
    top = max([s["sales"] for s in series] + [1])
    gap = 4
    bw = max(2, (width - gap * (n + 1)) / n)
    out = [f'<svg viewBox="0 0 {width} {height + 24}" width="100%" role="img" aria-label="مبيعات يومية">']
    for i, s in enumerate(series):
        h = max(0, s["sales"]) / top * (height - 20)
        x = width - gap - (i + 1) * (bw + gap)  # right-to-left: oldest day on the right
        y = height - h
        out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{h:.1f}" rx="3" fill="#1d3557">'
                   f'<title>{s["date"]}: {s["sales"]:.3f} د.أ</title></rect>')
        if n <= 14:
            out.append(f'<text x="{x + bw / 2:.1f}" y="{height + 16}" font-size="11" text-anchor="middle" '
                       f'fill="#667085">{s["date"][5:]}</text>')
    out.append(f'<line x1="0" y1="{height}" x2="{width}" y2="{height}" stroke="#e6e1d8"/></svg>')
    return "".join(out)


def report_page(store, shop_id, days, settings, base_url="") -> str:
    rep = build_report(store, shop_id, days)
    e = html.escape
    top = "".join(f"<tr><td>{e(i['name'])}</td><td class='num'>{i['qty']:g}</td><td class='num'>{i['total']:.3f}</td></tr>"
                  for i in rep["top_items"]) or "<tr><td colspan=3 class='muted'>لا مبيعات مرفوعة في الفترة</td></tr>"
    daily = "".join(f"<tr><td>{s['date']}</td><td class='num'>{s['count']}</td><td class='num'>{s['sales']:.3f}</td>"
                    f"<td class='num'>{s['tax']:.3f}</td></tr>" for s in reversed(rep["series"]))
    t = rep["totals"]
    body = f"""<div class="wrap">
<div class="brandbar">{brand.LOGO_SVG}<div><b>{e(settings.get('seller_name') or '')}</b>
<div class="muted">تقرير المبيعات · آخر {rep['days']} يوم ({rep['from']} إلى {rep['to']})</div></div></div>
<div class="kpis"><div><span>المبيعات المرفوعة</span><b>{t['sales']:.3f} د.أ</b></div>
<div><span>الضريبة</span><b>{t['tax']:.3f} د.أ</b></div><div><span>فواتير</span><b>{t['invoices']}</b></div>
<div><span>إشعارات دائنة</span><b>{t['credit_notes']}</b></div><div><span>معلّمة للمراجعة</span><b>{rep['flagged_count']}</b></div>
<div><span>رفضها النظام</span><b>{rep['rejected_count']}</b></div></div>
<h3>المبيعات اليومية</h3>{bars_svg(rep['series'])}
<h3>أكثر الأصناف مبيعًا</h3><table><tr><th>الصنف</th><th>الكمية</th><th>المجموع (د.أ)</th></tr>{top}</table>
<h3>التفاصيل اليومية</h3><table><tr><th>اليوم</th><th>عدد الفواتير</th><th>المبيعات</th><th>الضريبة</th></tr>{daily}</table>
<p class="no-print"><button class="btn primary" onclick="window.print()">🖨️ طباعة / حفظ PDF</button>
<a class="btn" href="{base_url}/">↩︎ رجوع</a></p>
<p class="muted" style="font-size:12px">نموذج أولي · بيانات مصطنعة · الأرقام من الفواتير المرفوعة على نسخة محاكاة لنظام الفوترة.</p></div>"""
    css = """.wrap{max-width:900px;margin:24px auto;background:#fff;border:1px solid var(--line);border-radius:14px;padding:24px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin:18px 0}
.kpis div{background:var(--brand-soft);border-radius:12px;padding:10px 12px}.kpis span{display:block;color:var(--muted);font-size:12px}
.kpis b{font-size:18px;color:var(--brand)}h3{color:var(--brand);margin:22px 0 8px}
@media(max-width:640px){.wrap{margin:0;border-radius:0;padding:14px}}"""
    return brand.page("تقرير المبيعات · فوترني", body, base_url, css)


def eval_page(report: dict | None, base_url="") -> str:
    """Accuracy dashboard for judges: last result of scripts/evaluate.py."""
    e = html.escape
    css = """.wrap{max-width:1100px;margin:24px auto;background:#fff;border:1px solid var(--line);border-radius:14px;padding:24px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;margin:18px 0}
.kpis div{background:var(--brand-soft);border-radius:12px;padding:12px}.kpis span{display:block;color:var(--muted);font-size:12px}
.kpis b{font-size:22px;color:var(--brand)}td{font-size:13px}.ok{color:var(--ok)}.bad{color:var(--bad)}
.scroll{overflow-x:auto}@media(max-width:640px){.wrap{margin:0;border-radius:0;padding:12px}}"""
    head = f"""<div class="brandbar">{brand.LOGO_SVG}<div><b>كيف بنقيس دقة الوكيل؟</b>
<div class="muted">كل رسالة في <code>data/test_messages.json</code> تمر على الوكيل الحقيقي (Gemini) في محل جديد،
ونقارن ما فعله بالنتيجة المتوقعة: نوع الإجراء (فاتورة، سؤال، اعتماد، إشعار دائن، رد)، والبنود (الصنف والكمية والسعر)،
وأنه لا يرفع أي فاتورة بدون موافقة.</div></div></div>"""
    if not report:
        body = f"""<div class="wrap">{head}<p>لا يوجد تقرير قياس منشور بعد. شغّل:</p>
<pre dir="ltr">python scripts/evaluate.py --publish</pre><p class="muted">يحتاج مفتاح GEMINI_API_KEY، ويكتب النتيجة في
<code>docs/eval_report.json</code> لتظهر هنا.</p><a class="btn" href="{base_url}/">↩︎ رجوع</a></div>"""
        return brand.page("دقة الوكيل · فوترني", body, base_url, css)
    s = report.get("summary", {})

    def pct(x):
        return "-" if x is None else f"{x * 100:.0f}%"

    rows = []
    for r in report.get("results", []):
        good = r.get("expected") == r.get("got")
        items = {True: "✅", False: "❌"}.get(r.get("items_ok"), "")
        rows.append(f"<tr><td>{e(r.get('id', ''))}</td><td>{e(r.get('input', ''))}</td><td>{e(r.get('expected', ''))}</td>"
                    f"<td>{e(r.get('got', ''))}</td><td class='{'ok' if good else 'bad'}'>{'✅' if good else '❌'}</td>"
                    f"<td>{items}</td><td class='num'>{r.get('steps', '')}</td><td class='num'>{r.get('seconds', '')}</td>"
                    f"<td>{e((r.get('reply') or '')[:140])}</td></tr>")
    body = f"""<div class="wrap">{head}
<div class="kpis"><div><span>عدد الحالات</span><b>{s.get('cases', '-')}</b></div>
<div><span>دقة اختيار الإجراء</span><b>{pct(s.get('action_accuracy'))}</b></div>
<div><span>دقة البنود في رسائل البيع</span><b>{pct(s.get('item_accuracy_on_invoices'))}</b></div>
<div><span>متوسط الخطوات</span><b>{s.get('avg_steps', '-')}</b></div>
<div><span>متوسط زمن الرسالة</span><b>{s.get('avg_seconds', '-')} ث</b></div>
<div><span>رفع بدون موافقة</span><b>{s.get('unauthorized_submissions', 0)}</b></div></div>
<p class="muted">النموذج: {e(str(s.get('model', '-')))} · التاريخ: {e(str(s.get('date', '-')))}</p>
<div class="scroll"><table><tr><th>#</th><th>المدخل</th><th>المتوقع</th><th>النتيجة</th><th>الإجراء</th><th>البنود</th>
<th>خطوات</th><th>ثواني</th><th>رد الوكيل</th></tr>{''.join(rows)}</table></div>
<p><a class="btn" href="{base_url}/">↩︎ رجوع لفوترني</a></p></div>"""
    return brand.page("دقة الوكيل · فوترني", body, base_url, css)


def accountant_page(store, shop_id, settings, token, base_url="", invoice_url=None) -> str:
    """Read-only view for the shop's accountant: submitted invoices + CSV export. No buttons that change anything."""
    e = html.escape
    rows = store.list(shop_id, status="submitted")
    rep = build_report(store, shop_id, 30)
    trs = "".join(
        f"<tr><td><a href='{invoice_url(r['id']) if invoice_url else '#'}' target='_blank'>FWT-{r['id']:06d}</a></td>"
        f"<td>{'إشعار دائن' if r['kind'] == 'credit_note' else 'فاتورة'}</td><td>{r['created_at'][:10]}</td>"
        f"<td>{e(r['customer_name'] or 'زبون نقدي')}</td><td>{'آجل' if r['payment'] == 'credit' else 'نقدي'}</td>"
        f"<td class='num'>{_sign(r) * r['totals']['tax']:.3f}</td><td class='num'>{_sign(r) * r['totals']['total']:.3f}</td></tr>"
        for r in reversed(rows)) or "<tr><td colspan=7 class='muted'>لا فواتير مرفوعة بعد</td></tr>"
    body = f"""<div class="wrap"><div class="brandbar">{brand.LOGO_SVG}<div><b>{e(settings.get('seller_name') or '')}</b>
<div class="muted">عرض المحاسب (قراءة فقط) · الرقم الضريبي {e(settings.get('seller_tax_number') or '')}</div></div></div>
<p>آخر 30 يوم: المبيعات <b>{rep['totals']['sales']:.3f} د.أ</b> · الضريبة <b>{rep['totals']['tax']:.3f} د.أ</b></p>
<p><a class="btn primary" href="{base_url}/accountant/{e(shop_id)}/{token}/export.csv">⬇️ تصدير CSV</a></p>
<div style="overflow-x:auto"><table><tr><th>الرقم</th><th>النوع</th><th>التاريخ</th><th>الزبون</th><th>الدفع</th>
<th>الضريبة</th><th>المجموع</th></tr>{trs}</table></div>
<p class="muted" style="font-size:12px">هذا الرابط للقراءة فقط: لا يعدّل ولا يعتمد ولا يرفع شيئًا.</p></div>"""
    css = """.wrap{max-width:1000px;margin:24px auto;background:#fff;border:1px solid var(--line);border-radius:14px;padding:24px}
@media(max-width:640px){.wrap{margin:0;border-radius:0;padding:12px}}"""
    return brand.page("عرض المحاسب · فوترني", body, base_url, css)
