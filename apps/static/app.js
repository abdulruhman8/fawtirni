/* Fawtirni web client. Plain JS, no build step. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const money = x => (Number(x) || 0).toFixed(3);
const fmtTime = d => (d instanceof Date ? d : new Date(d)).toLocaleTimeString("ar-JO", {hour: "2-digit", minute: "2-digit"});

let shop = localStorage.getItem("fwt_shop");
if (!shop) { shop = newShopId(); localStorage.setItem("fwt_shop", shop); }
function newShopId() { return "web-" + Math.random().toString(36).slice(2, 10); }

const chat = $("#chat");
const ui = {busy: false, filter: "all", invoices: [], summary: null, demo: null, llmReady: true};
const STATUS = {
  draft: ["مسودة", "warn"], submitted: ["مرفوعة", "ok"], cancelled: ["ملغاة", "muted"],
  approved: ["قيد الرفع", "info"], rejected: ["مرفوضة", "bad"],
};

/* ------------------------------------------------------------------ rich text */
function richText(text) {
  const lines = String(text || "").split("\n");
  let html = "", inList = false;
  const inline = s => esc(s).replace(/\*([^*\n]+)\*/g, "<b>$1</b>");
  for (const raw of lines) {
    const line = raw.replace(/\s+$/, "");
    const bullet = line.match(/^\s*[•\-]\s+(.*)$/);
    const sub = line.match(/^\s*↳\s*(.*)$/);
    if (bullet || sub) {
      if (!inList) { html += "<ul>"; inList = true; }
      html += sub ? `<li class="sub-li">${inline(sub[1])}</li>` : `<li>${inline(bullet[1])}</li>`;
      continue;
    }
    if (inList) { html += "</ul>"; inList = false; }
    html += line.trim() ? `<p>${inline(line)}</p>` : `<p style="height:6px"></p>`;
  }
  if (inList) html += "</ul>";
  return html;
}

/* ------------------------------------------------------------------ chat history (kept in this browser) */
const HIST_KEY = () => "fwt_chat_" + shop;
function saveHist(entry) {
  try {
    const h = JSON.parse(localStorage.getItem(HIST_KEY()) || "[]");
    h.push(entry);
    localStorage.setItem(HIST_KEY(), JSON.stringify(h.slice(-60)));
  } catch (e) { /* storage full or disabled: history is optional */ }
}
function restoreHist() {
  let h = [];
  try { h = JSON.parse(localStorage.getItem(HIST_KEY()) || "[]"); } catch (e) {}
  h.forEach(m => m.cls === "owner" ? ownerBubble(m.text, {save: false, ts: m.ts})
                                   : agentReply({text: m.text, links: m.links || [], kind: "text"}, {save: false, ts: m.ts}));
  return h.length;
}

/* ------------------------------------------------------------------ bubbles */
function addRow(cls, inner, {ts, extraClass = "", meta = ""} = {}) {
  const row = document.createElement("div");
  row.className = `row ${cls} ${extraClass}`;
  row.innerHTML = `<div class="bubble">${inner}</div><div class="meta-line"><span>${fmtTime(ts || new Date())}</span>${meta}</div>`;
  chat.appendChild(row);
  scrollChat();
  return row;
}
function scrollChat() { requestAnimationFrame(() => { chat.scrollTop = chat.scrollHeight; }); }

function ownerBubble(text, {save = true, ts, queued = false} = {}) {
  const canSave = text && !text.startsWith("🎤") && !text.startsWith("📷") && !/^[✅🗑⏸✏️✔️✖️]/u.test(text);
  const row = addRow("owner", richText(text), {ts, extraClass: queued ? "queued" : "",
    meta: canSave ? `<button class="save-qr" title="احفظ كرسالة جاهزة">⭐ احفظها</button>` : ""});
  const b = $(".save-qr", row);
  if (b) b.onclick = () => saveAsQuickReply(text, b);
  if (save) saveHist({cls: "owner", text, ts: Date.now()});
  return row;
}

function agentReply(r, {save = true, ts} = {}) {
  if (r.kind === "approval" && r.data) return renderApproval(r);
  let inner = richText(r.text);
  if (r.links && r.links.length) {
    inner += `<div class="inv-links">${r.links.map(([l, u]) =>
      `<a href="${esc(u)}" target="_blank" rel="noopener">🧾 فاتورة ${esc(l)} مع QR</a>`).join("")}</div>`;
  }
  const speak = "speechSynthesis" in window ? `<button class="say" title="اسمع الرد">🔊</button>` : "";
  const row = addRow("agent", inner, {ts, meta: speak});
  if (r.kind === "error" || r.kind === "rate_limited") $(".bubble", row).classList.add("error");
  if (r.buttons && r.buttons.length) {
    const box = document.createElement("div"); box.className = "btns";
    r.buttons.flat().forEach(btn => {
      const x = document.createElement("button");
      x.className = "btn small" + (btn.action.startsWith("approve") || btn.action.startsWith("price:") ? " green" : "");
      x.textContent = btn.label;
      x.onclick = () => { $$("button", box).forEach(y => y.disabled = true); act(btn.action, btn.label); };
      box.appendChild(x);
    });
    $(".bubble", row).appendChild(box);
  }
  const say = $(".say", row);
  if (say) say.onclick = () => speak(r.text);
  if (save) saveHist({cls: "agent", text: r.text, links: r.links || [], ts: Date.now()});
  return row;
}

function friendlyError(e) {
  if (e instanceof TypeError) return "ما قدرت أوصل للخادم. يمكن النت ضعيف أو الخادم عم يصحى، جرّب كمان شوي.";
  return "صار خطأ: " + (e.message || e);
}

function errorBubble(msg, retry) {
  const row = addRow("agent", `<p>😕 ${esc(msg)}</p><div class="btns"><button class="btn small primary retry">↻ أعد المحاولة</button></div>`);
  $(".bubble", row).classList.add("error");
  $(".retry", row).onclick = e => { e.target.disabled = true; row.remove(); retry(); };
}

function speak(text) {
  try {
    speechSynthesis.cancel();
    const clean = String(text).replace(/[*•↳]/g, " ").replace(/\p{Extended_Pictographic}/gu, " ");
    const u = new SpeechSynthesisUtterance(clean);
    const voices = speechSynthesis.getVoices();
    u.voice = voices.find(v => v.lang === "ar-JO") || voices.find(v => v.lang.startsWith("ar")) || null;
    u.lang = (u.voice && u.voice.lang) || "ar-JO";
    u.rate = 1;
    speechSynthesis.speak(u);
  } catch (e) { toast("المتصفح ما بيدعم القراءة الصوتية"); }
}

/* ------------------------------------------------------------------ typing indicator with live steps */
function startTyping() {
  const row = addRow("agent", `<div class="dots" aria-label="فوترني بيكتب"><i></i><i></i><i></i></div>
    <div class="live-step">فوترني بيكتب…</div><ul class="live-steps"></ul><div class="slow" hidden>النموذج المجاني بطيء شوي، لحظة…</div>`,
    {extraClass: "typing"});
  const t0 = Date.now();
  const slowTimer = setTimeout(() => { $(".slow", row).hidden = false; scrollChat(); }, 20000);
  const tick = setInterval(() => {
    const s = Math.round((Date.now() - t0) / 1000);
    $(".meta-line span", row).textContent = `${s} ث`;
  }, 1000);
  let lastDecision = null;
  return {
    step(ev) {
      const live = $(".live-step", row);
      if (ev.type === "thinking") { live.textContent = ev.label; }
      else if (ev.type === "decision") { live.textContent = ev.label + "…"; lastDecision = ev.label; addLiveTrace(ev.trace); }
      else if (ev.type === "result") {
        const li = document.createElement("li");
        li.textContent = (lastDecision || ev.tool) + (ev.label ? ` ← ${ev.label}` : "");
        $(".live-steps", row).appendChild(li);
        addLiveTrace(ev.trace);
      }
      scrollChat();
    },
    stop() { clearTimeout(slowTimer); clearInterval(tick); row.remove(); },
  };
}

