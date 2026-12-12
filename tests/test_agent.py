"""Offline tests: the agent loop runs with a scripted LLM, so no API key is needed."""
import pytest

from fawtirni.agent import FawtirniAgent
from fawtirni.catalog import Catalog
from fawtirni.llm import ScriptedLLM
from fawtirni.store import Store

SHOP = "test-shop"


@pytest.fixture(autouse=True)
def fresh_mock_registry():
    from fawtirni import jofotara
    jofotara._seen_ids.clear()   # each test uses a new database, so invoice numbers restart at 1


@pytest.fixture
def make_agent(tmp_path):
    def _make(steps, **kw):
        return FawtirniAgent(ScriptedLLM(steps, **kw), store=Store(tmp_path / "t.db"), catalog=Catalog())
    return _make


def sku_of(type_key):
    return next(p.sku for p in Catalog().products if p.type == type_key)


def draft_steps(lines, **extra):
    args = {"customer_name": "أبو خالد", "customer_type": "consumer", "buyer_tax_number": None,
            "payment": "cash", "lines": lines}
    args.update(extra)
    return [
        {"thought": "ابحث", "tool": "search_catalog",
         "args": {"queries": [Catalog().get(l["sku"]).name for l in lines]}},
        {"thought": "أنشئ", "tool": "create_draft_invoice", "args": args},
        {"thought": "خلص", "tool": "reply", "args": {"message": "جهزت المسودة."}},
    ]


def test_draft_then_owner_approval_submits(make_agent):
    lines = [{"sku": sku_of("jeans"), "qty": 3, "unit_price": 15}, {"sku": sku_of("jacket"), "qty": 1, "unit_price": 30}]
    agent = make_agent(draft_steps(lines) + [{"tool": "request_approval", "args": {"note": ""}}])
    r = agent.handle_message(SHOP, "بعت لأبو خالد 3 بناطيل جينز كل واحد بـ 15 ليرة وجاكيت بـ 30، دفع كاش")
    assert "المسودة" in r[0].text
    drafts = agent.store.list(SHOP, status="draft")
    assert len(drafts) == 1 and drafts[0]["totals"]["total"] == 75.0
    # nothing is submitted before approval
    assert agent.store.list(SHOP, status="submitted") == []
    card = agent.handle_message(SHOP, "سكّر اليوم")
    assert any(b["action"] == "approve_ready" for row in card[-1].buttons for b in row)
    done = agent.handle_action(SHOP, "approve_ready")
    assert "انرفعت 1" in done[0].text
    sub = agent.store.list(SHOP, status="submitted")
    assert len(sub) == 1 and sub[0]["uuid"] and sub[0]["qr"]


def test_llm_cannot_submit_without_owner(make_agent):
    # even if the model invents a "submit" tool, it does not exist
    agent = make_agent([{"tool": "submit_invoice", "args": {"invoice_id": 1}},
                        {"tool": "reply", "args": {"message": "تم"}}])
    agent.handle_message(SHOP, "ارفع الفواتير")
    assert agent.store.list(SHOP, status="submitted") == []
    assert "error" in agent.last_trace[0]["observation"]


def test_price_difference_is_flagged_and_needs_explicit_approval(make_agent):
    lines = [{"sku": sku_of("coat"), "qty": 1, "unit_price": 40}]  # catalog says 45
    agent = make_agent(draft_steps(lines))
    agent.handle_message(SHOP, "بعت معطف ب40 بدل 45")
    d = agent.store.list(SHOP, status="draft")[0]
    assert d["flags"], "discount must be flagged"
    # approve-all skips flagged drafts
    r = agent.approve_ready(SHOP)
    assert "ما في فواتير جاهزة" in r[0].text
    r = agent.handle_action(SHOP, f"approve:{d['id']}")
    assert "انرفعت 1" in r[0].text


def test_business_invoice_requires_tax_number(make_agent):
    lines = [{"sku": sku_of("blouse"), "qty": 10, "unit_price": 9}]
    agent = make_agent(draft_steps(lines, customer_name="بوتيك النور", customer_type="business", payment="credit"))
    agent.handle_message(SHOP, "حط على حساب بوتيك النور 10 بلايز ب9")
    d = agent.store.list(SHOP, status="draft")[0]
    card = agent.approval_card(SHOP)[0]
    assert "الرقم الضريبي للمشتري" in card.text
    # no approve button for an invoice with validation errors, only cancel
    actions = [b["action"] for row in card.buttons for b in row]
    assert f"approve:{d['id']}" not in actions and f"cancel:{d['id']}" in actions


def test_ask_owner_keeps_pending_question(make_agent):
    agent = make_agent([{"tool": "ask_owner", "args": {"question": "قديش قميص بعت؟ وبأي سعر؟"}}])
    r = agent.handle_message(SHOP, "بعت شوية قمصان الصبح")
    assert "قديش" in r[0].text
    assert agent.session(SHOP).pending_question


def test_voice_note_goes_through_transcription_tool(make_agent):
    lines = [{"sku": sku_of("dress"), "qty": 1, "unit_price": 25}]
    steps = [{"tool": "transcribe_audio", "args": {"media_id": "m1"}}] + draft_steps(lines)
    agent = make_agent(steps, transcript="وحدة اشترت فستان ب25 كاش")
    agent.handle_message(SHOP, None, media=(b"fake-ogg", "audio/ogg", "audio"))
    assert agent.last_trace[0]["observation"]["text"].startswith("وحدة")
    assert len(agent.store.list(SHOP, status="draft")) == 1


def test_credit_note_needs_submitted_original(make_agent):
    lines = [{"sku": sku_of("jacket"), "qty": 1, "unit_price": 30}]
    agent = make_agent(draft_steps(lines))
    agent.handle_message(SHOP, "بعت جاكيت ب30")
    inv = agent.store.list(SHOP, status="draft")[0]
    agent.approve_ready(SHOP)
    agent.llm.steps = [
        {"tool": "find_invoices", "args": {"customer_name": "أبو خالد", "status": "submitted"}},
        {"tool": "create_credit_note", "args": {"invoice_id": inv["id"], "lines": [{"sku": lines[0]["sku"], "qty": 1}]}},
        {"tool": "reply", "args": {"message": "جهزت إشعار دائن."}},
    ]
    agent.handle_message(SHOP, "أبو خالد رجّع الجاكيت")
    cn = agent.store.list(SHOP, kind="credit_note")
    assert len(cn) == 1 and cn[0]["ref_invoice_id"] == inv["id"] and cn[0]["status"] == "draft"
