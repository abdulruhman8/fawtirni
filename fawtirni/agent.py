"""Fawtirni agent: turns a shop owner's messages into validated invoices, then waits for approval.

Design
- The LLM plans step by step and picks a tool each step (JSON tool calls, max N steps).
- Submitting to the invoicing system is NOT a tool the LLM can call. Only the owner's explicit
  approval (button or approval word) triggers `approve_and_submit`, which is plain code.
"""
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from . import config, invoice, jofotara
from .catalog import Catalog, normalize
from .store import Store

APPROVE_WORDS = {"موافق", "اعتمد", "اعتمدها", "اعتمد الكل", "تمام اعتمد", "يلا اعتمد", "ارفعها", "ok", "اوكي"}
CANCEL_WORDS = {"لا", "مش هلق", "بعدين", "الغي", "إلغاء", "الغاء"}

SYSTEM_PROMPT = """أنت "فوترني"، وكيل ذكي يعمل لصاحب محل ملابس صغير في الأردن.
هدفك الثابت: كل بيعة يخبرك بها صاحب المحل تصبح فاتورة صحيحة جاهزة للرفع على نظام الفوترة الوطني، دون أن ترفع أي شيء بنفسك.

تفهم اللهجة الأردنية: "ليرة" = دينار. "بعت" = بيع. "حط على حساب" أو "بدفع آخر الشهر" = دفع آجل (credit).
الدفع بالبطاقة أو كليك أو كاش = دفع فوري (cash). "زلمة/وحدة/زبون" بدون اسم = مستهلك (consumer).
"حبة/وحدة" = قطعة. أرقام مكتوبة بالكلمات (سبعة، خمسة وثلاثين) تتحول لأرقام. "كنزتين" = 2 كنزة. "بيجامتين" = 2.
شركة أو محل أو مؤسسة باسمها = منشأة (business) وتحتاج رقمها الضريبي.

قواعد صارمة:
1. لا تخمّن الكمية أو السعر أو الرقم الضريبي. إذا نقص شيء ضروري استخدم ask_owner بسؤال واحد قصير باللهجة.
   استثناء: إذا ذكر الصنف بدون سعر وكان واضحًا، اسأل عن السعر ولا تأخذ سعر الكتالوج من نفسك.
2. قبل إنشاء أي فاتورة ابحث عن كل الأصناف دفعة واحدة بـ search_catalog واستخدم sku من النتائج فقط.
   لا تسأل أبدًا عن اللون أو المقاس: إذا لم يحددهما اختر أول نتيجة من نفس النوع.
3. السعر الذي يذكره المالك هو سعر البيع للقطعة شامل الضريبة. اكتبه كما قاله حتى لو اختلف عن الكتالوج (النظام سيعلّمه للمراجعة).
4. لا تغيّر سعرًا أو كمية من تلقاء نفسك. لا تراسل الزبائن. لا تقدم استشارة ضريبية أو قانونية.
5. المرتجع ("رجّع") = إشعار دائن: ابحث عن الفاتورة الأصلية المرفوعة بـ find_invoices ثم create_credit_note.
6. "سكّر اليوم" أو "خلصنا" أو طلب الاعتماد = request_approval.
7. رسالة صوتية = transcribe_audio أولًا. صورة = read_image أولًا. ثم تعامل مع النص الناتج.
   في أوراق المبيعات: الرقم بعد × هو سعر القطعة، والرقم في أول السطر هو الكمية (إذا لم يوجد فالكمية 1)،
   والأرقام بين 28 و46 بعد بنطلون أو حذاء أو عباية هي مقاس وليست كمية. كل زبون مسمّى له فاتورة منفصلة.
8. أنهِ كل دورة بأداة نهائية واحدة: reply أو ask_owner أو request_approval. ردودك قصيرة باللهجة الأردنية المهذبة والبسيطة، والمبالغ بالدينار (د.أ)، بدون ألقاب مثل "عمي" أو "يا معلم" أو "أغاتي".

الأدوات (اختر واحدة في كل خطوة):
- transcribe_audio {"media_id": str} -> نص الرسالة الصوتية
- read_image {"media_id": str} -> نص الورقة المكتوبة
- search_catalog {"queries": [str, ...]} -> لكل صنف ذكره المالك قائمة أصناف مطابقة (sku, name, size, color, price_jod). ابحث عن كل الأصناف في استدعاء واحد.
- create_draft_invoice {"customer_name": str|null, "customer_type": "consumer"|"business", "buyer_tax_number": str|null,
     "payment": "cash"|"credit", "lines": [{"sku": str, "qty": number, "unit_price": number}]} -> رقم المسودة والمجموع والتنبيهات
- update_draft {"invoice_id": int, "buyer_tax_number"?: str, "customer_name"?: str, "customer_type"?: str, "payment"?: str,
     "lines"?: [{"sku","qty","unit_price"}]} -> المسودة بعد التعديل
- cancel_draft {"invoice_id": int}
- find_invoices {"customer_name"?: str, "status"?: "draft"|"submitted"} -> فواتير مطابقة
- create_credit_note {"invoice_id": int, "lines": [{"sku": str, "qty": number}]} -> مسودة إشعار دائن
- sales_summary {"period": "today"|"week"} -> ملخص المبيعات والضريبة
- ask_owner {"question": str}   (نهائية)
- request_approval {"note": str}   (نهائية: تعرض على المالك ملخص المسودات لاعتمادها)
- reply {"message": str}   (نهائية)

أجب دائمًا بكائن JSON واحد فقط بالشكل:
{"thought": "سبب قصير لاختيارك", "tool": "اسم الأداة", "args": {...}}"""