/* ------------------------------------------------------------------ sending */
function setBusy(b) {
  ui.busy = b;
  $("#sendBtn").disabled = b;
  $$(".chip").forEach(c => c.disabled = b);
  $("#mic").disabled = b && !(rec && rec.state === "recording");
  $("#img").disabled = b;
  $("#kPending").disabled = b;
}

async function postStream(fd, onStep) {
  const r = await fetch("/api/message/stream", {method: "POST", body: fd});
  if (!r.ok || !r.body) { const e = new Error("stream unavailable"); e.fallback = true; throw e; }
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let buf = "", final = null;
  for (;;) {
    const {value, done} = await reader.read();
    if (done) break;
    buf += dec.decode(value, {stream: true});
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, i); buf = buf.slice(i + 2);
      let ev = "message", data = "";
      block.split("\n").forEach(l => {
        if (l.startsWith("event:")) ev = l.slice(6).trim();
        else if (l.startsWith("data:")) data += l.slice(5).trim();
      });
      if (!data) continue;
      const payload = JSON.parse(data);
      if (ev === "step") onStep(payload);
      else if (ev === "final") final = payload;
    }
  }
  if (!final) throw new Error("انقطع الاتصال قبل ما يوصل الرد");
  return final;
}

async function send(text, file, {silent = false, transcript = ""} = {}) {
  text = (text || "").trim();
  if ((!text && !file) || ui.busy) return null;
  if (!navigator.onLine && !file) { queueOffline(text); return null; }
  if (file && file.size > 8 * 1024 * 1024) { agentReply({text: "📎 الملف كبير (8MB حد أقصى). جرّب صورة أصغر أو تسجيل أقصر.", kind: "error"}); return null; }
  if (!silent) ownerBubble(text || (file.type.startsWith("audio") ? "🎤 رسالة صوتية" : "📷 صورة ورقة مبيعات"));
  const fd = new FormData();
  fd.append("shop_id", shop); fd.append("text", text);
  if (file) fd.append("file", file, file.name || "upload");
  if (transcript) fd.append("transcript", transcript);
  setBusy(true);
  clearTrace();
  const typing = startTyping();
  let res = null;
  try {
    try {
      res = await postStream(fd, ev => typing.step(ev));
    } catch (e) {
      if (!e.fallback) throw e;
      const r = await fetch("/api/message", {method: "POST", body: fd});   // fallback without streaming
      if (!r.ok) throw new Error("الخادم رجّع خطأ " + r.status);
      res = await r.json();
    }
    typing.stop();
    show(res);
  } catch (e) {
    typing.stop();
    const offline = !navigator.onLine;
    errorBubble(offline ? "انقطع النت. لما يرجع اضغط أعد المحاولة." : friendlyError(e), () => send(text, file, {silent: true}));
  } finally {
    setBusy(false);
  }
  return res;
}

async function act(action, label) {
  if (ui.busy) return null;
  ownerBubble(label);
  setBusy(true);
  const typing = startTyping();
  let res = null;
  try {
    const r = await fetch("/api/action", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({shop_id: shop, action})});
    if (!r.ok) throw new Error("الخادم رجّع خطأ " + r.status);
    res = await r.json();
    typing.stop();
    show(res);
  } catch (e) {
    typing.stop();
    errorBubble(friendlyError(e), () => act(action, label));
  } finally { setBusy(false); }
  return res;
}

function show(res) {
  (res.replies || []).forEach(r => agentReply(r));
  if (res.trace && res.trace.length) renderTrace(res.trace);
  refresh();
}

/* ------------------------------------------------------------------ approval card (interactive) */
const approvals = [];   // live approval cards on screen

function renderApproval(r) {
  const ap = {cards: {}, row: null};
  [...r.data.ready, ...r.data.review].forEach(c => { ap.cards[c.id] = c; });
  const row = addRow("agent", "", {extraClass: "approval"});
  ap.row = row;
  approvals.push(ap);
  drawApproval(ap);
  saveHist({cls: "agent", text: r.text, ts: Date.now()});
  return row;
}

function drawApproval(ap) {
  const cards = Object.values(ap.cards);
  const open = cards.filter(c => c.status === "draft");
  const ready = open.filter(c => c.ready);
  const total = ready.reduce((a, c) => a + c.totals.total, 0), tax = ready.reduce((a, c) => a + c.totals.tax, 0);
  const b = $(".bubble", ap.row);
  b.innerHTML = `
    <div class="ap-head"><h3>📋 ملخص للاعتماد</h3>
      <span class="ap-sum">✅ ${ready.length} جاهزة · ${money(total)} د.أ · ضريبة ${money(tax)}</span></div>
    ${ready.length ? `<button class="btn green" data-all style="width:100%">✅ اعتمد كل الجاهزة (${ready.length})</button>` : ""}
    ${cards.map(dcardHTML).join("")}
    <p class="muted" style="font-size:12.5px;margin:10px 0 0">ما برفع إشي على نظام الفوترة قبل موافقتك. الفاتورة بعد الرفع ما بتنعدل.</p>
    ${open.length ? `<div class="btns"><button class="btn small" data-decline>⏸ مش هلق</button></div>` : ""}`;
  const all = $("[data-all]", b);
  if (all) all.onclick = async () => { all.disabled = true; await act("approve_ready", `✅ اعتمد الجاهزة (${ready.length})`); await syncApprovals(); };
  const dec = $("[data-decline]", b);
  if (dec) dec.onclick = () => { dec.disabled = true; act("decline", "⏸ مش هلق"); };
  $$(".dcard", b).forEach(el => wireCard(ap, el));
}

function dcardHTML(c) {
  const cls = c.status !== "draft" ? "done" : c.errors.length ? "blocked" : c.ready ? "ready" : "review";
  const badge = c.status === "submitted" ? `<span class="badge ok">✅ انرفعت</span>`
    : c.status === "cancelled" ? `<span class="badge muted">🗑 انلغت</span>`
    : c.errors.length ? `<span class="badge bad">⛔ فيها نقص</span>`
    : c.ready ? `<span class="badge ok">جاهزة</span>` : `<span class="badge warn">⚠️ بدها مراجعتك</span>`;
  const kind = c.kind === "credit_note" ? `<span class="badge cn">↩️ إشعار دائن${c.ref_invoice_id ? " لـ #" + c.ref_invoice_id : ""}</span>` : "";
  const pay = `<span class="badge info">${c.payment === "credit" ? "آجل" : "نقدي"}</span>`;
  const open = c.status === "draft";
  return `<div class="dcard ${cls}" data-id="${c.id}">
    <div class="dhead"><span class="who">#${c.id} · ${esc(c.customer || "زبون نقدي")}</span><span>${kind} ${pay} ${badge}</span></div>
    ${c.customer_type === "business" ? `<div class="muted" style="font-size:12.5px">منشأة · الرقم الضريبي: ${esc(c.tax_number || "—")}</div>` : ""}
    <ul class="lines">${c.lines.map(l => `<li><span>${l.qty} × ${esc(l.name)} <small class="muted">${esc(l.color)} ${esc(l.size)}</small></span>
      <span class="num">${money(l.unit_price)}</span></li>`).join("")}</ul>
    <div class="total"><span>المجموع</span><span class="num">${money(c.totals.total)} د.أ</span></div>
    ${c.flags.map(f => `<div class="note warn">⚠️ ${esc(f)}</div>`).join("")}
    ${c.errors.map(f => `<div class="note bad">⛔ ${esc(f)}</div>`).join("")}
    ${open ? `<div class="dbtns">
      ${c.errors.length ? "" : `<button class="btn small green" data-a="approve">✅ اعتمد</button>`}
      ${c.kind === "sale" ? `<button class="btn small" data-a="edit">✏️ عدّل</button>` : ""}
      <button class="btn small danger" data-a="cancel">🗑 ألغِ</button></div>` : ""}
    <div class="slot"></div></div>`;
}

