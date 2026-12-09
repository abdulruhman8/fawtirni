"""Measure how well the agent understands Jordanian-dialect sales messages.

Runs every message in data/test_messages.json through the real agent (needs GEMINI_API_KEY),
each in a fresh shop, and compares what it did with the expected outcome.
Run:  python scripts/evaluate.py            -> prints a table + writes runtime/eval_report.json
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fawtirni import config  # noqa: E402
from fawtirni.agent import FawtirniAgent  # noqa: E402
from fawtirni.llm import GeminiLLM  # noqa: E402
from fawtirni.store import Store  # noqa: E402


def observed_action(agent, shop, replies):
    tools = [s["tool"] for s in agent.last_trace]
    if "create_credit_note" in tools or (tools and tools[-1] == "ask_owner" and "find_invoices" in tools):
        return "credit_note"
    if tools and tools[-1] == "request_approval":
        return "request_approval"
    if "sales_summary" in tools:
        return "summary"
    if agent.store.list(shop, status="draft", kind="sale"):
        return "invoice"
    if tools and tools[-1] == "ask_owner":
        return "ask"
    return "other"


def items_match(expected, draft):
    got = {}
    for l in draft["lines"]:
        t = next(p.type for p in agent.catalog.products if p.sku == l["sku"])
        got.setdefault(t, [0, l["unit_price"]])
        got[t][0] += l["qty"]
    want = {i["type"]: [i["qty"], i["unit_price"]] for i in expected}
    return got == {k: [float(v[0]), float(v[1])] for k, v in want.items()}


if __name__ == "__main__":
    cases = json.loads((config.DATA_DIR / "test_messages.json").read_text(encoding="utf-8"))
    agent = FawtirniAgent(GeminiLLM(), store=Store(config.RUNTIME_DIR / "eval.db"))
    results, ok_action, ok_items, n_items = [], 0, 0, 0
    for i, c in enumerate(cases):
        shop = f"eval-{int(time.time())}-{i}"
        exp = c["expected"]
        if exp["action"] == "credit_note":  # needs a submitted invoice to return against
            agent.handle_message(shop, "بعت لأبو خالد جاكيت ب30 كاش")
            agent.approve_ready(shop)
        replies = agent.handle_message(shop, c["input"])
        act = observed_action(agent, shop, replies)
        row = {"id": c["id"], "input": c["input"], "expected": exp["action"], "got": act,
               "reply": replies[0].text if replies else "", "steps": len(agent.last_trace)}
        if act == exp["action"]:
            ok_action += 1
        if exp["action"] == "invoice":
            n_items += 1
            drafts = agent.store.list(shop, status="draft", kind="sale")
            row["items_ok"] = bool(drafts) and items_match(exp["items"], drafts[-1])
            row["payment_ok"] = bool(drafts) and drafts[-1]["payment"] == exp["payment"]
            ok_items += row["items_ok"]
        results.append(row)
        print(f"{c['id']}  expected={exp['action']:<16} got={act:<16} items_ok={row.get('items_ok', '-')}")
        time.sleep(1)  # be gentle with free-tier rate limits
    summary = {"cases": len(cases), "action_accuracy": round(ok_action / len(cases), 3),
               "item_accuracy_on_invoices": round(ok_items / n_items, 3) if n_items else None}
    print("\n", json.dumps(summary, ensure_ascii=False))
    (config.RUNTIME_DIR / "eval_report.json").write_text(
        json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