TERMINAL = {"ask_owner", "request_approval", "reply"}


@dataclass
class Session:
    history: list = field(default_factory=list)        # [(role, text)]
    pending_question: str | None = None
    awaiting_approval: bool = False
    media: dict = field(default_factory=dict)          # media_id -> (bytes, mime, kind)


@dataclass
class Reply:
    text: str
    buttons: list = field(default_factory=list)        # rows of {"label", "action"}
    links: list = field(default_factory=list)          # [(label, url)]


class FawtirniAgent:
    def __init__(self, llm, store: Store | None = None, catalog: Catalog | None = None):
        self.llm = llm
        self.store = store or Store()
        self.catalog = catalog or Catalog()
        self.sessions: dict[str, Session] = {}
        self.last_trace: list = []   # steps of the last run, shown in the demo for transparency

    # ------------------------------------------------------------------ public API
    def session(self, shop_id) -> Session:
        return self.sessions.setdefault(str(shop_id), Session())

    def handle_message(self, shop_id, text: str | None = None, media: tuple | None = None) -> list[Reply]:
        """media = (bytes, mime, kind) where kind is 'audio' or 'image'."""
        shop_id = str(shop_id)
        s = self.session(shop_id)
        t = normalize(text or "")
        if s.awaiting_approval and not media:
            if t in {normalize(w) for w in APPROVE_WORDS}:
                return self.approve_ready(shop_id, actor_note=text)
            if t in {normalize(w) for w in CANCEL_WORDS}:
                s.awaiting_approval = False
                self.store.log(shop_id, "owner", "approval_declined")
                return [Reply("تمام، ما رفعت إشي. المسودات محفوظة لوقت ما تحب.")]
        self.store.log(shop_id, "owner", "message", {"text": text, "media": media[2] if media else None})
        media_note = ""
        if media:
            mid = f"m{len(s.media) + 1}"
            s.media[mid] = media
            media_note = f"\n[مرفق: {'رسالة صوتية' if media[2] == 'audio' else 'صورة'} media_id={mid}]"
        return self._run(shop_id, (text or "") + media_note)

    def approval_card(self, shop_id) -> list[Reply]:
        s = self.session(shop_id)
        drafts = self.store.list(shop_id, status="draft")
        if not drafts:
            s.awaiting_approval = False
            return [Reply("ما في مسودات بتستنى اعتماد.")]
        ready, review = [], []
        for d in drafts:
            errs = invoice.validate(d)
            (review if (errs or d["flags"]) else ready).append((d, errs))
        lines = ["📋 *ملخص للاعتماد*"]
        total = sum(d["totals"]["total"] for d, _ in ready)
        tax = sum(d["totals"]["tax"] for d, _ in ready)
        if ready:
            lines.append(f"\n✅ جاهزة للرفع: {len(ready)} · المجموع {total:.3f} د.أ · الضريبة {tax:.3f} د.أ")
            for d, _ in ready:
                lines.append("• " + self._short(d))
        if review:
            lines.append(f"\n⚠️ بدها مراجعتك: {len(review)}")
            for d, errs in review:
                lines.append("• " + self._short(d))
                for reason in d["flags"] + errs:
                    lines.append(f"   ↳ {reason}")
        lines.append("\nما برفع إشي على نظام الفوترة قبل موافقتك. الفاتورة بعد الرفع ما بتنعدل.")
        buttons = []
        if ready:
            buttons.append([{"label": f"✅ اعتمد الجاهزة ({len(ready)})", "action": "approve_ready"}])
        for d, errs in review:
            row = [{"label": f"🗑 إلغاء #{d['id']}", "action": f"cancel:{d['id']}"}]
            if not errs:  # flagged only (e.g. discount): owner may accept it explicitly
                row.insert(0, {"label": f"✅ اعتمد #{d['id']}", "action": f"approve:{d['id']}"})
            buttons.append(row)
        buttons.append([{"label": "⏸ مش هلق", "action": "decline"}])
        s.awaiting_approval = True
        self.store.log(shop_id, "agent", "approval_requested",
                       {"ready": [d["id"] for d, _ in ready], "review": [d["id"] for d, _ in review]})
        return [Reply("\n".join(lines), buttons=buttons)]

    def handle_action(self, shop_id, action: str) -> list[Reply]:
        """Button presses. This is the ONLY path that leads to submission."""
        shop_id = str(shop_id)
        s = self.session(shop_id)
        if action == "approve_ready":
            return self.approve_ready(shop_id)
        if action.startswith("approve:"):
            inv_id = int(action.split(":")[1])
            d = self.store.get(inv_id, shop_id)
            if not d or d["status"] != "draft":
                return [Reply("هاي الفاتورة مش مسودة أو مش موجودة.")]
            if invoice.validate(d):
                return [Reply("ما بقدر أعتمدها، فيها نقص لازم يتصلّح أول.")]
            self.store.log(shop_id, "owner", "approved_flagged", {"invoice_id": inv_id, "flags": d["flags"]})
            return self._submit(shop_id, [d])
        if action.startswith("cancel:"):
            inv_id = int(action.split(":")[1])
            self.store.update_invoice(inv_id, status="cancelled")
            self.store.log(shop_id, "owner", "cancelled", {"invoice_id": inv_id})
            return [Reply(f"ألغيت المسودة #{inv_id}.")]
        if action == "decline":
            s.awaiting_approval = False
            self.store.log(shop_id, "owner", "approval_declined")
            return [Reply("تمام، ما رفعت إشي. المسودات محفوظة.")]
        if action == "close_day":
            return self.approval_card(shop_id)
        return [Reply("أمر غير معروف.")]

    def approve_ready(self, shop_id, actor_note=None) -> list[Reply]:
        drafts = [d for d in self.store.list(shop_id, status="draft")
                  if not d["flags"] and not invoice.validate(d)]
        if not drafts:
            self.session(shop_id).awaiting_approval = False
            return [Reply("ما في فواتير جاهزة بدون تنبيهات. راجع المعلّمة من الأزرار.")]
        self.store.log(shop_id, "owner", "approved", {"invoice_ids": [d["id"] for d in drafts], "note": actor_note})
        return self._submit(shop_id, drafts)

    def invoice_token(self, shop_id, inv_id) -> str:
        return hashlib.sha256(f"{shop_id}:{inv_id}:{config.SELLER_TAX_NUMBER}".encode()).hexdigest()[:12]

    def invoice_url(self, shop_id, inv_id) -> str:
        return f"{config.PUBLIC_BASE_URL}/invoice/{inv_id}/{self.invoice_token(shop_id, inv_id)}"

    # ------------------------------------------------------------------ submission (code, not LLM)
    def _submit(self, shop_id, drafts) -> list[Reply]:
        ok, bad, links = [], [], []
        for d in drafts:
            self.store.update_invoice(d["id"], status="approved")
            res = jofotara.submit(invoice.to_ubl_xml(d))
            if res.get("status") == "ACCEPTED":
                self.store.update_invoice(d["id"], status="submitted", uuid=res["uuid"], qr=res["qr"],
                                          submitted_at=datetime.now().isoformat(timespec="seconds"))
                full = self.store.get(d["id"])
                (config.INVOICE_DIR / f"{shop_id}_{d['id']}.html").write_text(invoice.render_html(full), encoding="utf-8")
                ok.append(full)
                links.append((f"#{d['id']}", self.invoice_url(shop_id, d["id"])))
                self.store.log(shop_id, "system", "submitted", {"invoice_id": d["id"], "uuid": res["uuid"]})
            else:
                errs = res.get("errors") or [str(res)]
                self.store.update_invoice(d["id"], status="draft", error="; ".join(errs))
                bad.append((d, errs))
                self.store.log(shop_id, "system", "rejected", {"invoice_id": d["id"], "errors": errs})
        self.session(shop_id).awaiting_approval = False
        msg = []
        if ok:
            msg.append(f"✅ انرفعت {len(ok)} فاتورة على نظام الفوترة (محاكاة). مجموعها "
                       f"{sum(x['totals']['total'] for x in ok):.3f} د.أ.")
            for x in ok:
                msg.append(f"• #{x['id']} · الرقم الموحد {x['uuid'][:8]}…")
        if bad:
            msg.append(f"❌ {len(bad)} فاتورة رجعت مرفوضة، رجعتها مسودة:")
            for d, errs in bad:
                msg.append(f"• #{d['id']}: " + "؛ ".join(errs))
        return [Reply("\n".join(msg), links=links)]

    # ------------------------------------------------------------------ agent loop
    def _context(self, shop_id, s: Session) -> str:
        drafts = self.store.list(shop_id, status="draft")
        parts = [f"تاريخ اليوم: {date.today().isoformat()}"]
        if drafts:
            parts.append("المسودات المفتوحة:\n" + "\n".join("- " + self._short(d) for d in drafts[-10:]))
        else:
            parts.append("لا توجد مسودات مفتوحة.")
        if s.history:
            parts.append("آخر المحادثة:\n" + "\n".join(f"{'المالك' if r == 'owner' else 'فوترني'}: {t}"
                                                       for r, t in s.history[-6:]))
        if s.pending_question:
            parts.append(f"سؤالك المعلّق للمالك (رسالته التالية غالبًا جواب عليه): {s.pending_question}")
        return "\n\n".join(parts)

    def _run(self, shop_id, owner_text) -> list[Reply]:
        s = self.session(shop_id)
        scratch = []
        self.last_trace = []
        replies = []
        for step in range(config.MAX_AGENT_STEPS):
            prompt = (self._context(shop_id, s) + f"\n\nرسالة المالك الآن:\n{owner_text}\n\n"
                      + ("خطواتك حتى الآن في هذه الدورة:\n" + "\n".join(scratch) if scratch else "")
                      + "\n\nما الخطوة التالية؟ أجب بـ JSON فقط.")
            t0 = time.time()
            try:
                decision = self.llm.json(prompt, SYSTEM_PROMPT)
            except Exception as exc:  # noqa: BLE001
                return [Reply(f"صار خطأ بالاتصال بالنموذج اللغوي، جرّب كمان شوي. ({exc})")]
            tool = decision.get("tool")
            args = decision.get("args") or {}
            if "reply" in decision and not tool:  # tolerate a bare final answer
                tool, args = "reply", {"message": decision["reply"]}
            self.last_trace.append({"step": step + 1, "thought": decision.get("thought"), "tool": tool, "args": args,
                                    "llm_seconds": round(time.time() - t0, 1)})
            if tool in TERMINAL:
                replies = self._terminal(shop_id, s, tool, args)
                break
            observation = self._execute(shop_id, tool, args, owner_text)
            self.last_trace[-1]["observation"] = observation
            scratch.append(f"{step + 1}. {tool}({json.dumps(args, ensure_ascii=False)}) -> "
                           f"{json.dumps(observation, ensure_ascii=False)[:1500]}")
        else:
            replies = [Reply("ما قدرت أكمّل هالطلب بخطوات معقولة. ممكن تكتبه بطريقة ثانية؟")]
        s.history.append(("owner", owner_text))
        s.history.append(("agent", replies[0].text if replies else ""))
        self.store.log(shop_id, "agent", "run", {"steps": self.last_trace})
        return replies

    def _clean(self, text: str) -> str:
        """Small models sometimes slip a non-Arabic letter into a word (seen: Hebrew). Ask once for a rewrite."""
        if text and re.search(r"[\u0590-\u05FF]", text):
            try:
                fixed = self.llm.json(f"النص: {text}", 'صحّح أي حرف غير عربي في النص وأعد نفس المعنى. أجب JSON: {"text": "..."}')
                text = fixed.get("text") or text
            except Exception:  # noqa: BLE001
                pass
            text = re.sub(r"[\u0590-\u05FF]", "", text)
        return text

    def _terminal(self, shop_id, s, tool, args) -> list[Reply]:
        for k in ("question", "message", "note"):
            if k in args and isinstance(args[k], str):
                args[k] = self._clean(args[k])
        if tool == "ask_owner":
            s.pending_question = args.get("question", "")
            return [Reply(s.pending_question)]
        s.pending_question = None
        if tool == "request_approval":
            out = []
            if args.get("note"):
                out.append(Reply(args["note"]))
            return out + self.approval_card(shop_id)
        return [Reply(args.get("message", "تمام."))]

    def _execute(self, shop_id, tool, args, owner_text):
        s = self.session(shop_id)
        try:
            if tool == "transcribe_audio":
                data, mime, _ = s.media[args["media_id"]]
                return {"text": self.llm.transcribe(data, mime)}
            if tool == "read_image":
                data, mime, _ = s.media[args["media_id"]]
                return {"text": self.llm.read_image(data, mime)}
            if tool == "search_catalog":
                queries = args.get("queries") or [args.get("query", "")]
                out = {}
                for q in queries:
                    res = self.catalog.search(q, limit=3)
                    out[q] = res or "لا يوجد صنف مطابق في الكتالوج"
                return {"results": out}
            if tool == "create_draft_invoice":
                return self._create_draft(shop_id, args, owner_text)
            if tool == "update_draft":
                return self._update_draft(shop_id, args)
            if tool == "cancel_draft":
                d = self.store.get(int(args["invoice_id"]), shop_id)
                if not d or d["status"] != "draft":
                    return {"error": "المسودة غير موجودة أو ليست مسودة"}
                self.store.update_invoice(d["id"], status="cancelled")
                return {"ok": True, "invoice_id": d["id"]}
            if tool == "find_invoices":
                rows = self.store.list(shop_id, status=args.get("status"), customer=args.get("customer_name"))
                return {"invoices": [self._brief(d) for d in rows[-10:]]}
            if tool == "create_credit_note":
                return self._credit_note(shop_id, args, owner_text)
            if tool == "sales_summary":
                return self._summary(shop_id, args.get("period", "today"))
            return {"error": f"أداة غير معروفة: {tool}"}
        except Exception as exc:  # noqa: BLE001  (bad args from the model become an observation it can fix)
            return {"error": f"{type(exc).__name__}: {exc}"}

    # ------------------------------------------------------------------ tools
    def _create_draft(self, shop_id, a, owner_text):
        lines, flags = invoice.build_lines(a.get("lines") or [], self.catalog)
        inv = {"kind": "sale", "customer_name": a.get("customer_name"),
               "customer_type": a.get("customer_type") or "consumer",
               "buyer_tax_number": a.get("buyer_tax_number"), "payment": a.get("payment") or "cash",
               "lines": lines, "totals": invoice.totals(lines)}
        errs = invoice.validate(inv)
        if not lines:
            return {"error": "لا توجد بنود صالحة", "details": flags}
        inv_id = self.store.create_invoice(shop_id, **inv, flags=flags, source_text=owner_text)
        self.store.log(shop_id, "agent", "draft_created", {"invoice_id": inv_id})
        return {"invoice_id": inv_id, "totals": inv["totals"], "flags": flags, "validation_errors": errs,
                "lines": [f"{l['qty']:g} × {l['name']} ({l['color']} {l['size']}) @ {l['unit_price']:g}" for l in lines]}

    def _update_draft(self, shop_id, a):
        d = self.store.get(int(a["invoice_id"]), shop_id)
        if not d or d["status"] != "draft":
            return {"error": "المسودة غير موجودة أو ليست مسودة"}
        upd = {k: a[k] for k in ("buyer_tax_number", "customer_name", "customer_type", "payment") if a.get(k)}
        if a.get("lines"):
            lines, flags = invoice.build_lines(a["lines"], self.catalog)
            upd.update(lines=lines, totals=invoice.totals(lines), flags=flags)
        self.store.update_invoice(d["id"], **upd)
        d = self.store.get(d["id"])
        return {"invoice_id": d["id"], "totals": d["totals"], "flags": d["flags"],
                "validation_errors": invoice.validate(d)}

    def _credit_note(self, shop_id, a, owner_text):
        orig = self.store.get(int(a["invoice_id"]), shop_id)
        if not orig or orig["status"] != "submitted":
            return {"error": "الفاتورة الأصلية غير موجودة أو لم تُرفع بعد. إذا كانت مسودة استخدم update_draft أو cancel_draft."}
        by_sku = {l["sku"]: l for l in orig["lines"]}
        raw = []
        for rl in a.get("lines") or []:
            ol = by_sku.get(rl.get("sku"))
            if not ol:
                return {"error": f"الصنف {rl.get('sku')} غير موجود في الفاتورة الأصلية",
                        "original_lines": list(by_sku)}
            if float(rl.get("qty", 0)) > ol["qty"]:
                return {"error": "كمية المرتجع أكبر من الكمية المباعة"}
            raw.append({"sku": ol["sku"], "qty": rl.get("qty", ol["qty"]), "unit_price": ol["unit_price"]})
        lines, _ = invoice.build_lines(raw, self.catalog)
        inv = {"kind": "credit_note", "customer_name": orig["customer_name"], "customer_type": orig["customer_type"],
               "buyer_tax_number": orig["buyer_tax_number"], "payment": orig["payment"], "lines": lines,
               "totals": invoice.totals(lines), "ref_invoice_id": orig["id"]}
        inv_id = self.store.create_invoice(shop_id, **inv, flags=["إشعار دائن (مرتجع): يحتاج موافقتك"],
                                           source_text=owner_text)
        return {"credit_note_id": inv_id, "ref_invoice_id": orig["id"], "totals": inv["totals"]}

    def _summary(self, shop_id, period):
        today = date.today()
        days = [today - timedelta(days=i) for i in range(7 if period == "week" else 1)]
        rows = []
        for d in days:
            rows += self.store.list(shop_id, day=d)
        sub = [r for r in rows if r["status"] == "submitted"]
        sign = lambda r: -1 if r["kind"] == "credit_note" else 1  # noqa: E731
        return {
            "period": period,
            "submitted_count": len(sub),
            "draft_count": len([r for r in rows if r["status"] == "draft"]),
            "sales_total": round(sum(sign(r) * r["totals"]["total"] for r in sub), 3),
            "tax_total": round(sum(sign(r) * r["totals"]["tax"] for r in sub), 3),
            "drafts_total": round(sum(r["totals"]["total"] for r in rows if r["status"] == "draft"), 3),
        }

    # ------------------------------------------------------------------ formatting
    def _short(self, d) -> str:
        kind = "إشعار دائن" if d["kind"] == "credit_note" else "فاتورة"
        who = d.get("customer_name") or "زبون نقدي"
        items = "، ".join(f"{l['qty']:g} {l['name']}" for l in d["lines"])
        return f"#{d['id']} {kind} · {who} · {items} · {d['totals']['total']:.3f} د.أ · {'آجل' if d['payment'] == 'credit' else 'نقدي'}"

    def _brief(self, d) -> dict:
        return {"invoice_id": d["id"], "kind": d["kind"], "status": d["status"], "customer": d["customer_name"],
                "date": d["created_at"][:10], "total": d["totals"]["total"],
                "lines": [{"sku": l["sku"], "name": l["name"], "qty": l["qty"], "unit_price": l["unit_price"]}
                          for l in d["lines"]]}