function wireCard(ap, el) {
  const id = Number(el.dataset.id), c = ap.cards[id];
  const btn = a => $(`[data-a="${a}"]`, el);
  if (btn("approve")) btn("approve").onclick = async () => {
    $$("button", el).forEach(x => x.disabled = true);
    await act(`approve:${id}`, `✅ اعتمد #${id}`); await syncApprovals();
  };
  if (btn("cancel")) btn("cancel").onclick = async () => {
    $$("button", el).forEach(x => x.disabled = true);
    await act(`cancel:${id}`, `🗑 إلغاء #${id}`); await syncApprovals();
  };
  if (btn("edit")) btn("edit").onclick = () => {
    const slot = $(".slot", el);
    if (slot.innerHTML) { slot.innerHTML = ""; return; }
    slot.innerHTML = `<form class="edit-form">
      <div class="grid2">
        <label>اسم الزبون<input name="customer_name" value="${esc(c.customer || "")}" placeholder="زبون نقدي"></label>
        <label>نوع الزبون<select name="customer_type"><option value="consumer">مستهلك</option><option value="business">منشأة</option></select></label>
        <label>الرقم الضريبي للمشتري<input name="buyer_tax_number" inputmode="numeric" value="${esc(c.tax_number || "")}" placeholder="للمنشآت فقط"></label>
        <label>طريقة الدفع<select name="payment"><option value="cash">نقدي (كاش/بطاقة/كليك)</option><option value="credit">آجل</option></select></label>
      </div>
      ${c.lines.map((l, i) => `<div class="eline" data-sku="${esc(l.sku)}">
        <span class="nm">${esc(l.name)} <small class="muted">${esc(l.color)} ${esc(l.size)}</small></span>
        <label>الكمية<input name="qty${i}" type="number" min="0" step="1" inputmode="decimal" value="${l.qty}"></label>
        <label>السعر<input name="price${i}" type="number" min="0" step="0.001" inputmode="decimal" value="${l.unit_price}"></label></div>`).join("")}
      <div class="muted" style="font-size:12px">كمية 0 بتشيل البند. التعديل ما بيرفع إشي: الفاتورة بترجع تستنى اعتمادك.</div>
      <div class="err"></div>
      <div class="dbtns"><button class="btn small primary" type="submit">💾 احفظ التعديل</button>
        <button class="btn small" type="button" data-x>إلغاء</button></div></form>`;
    const f = $("form", slot);
    f.customer_type.value = c.customer_type; f.payment.value = c.payment;
    $("[data-x]", f).onclick = () => { slot.innerHTML = ""; };
    f.onsubmit = async e => {
      e.preventDefault();
      const body = {shop_id: shop, customer_name: f.customer_name.value, customer_type: f.customer_type.value,
        buyer_tax_number: f.buyer_tax_number.value, payment: f.payment.value,
        lines: $$(".eline", f).map((ln, i) => ({sku: ln.dataset.sku, qty: f["qty" + i].value, unit_price: f["price" + i].value}))};
      $("button[type=submit]", f).disabled = true;
      try {
        const r = await fetch(`/api/drafts/${id}`, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || j.detail || "ما زبط التعديل");
        ap.cards[id] = j;
        drawApproval(ap);
        toast(j.ready ? "✅ انحفظ التعديل، وصارت جاهزة للاعتماد" : "انحفظ التعديل");
        refresh();
      } catch (err) {
        $(".err", f).textContent = err.message;
        $("button[type=submit]", f).disabled = false;
      }
    };
  };
}

async function syncApprovals() {
  await refresh();
  const byId = Object.fromEntries(ui.invoices.map(i => [i.invoice_id, i]));
  approvals.forEach(ap => {
    let changed = false;
    Object.values(ap.cards).forEach(c => {
      const now = byId[c.id];
      if (now && now.status !== c.status) { c.status = now.status; changed = true; }
    });
    if (changed) drawApproval(ap);
  });
}

/* ------------------------------------------------------------------ state: KPIs, invoices, log */
async function refresh() {
  let r;
  try { r = await (await fetch("/api/state?shop_id=" + encodeURIComponent(shop))).json(); } catch (e) { return; }
  ui.invoices = r.invoices; ui.summary = r.summary; ui.llmReady = r.llm_ready;
  renderKPIs(r.summary);
  renderInvoices();
  renderLog(r.events);
  closeReminder(r.summary);
  if (!r.llm_ready) banner("nokey", "bad", "⚠️ مفتاح Gemini مش مضبوط على الخادم، فالمحادثة مش شغالة. باقي الصفحات (الإعدادات، التقارير، الفواتير) شغالة.");
}

function renderKPIs(s) {
  if (!s) return;
  $("#kSales").textContent = money(s.sales_today);
  $("#kTax").textContent = money(s.tax_today);
  $("#kPendCount").textContent = s.pending_count;
  $("#kPendTotal").textContent = s.pending_count ? `مسودة · ${money(s.pending_total)} د.أ · اضغط للاعتماد` : "ما في مسودات";
  $("#kPending").classList.toggle("zero", !s.pending_count);
  const dc = $("#drawerCount");
  dc.hidden = !s.pending_count; dc.textContent = s.pending_count;
}

function renderInvoices() {
  const list = ui.invoices.filter(i => ui.filter === "all" || i.status === ui.filter);
  $$("#filters button").forEach(b => {
    const n = b.dataset.f === "all" ? ui.invoices.length : ui.invoices.filter(i => i.status === b.dataset.f).length;
    b.textContent = {all: "الكل", draft: "مسودات", submitted: "مرفوعة"}[b.dataset.f] + (n ? ` (${n})` : "");
  });
  $("#invList").innerHTML = list.length ? list.map(i => {
    const [label, tone] = STATUS[i.status] || [i.status, "muted"];
    const cn = i.kind === "credit_note";
    return `<div class="inv">
      <div class="ihead"><span><b>#${i.invoice_id}</b> ${cn ? `<span class="badge cn">↩️ إشعار دائن</span>` : ""}
        <span class="badge ${tone}">${label}</span> ${i.flags.length && i.status === "draft" ? `<span class="badge warn">⚠️ معلّمة</span>` : ""}</span>
        <span class="amt">${money(i.total)} د.أ</span></div>
      <div class="muted">${esc(i.customer || "زبون نقدي")} · ${esc(i.date)}</div>
      <div class="items">${i.lines.map(l => `${l.qty} × ${esc(l.name)} @ ${money(l.unit_price)}`).join("، ")}</div>
      ${i.status === "draft" ? (i.flags || []).map(f => `<div class="flag">⚠️ ${esc(f)}</div>`).join("") : ""}
      ${(i.validation || []).map(f => `<div class="err">⛔ ${esc(f)}</div>`).join("")}
      ${i.error && i.status === "draft" ? `<div class="err">رفض النظام: ${esc(i.error)}</div>` : ""}
      ${i.url ? `<a href="${esc(i.url)}" target="_blank" rel="noopener">🧾 عرض الفاتورة و QR</a> <div class="uuid">${esc(i.uuid)}</div>` : ""}
    </div>`;
  }).join("") : `<div class="empty">${ui.invoices.length ? "ما في فواتير بهالفلتر." : "لسا ما في فواتير.<br>ابعت أول بيعة بالمحادثة."}</div>`;
}

