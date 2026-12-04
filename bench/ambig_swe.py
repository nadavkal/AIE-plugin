"""Paired Gate A run on Ambig-SWE through the real pipeline: the same instances, once with the
underspecified text, once with the full issue.

A good gate asks on the underspecified arm, passes the full arm without asking, and reaches READY after
answers. The mock Jira holds only that arm's text; the full issue stays with the mock human.
Repro-first is OFF here (no SWE-bench Docker checkout yet).

Usage: python -m bench.ambig_swe --n 8 [--offset 0] [--check] [--useless]
"""
import argparse
import json
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from orchestrator import pipeline
from orchestrator.adapters.mock import mock_adapters
from orchestrator.gates import judge
from orchestrator.llm import ask_json
from orchestrator.state.machine import S
from orchestrator.state.store import Store

HERE = Path(__file__).parent

HUMAN = """You are the reporter of a software issue. The full original issue is below. Answer the \
engineer's questions using only what the issue says or clearly implies. If the issue does not settle a \
question, answer "no preference, use the recommended default". Reply with JSON only: {"answers": ["..."]}, \
one answer per question, in order."""


def answer(c, t, full_issue, useless=False):
    """Mock reporter answers every open thread of ticket t from the full issue. Returns (ticket, cost)."""
    cost = 0.0
    for channel, thread in list(t.threads.items()):
        asked = next(p[2] for p in c.adapters[channel].posts if p[1] == thread)
        if useless:
            text = "thanks, will check"
        else:
            reply, hc = ask_json(HUMAN, f"ISSUE:\n{full_issue}\n\nQUESTIONS:\n{asked}")
            cost += hc
            nums = [line.split(".", 1)[0] for line in asked.splitlines()]
            text = "\n".join(f"{n}. {a}" for n, a in zip(nums, reply.get("answers", [])))
        t = pipeline.reply(c, thread, text)
    return t, cost


def run_arm(idx, row, arm, useless=False):
    key = f"AMB-{idx}"  # neutral: the judge must not see the arm name or the SWE-bench id
    text = row[arm]
    cost = [0.0]

    def scan(intent, scale):
        out, c = judge.scan(intent, scale)
        cost[0] += c
        return out, c

    with tempfile.TemporaryDirectory() as repo:
        issue = {"summary": text.splitlines()[0][:120], "description": text, "type": "Bug"}
        c = pipeline.Ctx(Store(), mock_adapters({key: issue}), Path(repo), scan, require_repro=False)
        t = pipeline.ticket_ready(c, key)
        while t.state == S.WAITING_FOR_HUMAN:
            t, hc = answer(c, t, row["full"], useless)
            cost[0] += hc
        clar = Path(repo, ".sdlc", key, "clarifications.md")
        return {"instance_id": row["instance_id"], "arm": arm, "asked": t.rounds > 0, "rounds": t.rounds,
                "final_state": t.state.value, "cost_usd": round(cost[0], 4),
                "clarifications": clar.read_text() if clar.exists() else ""}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--check", action="store_true", help="exit 1 unless underspecified ask rate > full ask rate")
    ap.add_argument("--useless", action="store_true", help="control: every answer is 'thanks, will check'")
    args = ap.parse_args()
    rows = [json.loads(line) for line in (HERE / "data" / "sample.jsonl").read_text().splitlines()]
    rows = rows[args.offset: args.offset + args.n]
    arms = ("underspecified",) if args.useless else ("underspecified", "full")
    jobs = [(args.offset + i, r, arm) for i, r in enumerate(rows) for arm in arms]
    with ThreadPoolExecutor(args.workers) as ex:  # one Store per job: sqlite connections stay on their thread
        results = list(ex.map(lambda j: run_arm(*j, useless=args.useless), jobs))

    out = HERE / "results" / f"ambig_swe_{datetime.now(timezone.utc):%Y%m%dT%H%M%S}.jsonl"
    out.parent.mkdir(exist_ok=True)
    out.write_text("".join(json.dumps(r) + "\n" for r in results))

    n, asked = len(rows), {}
    for arm in arms:
        rs = [r for r in results if r["arm"] == arm]
        asked[arm] = sum(r["asked"] for r in rs)
        ready = sum(r["final_state"] == S.READY_FOR_PLAN for r in rs)
        capped = sum(r["final_state"] == S.NEEDS_CLARIFICATION for r in rs)
        print(f"{arm:15} asked {asked[arm]}/{n}  ready {ready}/{n}  needs-clarification {capped}/{n}")
    print(f"cost ${sum(r['cost_usd'] for r in results):.2f}  details: {out}")
    if args.check and not asked["underspecified"] > asked.get("full", 0):
        sys.exit("FAIL: gate does not ask more on underspecified tickets than on full ones")


if __name__ == "__main__":
    main()
