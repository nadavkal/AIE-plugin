"""Paired Gate A run on Ambig-SWE: the same instances, once with the underspecified text, once with the full issue.

A good gate asks on the underspecified arm, passes the full arm without asking, and reaches READY after
one round of answers. Repro-first is OFF here (no SWE-bench Docker checkout in this slice).

Usage: python -m bench.ambig_swe --n 8
"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from orchestrator.adapters.mock import mock_adapters
from orchestrator.clarify import router
from orchestrator.gates import gate_a, judge
from orchestrator.llm import ask_json
from orchestrator.state.machine import S, Ticket, fire

HERE = Path(__file__).parent

HUMAN = """You are the reporter of a software issue. The full original issue is below. Answer the \
engineer's questions using only what the issue says or clearly implies. If the issue does not settle a \
question, answer "no preference, use the recommended default". Reply with JSON only: {"answers": ["..."]}, \
one answer per question, in order."""


def run_arm(row, arm):
    text = row[arm]
    t = Ticket(f"{row['instance_id']}:{arm}")
    adapters = mock_adapters()
    cost, rounds = 0.0, []
    fire(t, "hydrate")
    fire(t, "intent_drafted")
    answers = None
    for _ in range(2):  # first look, then at most one look after answers
        scan, c = judge.scan(text, "bug", answers)
        cost += c
        verdict, reasons, qs = gate_a.decide("bug", scan, require_repro=False)
        rounds.append({"verdict": verdict, "reasons": reasons, "questions": qs})
        if verdict == "ready" or answers is not None:
            break
        fire(t, "ambiguous")
        threads = router.ask(t.key, qs, adapters)
        reply, c = ask_json(HUMAN, f"ISSUE:\n{row['full']}\n\nQUESTIONS:\n{router.render(qs)}")
        cost += c
        answers = "\n".join(f"Q: {q['text']}\nA: {a}" for q, a in zip(qs, reply.get("answers", [])))
        for ch, th in threads.items():
            router.record_answer(t.key, ch, th, answers, adapters)
        fire(t, "reply")  # -> HYDRATING with the answers
        fire(t, "intent_drafted")
    fire(t, rounds[-1]["verdict"])
    return {"instance_id": row["instance_id"], "arm": arm, "asked": rounds[0]["verdict"] == "ambiguous",
            "final_state": t.state.value, "rounds": rounds, "cost_usd": round(cost, 4),
            "posts": {ch: len(a.posts) for ch, a in adapters.items()}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    rows = [json.loads(line) for line in (HERE / "data" / "sample.jsonl").read_text().splitlines()][args.offset: args.offset + args.n]
    jobs = [(r, arm) for r in rows for arm in ("underspecified", "full")]
    with ThreadPoolExecutor(args.workers) as ex:
        results = list(ex.map(lambda j: run_arm(*j), jobs))

    out = HERE / "results" / f"ambig_swe_{datetime.now(timezone.utc):%Y%m%dT%H%M%S}.jsonl"
    out.parent.mkdir(exist_ok=True)
    out.write_text("".join(json.dumps(r) + "\n" for r in results))

    n = len(rows)
    for arm in ("underspecified", "full"):
        rs = [r for r in results if r["arm"] == arm]
        asked = sum(r["asked"] for r in rs)
        ready = sum(r["final_state"] == S.READY_FOR_PLAN for r in rs)
        resumed = sum(r["asked"] and r["final_state"] == S.READY_FOR_PLAN for r in rs)
        print(f"{arm:15} asked {asked}/{n}  ready at end {ready}/{n}  ready after answers {resumed}/{asked}")
    print(f"cost ${sum(r['cost_usd'] for r in results):.2f}  details: {out}")


if __name__ == "__main__":
    main()