function renderLog(events) {
  const who = {owner: "👤 المالك", agent: "🤖 الوكيل", system: "⚙️ النظام"};
  const names = {message: "رسالة", run: "دورة تفكير", draft_created: "جهّز مسودة", approval_requested: "عرض بطاقة الاعتماد",
    approved: "اعتمد", approved_flagged: "اعتمد فاتورة معلّمة", submitted: "انرفعت", rejected: "رفضها النظام",
    cancelled: "ألغى مسودة", approval_declined: "أجّل الاعتماد", owner_edited: "عدّل مسودة", customer_saved: "حفظ زبون",
    draft_updated: "عدّل مسودة", draft_cancelled: "ألغى مسودة", credit_note_created: "جهّز إشعار دائن",
    settings_saved: "حفظ الإعدادات", product_added: "أضاف صنف", product_edited: "عدّل صنف", product_deleted: "حذف صنف",
    catalog_imported: "استورد كتالوج", catalog_reset: "رجّع الكتالوج الافتراضي", catalog_price_updated: "حدّث سعر بالكتالوج",
    customer_edited: "عدّل زبون", customer_deleted: "حذف زبون"};
  $("#log").innerHTML = (events || []).length ? events.map(e => {
    let d = "";
    try {
      const o = JSON.parse(e.detail || "null");
      if (o && e.action === "run") d = `${(o.steps || []).length} خطوات: ${(o.steps || []).map(s => s.tool).join(" ← ")}`;
      else if (o && o.text) d = o.text;
      else if (o) d = JSON.stringify(o);
    } catch (x) { d = e.detail || ""; }
    return `<div class="ev"><b>${who[e.actor] || esc(e.actor)}</b> · ${esc(names[e.action] || e.action)}
      <span class="when">· ${esc((e.ts || "").replace("T", " ").slice(5, 16))}</span>
      ${d ? `<div class="muted" style="font-size:12px;overflow-wrap:anywhere">${esc(d.slice(0, 220))}</div>` : ""}</div>`;
  }).join("") : `<div class="empty">السجل فاضي.</div>`;
}

/* ------------------------------------------------------------------ agent trace */
function traceHTML(s, live) {
  const obs = s.observation ? "\n→ " + JSON.stringify(s.observation).slice(0, 600) : "";
  return `<div class="step${live ? " live" : ""}" data-step="${s.step}"><b>${s.step}. ${esc(s.tool)}</b>
    <span class="muted">(${s.llm_seconds ?? "-"} ث)</span> · ${esc(s.thought || "")}
    <code>${esc(JSON.stringify(s.args))}${esc(obs)}</code></div>`;
}
function clearTrace() { $("#traceList").innerHTML = ""; }
function addLiveTrace(item) {
  if (!item) return;
  const list = $("#traceList");
  const old = $(`[data-step="${item.step}"]`, list);
  const tmp = document.createElement("div"); tmp.innerHTML = traceHTML(item, true);
  if (old) old.replaceWith(tmp.firstElementChild); else list.appendChild(tmp.firstElementChild);
}
function renderTrace(trace) { $("#traceList").innerHTML = trace.map(s => traceHTML(s)).join(""); }

/* ------------------------------------------------------------------ banners & toast */
function banner(id, tone, html, actions = []) {
  let el = document.getElementById("bn-" + id);
  if (!el) { el = document.createElement("div"); el.id = "bn-" + id; $("#banners").appendChild(el); }
  el.className = "banner " + tone;
  el.innerHTML = `<div class="grow">${html}</div>`;
  actions.forEach(([label, fn, cls]) => {
    const b = document.createElement("button"); b.className = "btn small " + (cls || ""); b.textContent = label; b.onclick = fn;
    el.appendChild(b);
  });
  return el;
}
function unbanner(id) { const el = document.getElementById("bn-" + id); if (el) el.remove(); }
let toastTimer;
function toast(msg) {
  const t = $("#toast"); t.textContent = msg; t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, 2600);
}

function closeReminder(s) {
  const key = "fwt_close_dismissed_" + new Date().toISOString().slice(0, 10);
  if (s && s.close_due && s.pending_count && !localStorage.getItem(key) && !ui.demo) {
    banner("close", "warn", `🕘 صار وقت تسكير اليوم (${esc(s.close_time)})، وعندك <b>${s.pending_count}</b> مسودات بتستنى اعتمادك.`,
      [["📋 اعرض بطاقة الاعتماد", () => { unbanner("close"); act("close_day", "📋 سكّر اليوم"); }, "primary"],
       ["✕", () => { localStorage.setItem(key, "1"); unbanner("close"); }]]);
  } else unbanner("close");
}

/* ------------------------------------------------------------------ quick replies */
let chipItems = [];
async function loadChips() {
  try {
    chipItems = (await (await fetch("/api/quick-replies?shop_id=" + encodeURIComponent(shop))).json()).items;
  } catch (e) { chipItems = []; }
  renderChips();
}
function renderChips() {
  const hidden = localStorage.getItem("fwt_chips_hidden") === "1";
  $("#chips").hidden = hidden;
  $("#chipsRow").innerHTML = chipItems.map(c =>
    `<button class="chip${c.pinned ? " pinned" : ""}" data-id="${c.id}" title="${esc(c.text)}">${c.pinned ? "📌 " : ""}${esc(c.text)}</button>`).join("")
    || `<span class="muted" style="font-size:12.5px">ما في رسائل جاهزة. أضف من ✏️ تعديل.</span>`;
  $$(".chip").forEach(b => { b.disabled = ui.busy; b.onclick = () => send(chipItems.find(c => c.id == b.dataset.id).text); });
}
async function saveAsQuickReply(text, btn) {
  btn.disabled = true;
  const r = await fetch("/api/quick-replies", {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({shop_id: shop, text})});
  if (r.ok) { chipItems = (await r.json()).items; renderChips(); btn.textContent = "⭐ انحفظت"; toast("انحفظت كرسالة جاهزة"); }
  else { btn.disabled = false; toast("ما انحفظت"); }
}

/* ------------------------------------------------------------------ modal: settings & reports */
async function api(method, url, body) {
  const opt = {method, headers: {}};
  if (body instanceof FormData) opt.body = body;
  else if (body) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch(url, opt);
  let j = {};
  try { j = await r.json(); } catch (e) {}
  if (!r.ok) throw new Error(j.detail || j.error || ("خطأ " + r.status));
  return j;
}
const q = s => "shop_id=" + encodeURIComponent(s);

function openModal(title, tabs, start) {
  $("#modalTitle").textContent = title;
  $("#modal").hidden = false;
  const tabsEl = $("#modalTabs");
  tabsEl.innerHTML = tabs.map(([k, l]) => `<button data-k="${k}">${l}</button>`).join("");
  tabsEl.hidden = tabs.length < 2;
  const go = k => {
    $$("button", tabsEl).forEach(b => b.classList.toggle("on", b.dataset.k === k));
    $("#modalBody").innerHTML = `<div class="empty">لحظة…</div>`;
    tabs.find(t => t[0] === k)[2]($("#modalBody")).catch(e => { $("#modalBody").innerHTML = `<div class="empty">${esc(e.message)}</div>`; });
  };
  $$("button", tabsEl).forEach(b => b.onclick = () => go(b.dataset.k));
  go(start || tabs[0][0]);
}
function closeModal() { $("#modal").hidden = true; loadChips(); refresh(); }

function openSettings(tab) {
  openModal("⚙️ الإعدادات", [
    ["chips", "الرسائل الجاهزة", paneChips], ["customers", "الزبائن", paneCustomers],
    ["products", "الأصناف", paneProducts], ["shop", "إعدادات المحل", paneShop]], tab);
}

