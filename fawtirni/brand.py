"""Shared visual identity for server-rendered pages (invoice, reports, eval, accountant view).

Same font (IBM Plex Sans Arabic, self-hosted under /static/fonts) and colours as the chat UI.
"""

LOGO_SVG = """<svg class="logo" viewBox="0 0 48 48" width="40" height="40" aria-hidden="true">
<path d="M10 4h28a2 2 0 0 1 2 2v38l-5-3-5 3-5-3-5 3-5-3-5 3V6a2 2 0 0 1 2-2z" fill="#1d3557"/>
<rect x="15" y="12" width="18" height="3" rx="1.5" fill="#f1faee"/>
<rect x="15" y="19" width="12" height="3" rx="1.5" fill="#a8dadc"/>
<circle cx="31" cy="31" r="8" fill="#1a7f37"/>
<path d="M27.5 31.2l2.4 2.4 4.6-4.8" stroke="#fff" stroke-width="2.4" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
</svg>"""


def font_face(base_url: str = "") -> str:
    out = []
    for weight, name in ((400, "Regular"), (500, "Medium"), (600, "SemiBold"), (700, "Bold")):
        out.append(f"@font-face{{font-family:'Plex Arabic';font-weight:{weight};font-display:swap;"
                   f"src:url('{base_url}/static/fonts/IBMPlexSansArabic-{name}.woff2') format('woff2')}}")
    return "\n".join(out)


BASE_CSS = """
:root{--brand:#1d3557;--brand-2:#457b9d;--brand-soft:#e8eef5;--ok:#1a7f37;--ok-soft:#e6f4ea;--warn:#b45309;
--warn-soft:#fff4e0;--bad:#c62828;--bad-soft:#fdecea;--bg:#f7f4ef;--card:#fff;--ink:#1b2430;--muted:#667085;
--line:#e6e1d8;--radius:14px}
*{box-sizing:border-box}
body{margin:0;font-family:'Plex Arabic',Tahoma,Arial,sans-serif;background:var(--bg);color:var(--ink);line-height:1.6}
a{color:var(--brand-2)}
.brandbar{display:flex;align-items:center;gap:10px}
.brandbar b{font-size:20px;color:var(--brand)}
.badge{display:inline-flex;align-items:center;gap:4px;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:600}
.badge.ok{background:var(--ok-soft);color:var(--ok)}.badge.warn{background:var(--warn-soft);color:var(--warn)}
.badge.bad{background:var(--bad-soft);color:var(--bad)}.badge.muted{background:#eef0f2;color:var(--muted)}
.badge.info{background:var(--brand-soft);color:var(--brand)}
.btn{display:inline-flex;align-items:center;gap:6px;min-height:44px;padding:8px 16px;border-radius:10px;border:1px solid var(--line);
background:#fff;color:var(--ink);font:inherit;font-weight:600;cursor:pointer;text-decoration:none}
.btn.primary{background:var(--brand);border-color:var(--brand);color:#fff}
.btn.green{background:var(--ok);border-color:var(--ok);color:#fff}
.muted{color:var(--muted)}
table{width:100%;border-collapse:collapse}
th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:right;vertical-align:top}
th{background:var(--brand-soft);color:var(--brand);font-weight:600;font-size:13px}
.num{text-align:left;direction:ltr;font-variant-numeric:tabular-nums}
@media print{.no-print{display:none!important}body{background:#fff}}
"""


def page(title: str, body: str, base_url: str = "", extra_css: str = "") -> str:
    """A full RTL page with the shared font, colours and favicon."""
    import html
    return f"""<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<link rel="icon" href="{base_url}/static/logo.svg" type="image/svg+xml">
<style>{font_face(base_url)}{BASE_CSS}{extra_css}</style></head><body>{body}</body></html>"""
