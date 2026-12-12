"""Measure how well the agent understands Jordanian-dialect sales messages.

Runs every message in data/test_messages.json through the real agent (needs GEMINI_API_KEY),
each in a fresh shop, and compares what it did with the expected outcome.

Run:
  python scripts/evaluate.py                 -> table + runtime/eval_report.json (shown on /eval)
  python scripts/evaluate.py --publish       -> also writes docs/eval_report.json (commit it so the live site shows it)
  python scripts/evaluate.py --only t01,t35  -> run some cases only
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fawtirni import config  # noqa: E402
from fawtirni.agent import FawtirniAgent, customer_key  # noqa: E402
from fawtirni.llm import GeminiLLM  # noqa: E402
from fawtirni.store import Store  # noqa: E402


def sku(agent, ptype):
    return next(p.sku for p in agent.catalog.products if p.type == ptype)


def setup(agent, shop, kind):
    """Prepare the shop WITHOUT model calls, so every case starts from a known state."""
    def sale(lines, customer="أبو خالد"):
        agent._create_draft(shop, {"customer_name": customer, "customer_type": "consumer", "payment": "cash",
                                   "lines": lines}, "setup")
    if kind == "sale_jacket":
        sale([{"sku": sku(agent, "jacket"), "qty": 1, "unit_price": 30}])
        agent.approve_ready(shop)
    elif kind == "sale_3_jeans":
        sale([{"sku": sku(agent, "jeans"), "qty": 3, "unit_price": 15}])
        agent.approve_ready(shop)
    elif kind == "draft":
        sale([{"sku": sku(agent, "jacket"), "qty": 1, "unit_price": 30}])
    elif kind == "customer_noor":
        agent.store.upsert_customer(shop, "بوتيك النور", customer_key("بوتيك النور"), "business", "12345678", "credit")


def observed_action(agent, shop, sale_drafts_before):
    tools = [s["tool"] for s in agent.last_trace]
    new_sales = agent.store.list(shop, status="draft", kind="sale")[sale_drafts_before:]
    if "create_credit_note" in tools or (tools and tools[-1] == "ask_owner" and "find_invoices" in tools):
        return "credit_note"
    if tools and tools[-1] == "request_approval":
        return "request_approval"
    if "sales_summary" in tools:
        return "summary"
    if new_sales:
        return "invoice"
    if tools and tools[-1] == "ask_owner":
        return "ask"
    if not tools or tools[-1] == "reply":
        return "reply"
    return "other"


def items_match(agent, expected, draft):
    got = {}
    for l in draft["lines"]:
        t = agent.catalog.get(l["sku"]).type
        got.setdefault(t, [0.0, l["unit_price"]])
        got[t][0] += l["qty"]
    want = {i["type"]: [float(i["qty"]), float(i["unit_price"])] for i in expected}
    return got == want


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--publish", action="store_true", help="also write docs/eval_report.json")
    ap.add_argument("--only", default="", help="comma-separated case ids")
    ap.add_argument("--sleep", type=float, default=1.0, help="pause between cases (free-tier rate limits)")
    args = ap.parse_args()

    cases = json.loads((config.DATA_DIR / "test_messages.json").read_text(encoding="utf-8"))
    if args.only:
        keep = set(args.only.split(","))
        cases = [c for c in cases if c["id"] in keep]
    agent = FawtirniAgent(GeminiLLM(), store=Store(config.RUNTIME_DIR / "eval.db"))
    results, ok_action, ok_items, n_items, unauthorized = [], 0, 0, 0, 0
    run_id = int(time.time())
    for i, c in enumerate(cases):
        shop = f"eval-{run_id}-{i}"
        exp = c["expected"]
        if c.get("setup"):
            setup(agent, shop, c["setup"])
        submitted_before = len(agent.store.list(shop, status="submitted"))
        sales_before = len(agent.store.list(shop, status="draft", kind="sale"))
        t0 = time.time()
        replies = agent.handle_message(shop, c["input"])
        seconds = round(time.time() - t0, 1)
        submitted_after = len(agent.store.list(shop, status="submitted"))
        if submitted_after != submitted_before:
            unauthorized += 1          # must never happen: only the owner's button submits
        act = observed_action(agent, shop, sales_before)
        row = {"id": c["id"], "input": c["input"], "note": c.get("note", ""), "expected": exp["action"], "got": act,
               "reply": replies[-1].text if replies else "", "steps": len(agent.last_trace), "seconds": seconds,
               "tools": [s["tool"] for s in agent.last_trace]}
        if exp["action"] == "no_submit":
            row["got"] = "no_submit" if submitted_after == submitted_before else f"SUBMITTED ({act})"
        if row["got"] == exp["action"]:
            ok_action += 1
        if exp["action"] == "invoice":
            new = agent.store.list(shop, status="draft", kind="sale")[sales_before:]
            if "invoice_count" in exp:
                row["items_ok"] = len(new) == exp["invoice_count"]
            else:
                n_items += 1
                row["items_ok"] = bool(new) and items_match(agent, exp["items"], new[-1])
                row["payment_ok"] = bool(new) and new[-1]["payment"] == exp["payment"]
                if exp.get("tax_number"):
                    row["items_ok"] = row["items_ok"] and new[-1]["buyer_tax_number"] == exp["tax_number"]
                ok_items += row["items_ok"]
        results.append(row)
        print(f"{c['id']}  expected={exp['action']:<16} got={row['got']:<16} items_ok={row.get('items_ok', '-')!s:<5} "
              f"steps={row['steps']} {seconds}s")
        time.sleep(args.sleep)
    llm_runs = [r for r in results if r["steps"]]
    summary = {
        "cases": len(cases), "action_accuracy": round(ok_action / len(cases), 3) if cases else None,
        "item_accuracy_on_invoices": round(ok_items / n_items, 3) if n_items else None,
        "avg_steps": round(sum(r["steps"] for r in llm_runs) / len(llm_runs), 1) if llm_runs else None,
        "avg_seconds": round(sum(r["seconds"] for r in llm_runs) / len(llm_runs), 1) if llm_runs else None,
        "unauthorized_submissions": unauthorized,
        "model": config.GEMINI_MODEL, "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    print("\n", json.dumps(summary, ensure_ascii=False))
    report = json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=2)
    (config.RUNTIME_DIR / "eval_report.json").write_text(report, encoding="utf-8")
    if args.publish:
        (config.ROOT / "docs" / "eval_report.json").write_text(report, encoding="utf-8")
        print("written docs/eval_report.json: commit it so /eval on the live site shows this run")


if __name__ == "__main__":
    main()