async function paneChips(el) {
  const items = (await api("GET", "/api/quick-replies?" + q(shop))).items;
  const hidden = localStorage.getItem("fwt_chips_hidden") === "1";
  el.innerHTML = `
    <div class="toolbar"><label class="switch"><input type="checkbox" id="qShow" ${hidden ? "" : "checked"}> إظهار شريط الرسائل الجاهزة</label>
      <span style="flex:1"></span><button class="btn small" id="qReset">↺ استعادة الافتراضي</button></div>
    <p class="muted" style="font-size:13px;margin:0 0 8px">📌 المثبتة بتظهر أول. رتّب بالأسهم. وكمان بتقدر تحفظ أي رسالة بعتها بالمحادثة من زر ⭐ تحتها.</p>
    <div class="list">${items.map((c, i) => `<div class="li${c.pinned ? " pinned" : ""}" data-id="${c.id}">
      <span class="txt">${c.pinned ? "📌 " : ""}${esc(c.text)}</span>
      <button class="iconbtn" data-a="pin" title="${c.pinned ? "إلغاء التثبيت" : "تثبيت"}">${c.pinned ? "📍" : "📌"}</button>
      <button class="iconbtn" data-a="up" title="لفوق" ${i === 0 ? "disabled" : ""}>▲</button>
      <button class="iconbtn" data-a="down" title="لتحت" ${i === items.length - 1 ? "disabled" : ""}>▼</button>
      <button class="iconbtn" data-a="edit" title="تعديل النص">✏️</button>
      <button class="iconbtn" data-a="del" title="حذف">🗑</button></div>`).join("") || `<div class="empty">ما في رسائل.</div>`}</div>
    <form class="addrow" id="qAdd"><input class="field" name="t" maxlength="300" placeholder="رسالة جديدة، مثلًا: بعت بيجامتين ب12 كاش" required>
      <button class="btn primary">➕ إضافة</button></form>`;
  const reload = () => paneChips(el);
  $("#qShow").onchange = e => { localStorage.setItem("fwt_chips_hidden", e.target.checked ? "0" : "1"); renderChips(); };
  $("#qReset").onclick = async () => { if (confirm("ترجع الرسائل السبع الافتراضية؟ رح تنحذف الرسائل اللي أضفتها.")) { await api("POST", "/api/quick-replies/reset", {shop_id: shop}); reload(); } };
  $("#qAdd").onsubmit = async e => { e.preventDefault(); try { await api("POST", "/api/quick-replies", {shop_id: shop, text: e.target.t.value}); reload(); } catch (x) { toast(x.message); } };
  $$(".li", el).forEach(li => {
    const id = li.dataset.id, item = items.find(x => x.id == id);
    $$("button", li).forEach(b => b.onclick = async () => {
      try {
        const a = b.dataset.a;
        if (a === "pin") await api("PATCH", `/api/quick-replies/${id}`, {shop_id: shop, pinned: !item.pinned});
        if (a === "up" || a === "down") await api("PATCH", `/api/quick-replies/${id}`, {shop_id: shop, move: a === "up" ? -1 : 1});
        if (a === "del") await api("DELETE", `/api/quick-replies/${id}?` + q(shop));
        if (a === "edit") { const t = prompt("عدّل الرسالة:", item.text); if (!t) return; await api("PATCH", `/api/quick-replies/${id}`, {shop_id: shop, text: t}); }
        reload();
      } catch (x) { toast(x.message); }
    });
  });
}

async function paneCustomers(el) {
  const items = (await api("GET", "/api/customers?" + q(shop))).items;
  el.innerHTML = `<p class="muted" style="font-size:13px;margin-top:0">👥 الوكيل بيتذكر الزبائن تلقائيًا من الفواتير اللي بتعتمدها، فما بيرجع يسألك عن الرقم الضريبي لنفس المنشأة.</p>
    <div class="tblwrap"><table class="tbl"><tr><th>الاسم</th><th>النوع</th><th>الرقم الضريبي</th><th>الدفع المعتاد</th><th>آخر مرة</th><th></th></tr>
    ${items.map(c => `<tr data-id="${c.id}"><td><input name="name" value="${esc(c.name)}"></td>
      <td><select name="customer_type"><option value="consumer">مستهلك</option><option value="business">منشأة</option></select></td>
      <td><input name="tax_number" inputmode="numeric" value="${esc(c.tax_number || "")}"></td>
      <td><select name="default_payment"><option value="">—</option><option value="cash">نقدي</option><option value="credit">آجل</option></select></td>
      <td class="muted">${esc((c.last_seen || "").slice(0, 10))}</td>
      <td style="white-space:nowrap"><button class="btn small" data-a="save">💾</button> <button class="btn small danger" data-a="del">🗑</button></td></tr>`).join("")
      || `<tr><td colspan="6" class="empty">لسا ما في زبائن محفوظين. بينحفظوا لحالهم بعد أول اعتماد لفاتورة باسم زبون.</td></tr>`}</table></div>
    <h4 class="sect">➕ إضافة زبون</h4>
    <form class="formgrid" id="cAdd"><label>الاسم<input class="field" name="name" required></label>
      <label>النوع<select class="field" name="customer_type"><option value="consumer">مستهلك</option><option value="business">منشأة</option></select></label>
      <label>الرقم الضريبي<input class="field" name="tax_number" inputmode="numeric"></label>
      <label>الدفع المعتاد<select class="field" name="default_payment"><option value="">—</option><option value="cash">نقدي</option><option value="credit">آجل</option></select></label>
      <label>&nbsp;<button class="btn primary">إضافة</button></label></form>`;
  $$("tr[data-id]", el).forEach(tr => {
    const c = items.find(x => x.id == tr.dataset.id);
    $("[name=customer_type]", tr).value = c.customer_type; $("[name=default_payment]", tr).value = c.default_payment || "";
    $("[data-a=save]", tr).onclick = async () => {
      try {
        await api("PATCH", `/api/customers/${c.id}`, {shop_id: shop, name: $("[name=name]", tr).value,
          customer_type: $("[name=customer_type]", tr).value, tax_number: $("[name=tax_number]", tr).value,
          default_payment: $("[name=default_payment]", tr).value});
        toast("انحفظ");
      } catch (x) { toast(x.message); }
    };
    $("[data-a=del]", tr).onclick = async () => { if (confirm(`تحذف ${c.name}؟`)) { await api("DELETE", `/api/customers/${c.id}?` + q(shop)); paneCustomers(el); } };
  });
  $("#cAdd").onsubmit = async e => {
    e.preventDefault(); const f = e.target;
    try {
      await api("POST", "/api/customers", {shop_id: shop, name: f.name.value, customer_type: f.customer_type.value,
        tax_number: f.tax_number.value, default_payment: f.default_payment.value});
      paneCustomers(el);
    } catch (x) { toast(x.message); }
  };
}

async function paneProducts(el) {
  let {items, custom} = await api("GET", "/api/products?" + q(shop));
  const types = [...new Set(items.map(p => p.type))].sort();
  el.innerHTML = `
    <div class="toolbar"><input class="field" id="pSearch" placeholder="🔎 ابحث بالاسم أو اللون أو المرادف" style="flex:1;min-width:180px">
      <select class="field" id="pType" style="width:auto"><option value="">كل الأنواع</option>${types.map(t => `<option>${esc(t)}</option>`).join("")}</select></div>
    <div class="toolbar"><a class="btn small" href="/api/products/export.csv?${q(shop)}">⬇️ تصدير CSV</a>
      <label class="btn small">⬆️ استيراد CSV<input type="file" id="pImport" accept=".csv,text/csv" hidden></label>
      <button class="btn small" id="pReset">↺ الكتالوج الافتراضي</button>
      <span class="muted" style="font-size:12.5px">${custom ? "كتالوج خاص بمحلك" : "هذا الكتالوج الافتراضي. أول تعديل بيعمل نسخة خاصة بمحلك."} · ${items.length} صنف</span></div>
    <div class="tblwrap"><table class="tbl" id="pTable"><thead><tr><th>الصنف</th><th>النوع</th><th>اللون</th><th>المقاس</th><th>السعر</th><th>الضريبة</th><th>المرادفات</th><th></th></tr></thead><tbody></tbody></table></div>
    <h4 class="sect">➕ إضافة صنف</h4>
    <form class="formgrid" id="pAdd"><label>الاسم<input class="field" name="name" required placeholder="قبعة صوف"></label>
      <label>السعر شامل الضريبة (د.أ)<input class="field" name="price_jod" type="number" step="0.001" min="0.001" required></label>
      <label>المرادفات (مفصولة بـ |)<input class="field" name="aliases" placeholder="قبعة|طاقية"></label>
      <label>النوع (اختياري)<input class="field" name="type" placeholder="hat"></label>
      <label>اللون<input class="field" name="color"></label><label>المقاس<input class="field" name="size"></label>
      <label>الضريبة<select class="field" name="tax_rate"><option value="0.16">16%</option><option value="0.1">10%</option><option value="0.08">8%</option><option value="0.05">5%</option><option value="0.04">4%</option><option value="0.02">2%</option><option value="0.01">1%</option><option value="0">0%</option></select></label>
      <label>&nbsp;<button class="btn primary">إضافة</button></label></form>`;
  const ensureCustom = async () => {
    if (custom) return;
    items = (await api("POST", "/api/products/customize", {shop_id: shop})).items; custom = true;
  };
  const draw = () => {
    const s = $("#pSearch").value.trim(), t = $("#pType").value;
    const rows = items.filter(p => (!t || p.type === t) && (!s || [p.name, p.color, p.size, p.aliases, p.sku].join(" ").includes(s)));
    $("#pTable tbody").innerHTML = rows.slice(0, 300).map(p => `<tr data-sku="${esc(p.sku)}">
      <td><input name="name" value="${esc(p.name)}"></td><td class="muted">${esc(p.type)}</td>
      <td><input name="color" value="${esc(p.color)}" style="width:70px"></td><td><input name="size" value="${esc(p.size)}" style="width:55px"></td>
      <td><input name="price_jod" type="number" step="0.001" value="${p.price_jod}" style="width:80px"></td>
      <td class="num">${Math.round(p.tax_rate * 100)}%</td><td><input name="aliases" value="${esc(p.aliases)}"></td>
      <td style="white-space:nowrap"><button class="btn small" data-a="save">💾</button> <button class="btn small danger" data-a="del">🗑</button></td></tr>`).join("")
      || `<tr><td colspan="8" class="empty">ما في نتائج.</td></tr>`;
    $$("#pTable tbody tr[data-sku]").forEach(tr => {
      const sku = tr.dataset.sku;
      $("[data-a=save]", tr).onclick = async () => {
        try {
          await ensureCustom();
          const p = items.find(x => x.sku === sku);
          items = (await api("PATCH", `/api/products/${p.id}`, {shop_id: shop, name: $("[name=name]", tr).value,
            color: $("[name=color]", tr).value, size: $("[name=size]", tr).value,
            price_jod: Number($("[name=price_jod]", tr).value), aliases: $("[name=aliases]", tr).value})).items;
          toast("انحفظ الصنف");
        } catch (x) { toast(x.message); }
      };
      $("[data-a=del]", tr).onclick = async () => {
        if (!confirm("تحذف هالصنف من كتالوج محلك؟")) return;
        try {
          await ensureCustom();
          const p = items.find(x => x.sku === sku);
          items = (await api("DELETE", `/api/products/${p.id}?` + q(shop))).items; draw();
        } catch (x) { toast(x.message); }
      };
    });
  };
  $("#pSearch").oninput = draw; $("#pType").onchange = draw;
  $("#pAdd").onsubmit = async e => {
    e.preventDefault(); const f = e.target;
    try {
      items = (await api("POST", "/api/products", {shop_id: shop, name: f.name.value, price_jod: Number(f.price_jod.value),
        aliases: f.aliases.value, type: f.type.value, color: f.color.value, size: f.size.value, tax_rate: Number(f.tax_rate.value)})).items;
      custom = true; f.reset(); toast("✅ انضاف الصنف، والوكيل صار يعرفه"); $("#pSearch").value = ""; draw();
    } catch (x) { toast(x.message); }
  };
  $("#pImport").onchange = async e => {
    const file = e.target.files[0]; if (!file) return;
    const fd = new FormData(); fd.append("shop_id", shop); fd.append("file", file);
    try { const j = await api("POST", "/api/products/import", fd); toast(`✅ انستورد ${j.imported} صنف`); paneProducts(el); }
    catch (x) { toast(x.message); }
  };
  $("#pReset").onclick = async () => { if (confirm("ترجع للكتالوج الافتراضي؟ تعديلاتك على الأصناف رح تنحذف.")) { await api("POST", "/api/products/reset", {shop_id: shop}); paneProducts(el); } };
  draw();
}

async function paneShop(el) {
  const {settings: s, accountant_url} = await api("GET", "/api/settings?" + q(shop));
  el.innerHTML = `<form class="formgrid" id="sForm">
      <label>اسم المحل<input class="field" name="seller_name" value="${esc(s.seller_name)}" required></label>
      <label>الرقم الضريبي للمحل<input class="field" name="seller_tax_number" inputmode="numeric" value="${esc(s.seller_tax_number)}" required></label>
      <label>رقم النشاط<input class="field" name="activity_number" value="${esc(s.activity_number)}"></label>
      <label>وقت تسكير اليوم (للتذكير)<input class="field" name="close_time" type="time" value="${esc(s.close_time)}"></label>
      <label>طريقة الدفع الافتراضية<select class="field" name="default_payment"><option value="cash">نقدي</option><option value="credit">آجل</option></select></label>
      <label class="switch"><input type="checkbox" name="price_flag_enabled" ${s.price_flag_enabled ? "checked" : ""}> نبّهني إذا السعر مختلف عن الكتالوج</label>
      <label>نسبة التسامح بالسعر (%)<input class="field" name="price_tolerance_pct" type="number" min="0" max="50" step="0.5" value="${s.price_tolerance_pct}"></label>
      <label>&nbsp;<button class="btn primary">💾 احفظ</button></label></form>
    <p class="muted" style="font-size:12.5px">اسم المحل ورقمه الضريبي بيظهروا على الفواتير الجديدة. الفواتير المرفوعة بتضل باسمها وقت الرفع.</p>
    <h4 class="sect">🧮 رابط المحاسب (قراءة فقط)</h4>
    <div class="addrow"><input class="field" readonly value="${esc(accountant_url)}" id="accUrl" dir="ltr">
      <button class="btn small" id="accCopy">📋 نسخ</button><a class="btn small" href="${esc(accountant_url)}" target="_blank">فتح</a></div>
    <p class="muted" style="font-size:12.5px">المحاسب بيشوف الفواتير المرفوعة وبيصدّرها CSV، بدون ما يقدر يعدّل أو يعتمد إشي.</p>`;
  const f = $("#sForm");
  f.default_payment.value = s.default_payment;
  f.onsubmit = async e => {
    e.preventDefault();
    try {
      await api("PUT", "/api/settings", {shop_id: shop, seller_name: f.seller_name.value, seller_tax_number: f.seller_tax_number.value,
        activity_number: f.activity_number.value, close_time: f.close_time.value, default_payment: f.default_payment.value,
        price_flag_enabled: f.price_flag_enabled.checked, price_tolerance_pct: Number(f.price_tolerance_pct.value || 0)});
      toast("✅ انحفظت إعدادات المحل");
    } catch (x) { toast(x.message); }
  };
  $("#accCopy").onclick = () => { navigator.clipboard?.writeText(accountant_url); toast("انسخ الرابط"); };
}

function openReports() {
  openModal("📊 التقارير", [["7", "آخر 7 أيام", el => paneReport(el, 7)], ["30", "آخر 30 يوم", el => paneReport(el, 30)],
    ["export", "تصدير للمحاسب", paneExport]], "7");
}

function barsSVG(series) {
  const W = 640, H = 170, n = series.length, gap = n > 14 ? 2 : 6;
  const top = Math.max(1, ...series.map(s => s.sales));
  const bw = Math.max(2, (W - gap * (n + 1)) / n);
  let out = `<svg class="chart" viewBox="0 0 ${W} ${H + 22}" role="img" aria-label="المبيعات اليومية">`;
  series.forEach((s, i) => {
    const h = Math.max(0, s.sales) / top * (H - 16);
    const x = W - gap - (i + 1) * (bw + gap);
    out += `<rect x="${x}" y="${H - h}" width="${bw}" height="${h}" rx="3" fill="${i === n - 1 ? "#1a7f37" : "#1d3557"}"><title>${s.date}: ${money(s.sales)} د.أ</title></rect>`;
    if (n <= 14 || i % 5 === 0) out += `<text x="${x + bw / 2}" y="${H + 15}" font-size="11" text-anchor="middle" fill="#667085">${s.date.slice(5)}</text>`;
  });
  return out + `<line x1="0" y1="${H}" x2="${W}" y2="${H}" stroke="#e6e1d8"/></svg>`;
}

async function paneReport(el, days) {
  const r = await api("GET", `/api/reports?${q(shop)}&days=${days}`);
  const t = r.totals;
  el.innerHTML = `<div class="rkpis"><div><span>المبيعات المرفوعة</span><b>${money(t.sales)}</b></div><div><span>الضريبة</span><b>${money(t.tax)}</b></div>
      <div><span>فواتير</span><b>${t.invoices}</b></div><div><span>إشعارات دائنة</span><b>${t.credit_notes}</b></div>
      <div><span>معلّمة للمراجعة</span><b>${r.flagged_count}</b></div><div><span>رفضها النظام</span><b>${r.rejected_count}</b></div></div>
    <h4 class="sect">المبيعات اليومية (د.أ)</h4>${barsSVG(r.series)}
    <h4 class="sect">أكثر الأصناف مبيعًا</h4>
    <table class="tbl"><tr><th>الصنف</th><th>الكمية</th><th>المجموع (د.أ)</th></tr>${r.top_items.map(i =>
      `<tr><td>${esc(i.name)}</td><td class="num">${i.qty}</td><td class="num">${money(i.total)}</td></tr>`).join("") || `<tr><td colspan="3" class="empty">لسا ما في مبيعات مرفوعة بهالفترة.</td></tr>`}</table>
    ${r.price_suggestions.length ? `<h4 class="sect">💡 اقتراحات أسعار</h4>${r.price_suggestions.map(sg =>
      `<div class="banner info"><div class="grow">بتبيع <b>${esc(sg.name)}</b> بـ ${sg.observed_price} مش ${sg.catalog_price} (${sg.count} مرات). تحدّث الكتالوج؟</div>
       <button class="btn small green" data-sku="${esc(sg.sku)}" data-p="${sg.observed_price}">✔️ حدّث</button></div>`).join("")}` : ""}
    <div class="toolbar" style="margin-top:14px"><a class="btn small primary" target="_blank" href="/report?${q(shop)}&days=${days}">🖨️ تقرير قابل للطباعة</a>
      <a class="btn small" target="_blank" href="/eval">🎯 كيف بنقيس دقة الوكيل؟</a></div>`;
  $$("[data-sku]", el).forEach(b => b.onclick = () => { closeModal(); act(`price:${b.dataset.sku}:${b.dataset.p}`, `✔️ حدّث السعر لـ ${b.dataset.p}`); });
}

async function paneExport(el) {
  const today = new Date().toISOString().slice(0, 10);
  const first = today.slice(0, 8) + "01";
  el.innerHTML = `<p class="muted" style="margin-top:0">ملف CSV بالفواتير المرفوعة (والإشعارات الدائنة بالسالب)، بيفتح على Excel بالعربي.</p>
    <form class="formgrid" id="xForm"><label>من<input class="field" type="date" name="start" value="${first}"></label>
      <label>إلى<input class="field" type="date" name="end" value="${today}"></label>
      <label class="switch"><input type="checkbox" name="drafts"> مع المسودات والملغاة</label>
      <label>&nbsp;<button class="btn primary">⬇️ تنزيل CSV</button></label></form>`;
  $("#xForm").onsubmit = e => {
    e.preventDefault(); const f = e.target;
    location.href = `/api/export.csv?${q(shop)}&start=${f.start.value}&end=${f.end.value}&include_drafts=${f.drafts.checked}`;
  };
}

/* ------------------------------------------------------------------ demo scenario (judges) */
const SCENARIO = [
  {text: "بعت لأبو خالد 3 بناطيل جينز كل واحد بـ 15 ليرة وجاكيت بـ 30، دفع كاش",
   note: "بيعة عادية باللهجة: الوكيل بيبحث بالكتالوج وبيجهّز مسودة نقدية ب75 د.أ («ليرة» = دينار)."},
  {text: "بعت معطف ب40 بدل 45 عملتله خصم", note: "هلق الوكيل رح يعلّم الخصم، لأن السعر أقل من الكتالوج، فبدها مراجعتك."},
  {text: "حط على حساب بوتيك النور 10 بلايز ب9، بدفعوا آخر الشهر",
   note: "فاتورة آجلة لمنشأة: الوكيل ما بيخمّن الرقم الضريبي، رح يسأل عنه."},
  {text: "12345678", note: "منجاوب على سؤاله بالرقم الضريبي، فبيكمّل المسودة.", ifAsked: true},
  {text: "بعت شوية قمصان الصبح", note: "رسالة ناقصة: بدل ما يخمّن، الوكيل رح يسأل عن الكمية والسعر."},
  {text: "سكّر اليوم", note: "هون نقطة الموافقة البشرية: الوكيل بيعرض بطاقة الاعتماد وبيوقف."},
];
const SCENARIO_AFTER = [
  {text: "أبو خالد رجّع الجاكيت", note: "مرتجع: الوكيل بيلاقي الفاتورة المرفوعة وبيجهّز إشعار دائن، وبرضو بيستنى موافقتك."},
  {text: "كم بعنا اليوم؟", note: "ملخص المبيعات والضريبة من السجل، بدون تخمين."},
];

async function startDemo() {
  if (ui.busy) return;
  if (ui.demo) return stopDemo();
  shop = newShopId(); localStorage.setItem("fwt_shop", shop);
  chat.innerHTML = ""; clearTrace(); approvals.length = 0;
  ui.demo = {stopped: false};
  $("#demoBtn").innerHTML = "⏹ <span>أوقف العرض</span>";
  welcome(); await loadChips(); await refresh();
  await runSteps(SCENARIO);
  if (!ui.demo || ui.demo.stopped) return;
  banner("demo", "demo", `<span class="step-no">دورك</span> <b>اضغط «✅ اعتمد الجاهزة» بنفسك.</b>
    الوكيل ما بيرفع إشي بدونك. بتقدر كمان تعدّل المعطف لـ45 من «✏️ عدّل» فيصير جاهز.`,
    [["كمّل القصة: مرتجع + ملخص ▶️", async () => { await runSteps(SCENARIO_AFTER, SCENARIO.length); finishDemo(); }],
     ["إنهاء", stopDemo]]);
}
async function runSteps(steps, offset = 0) {
  const total = SCENARIO.length + SCENARIO_AFTER.length;
  for (let i = 0; i < steps.length; i++) {
    if (!ui.demo || ui.demo.stopped) return;
    const s = steps[i];
    if (s.ifAsked) {
      const last = [...$$(".row.agent .bubble")].pop();
      if (!last || !/ضريبي/.test(last.textContent)) continue;
    }
    banner("demo", "demo", `<span class="step-no">${offset + i + 1} / ${total}</span> ${esc(s.note)}`, [["⏹ أوقف", stopDemo]]);
    await new Promise(r => setTimeout(r, 900));
    if (!ui.demo || ui.demo.stopped) return;
    await send(s.text);
  }
}
function finishDemo() {
  banner("demo", "demo", "🎉 خلصت القصة: رسائل باللهجة ← مسودات ← تنبيهات ← سؤال بدل التخمين ← اعتمادك ← رفع مع QR ← مرتجع. جرّب رسائلك إنت هلق!",
    [["تمام", stopDemo]]);
}
function stopDemo() {
  if (ui.demo) ui.demo.stopped = true;
  ui.demo = null; unbanner("demo");
  $("#demoBtn").innerHTML = "▶️ <span>جرّب السيناريو</span>";
}

/* ------------------------------------------------------------------ offline queue */
const OUTBOX = "fwt_outbox";
function queueOffline(text) {
  const box = JSON.parse(localStorage.getItem(OUTBOX) || "[]");
  box.push({shop, text}); localStorage.setItem(OUTBOX, JSON.stringify(box));
  ownerBubble(text, {queued: true});
  banner("offline", "warn", `📴 ما في نت. رسائلك محفوظة على الجهاز (${box.length}) ورح تنبعت لحالها لما يرجع الاتصال.`);
}
async function flushOutbox() {
  const box = JSON.parse(localStorage.getItem(OUTBOX) || "[]").filter(m => m.shop === shop);
  if (!box.length) { unbanner("offline"); return; }
  banner("offline", "info", `📶 رجع النت، عم ببعت ${box.length} رسائل محفوظة…`);
  localStorage.setItem(OUTBOX, "[]");
  $$(".row.queued").forEach(r => r.classList.remove("queued"));
  for (const m of box) {
    while (ui.busy) await new Promise(r => setTimeout(r, 300));
    await send(m.text, null, {silent: true});
  }
  unbanner("offline");
}
window.addEventListener("online", flushOutbox);
window.addEventListener("offline", () => banner("offline", "warn", "📴 انقطع النت. اكتب عادي، ورسائلك رح تنبعت لما يرجع."));

/* ------------------------------------------------------------------ server wake-up (cold start) */
async function checkHealth() {
  const slow = setTimeout(() => banner("wake", "info", "⏳ الخادم بيصحى… (الاستضافة المجانية بتنام وقت الخمول، أول فتحة ممكن تاخد لحد دقيقة)"), 2500);
  try {
    const h = await (await fetch("/health", {cache: "no-store"})).json();
    if (!h.llm_ready) ui.llmReady = false;
  } catch (e) {
    banner("wake", "bad", "ما قدرت أوصل للخادم. جرّب تحدّث الصفحة بعد شوي.", [["↻ تحديث", () => location.reload()]]);
    clearTimeout(slow); return;
  }
  clearTimeout(slow); unbanner("wake");
}

/* ------------------------------------------------------------------ wiring */
function welcome() {
  agentReply({text: "أهلين! أنا فوترني 👋\nابعتلي أي بيعة زي ما بتحكيها: كتابة، أو رسالة صوتية 🎤، أو صورة الورقة 📷.\n" +
    "بجهّز الفواتير طول اليوم، وآخر اليوم بعرضها عليك. *ما برفع إشي على نظام الفوترة قبل موافقتك.*", kind: "text"}, {save: false});
}

const ta = $("#t");
function autosize() { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, 140) + "px"; }
ta.addEventListener("input", autosize);
ta.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("#f").requestSubmit(); } });
$("#f").onsubmit = e => { e.preventDefault(); const v = ta.value.trim(); if (!v || ui.busy) return; ta.value = ""; autosize(); send(v); };
$("#img").onclick = () => $("#file").click();
$("#file").onchange = e => { const f = e.target.files[0]; if (f) send("", f); e.target.value = ""; };
$("#editChips").onclick = () => openSettings("chips");
$("#settingsBtn").onclick = () => openSettings();
$("#reportsBtn").onclick = openReports;
$("#modalClose").onclick = closeModal;
$("#modal").addEventListener("click", e => { if (e.target.id === "modal") closeModal(); });
document.addEventListener("keydown", e => { if (e.key === "Escape") { if (!$("#modal").hidden) closeModal(); closeDrawer(); } });
$("#demoBtn").onclick = startDemo;
$("#resetBtn").onclick = () => {
  if (!confirm("تبدأ جلسة جديدة؟ الفواتير الحالية بتضل محفوظة بس ما رح تشوفها هون.")) return;
  localStorage.removeItem(HIST_KEY()); localStorage.removeItem("fwt_shop"); location.reload();
};
$("#kPending").onclick = () => { if (ui.summary && ui.summary.pending_count && !ui.busy) { closeDrawer(); act("close_day", "📋 سكّر اليوم"); } };
$$(".side .tabs button").forEach(b => b.onclick = () => {
  $$(".side .tabs button, .side .tab").forEach(x => x.classList.remove("on"));
  b.classList.add("on"); $("#" + b.dataset.tab).classList.add("on");
});
$$("#filters button").forEach(b => b.onclick = () => {
  ui.filter = b.dataset.f; $$("#filters button").forEach(x => x.classList.toggle("on", x === b)); renderInvoices();
});
function openDrawer() { $("#side").classList.add("open"); $("#backdrop").hidden = false; }
function closeDrawer() { $("#side").classList.remove("open"); $("#backdrop").hidden = true; }
$("#drawerBtn").onclick = openDrawer;
$("#closeDrawer").onclick = closeDrawer;
$("#backdrop").onclick = closeDrawer;

let rec = null, chunks = [];
/* Speech recognition runs next to the recorder (Chrome / Edge / Safari): the words reach the agent in a
   second, and the audio file is still sent so the server can transcribe it when the browser can't. */
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
function startRecognition() {
  if (!SR) return null;
  const r = new SR(), st = {r, text: [], done: null};
  r.lang = "ar-JO"; r.continuous = true; r.interimResults = false; r.maxAlternatives = 1;
  r.onresult = e => { for (let i = e.resultIndex; i < e.results.length; i++) if (e.results[i].isFinal) st.text.push(e.results[i][0].transcript); };
  st.ended = new Promise(res => { st.done = res; });
  r.onend = () => st.done(); r.onerror = () => st.done();
  try { r.start(); } catch (_) { return null; }
  return st;
}
async function stopRecognition(st) {
  if (!st) return "";
  try { st.r.stop(); } catch (_) {}
  await Promise.race([st.ended, new Promise(res => setTimeout(res, 2500))]);
  return st.text.join(" ").trim();
}
$("#mic").onclick = async () => {
  const btn = $("#mic");
  if (rec && rec.state === "recording") { rec.stop(); return; }
  if (ui.busy) return;
  try {
    const stream = await navigator.mediaDevices.getUserMedia({audio: true});
    rec = new MediaRecorder(stream); chunks = [];
    const recog = startRecognition();
    rec.ondataavailable = e => chunks.push(e.data);
    rec.onstop = async () => {
      stream.getTracks().forEach(t => t.stop()); btn.classList.remove("rec"); btn.textContent = "🎤";
      const type = rec.mimeType || "audio/webm";
      const ext = type.includes("ogg") ? "ogg" : type.includes("mp4") ? "m4a" : "webm";
      const transcript = await stopRecognition(recog);
      send("", new File([new Blob(chunks, {type})], "voice." + ext, {type}), {transcript});
    };
    rec.start(); btn.classList.add("rec"); btn.textContent = "⏹";
    toast("🎙️ عم بسجّل… اضغط ⏹ لما تخلص");
  } catch (e) { agentReply({text: "ما قدرت أوصل للمايكروفون. اسمح للمتصفح يستخدمه، أو اكتب البيعة.", kind: "error"}); }
};

(async function init() {
  if (window.innerWidth < 600) ta.placeholder = "اكتب البيعة زي ما بتحكيها…";
  checkHealth();
  welcome();
  restoreHist();
  loadChips();
  await refresh();
  if (navigator.onLine) flushOutbox();
  if ("speechSynthesis" in window) speechSynthesis.getVoices();
})();
