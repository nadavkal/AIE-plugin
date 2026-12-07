"""Live end-to-end run on a generated repo with one known bug: real judge, real agent, host tests.
Our own throwaway code, so running its tests on the host is fine. Exit 0 only if the ticket reaches
GATE_B_EVAL with a repro that failed at base and passes after the fix.

Usage: python -m bench.synthetic [--single] [--arm routed|routed+plan|single+plan]   (default: routed build)
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from orchestrator import build, pipeline, runner
from orchestrator.adapters.mock import mock_adapters
from orchestrator.state.machine import S
from orchestrator.state.store import Store

SLUG = '''import re


def slugify(title: str) -> str:
    """Lowercase, words joined by single hyphens, no leading or trailing hyphen."""
    return re.sub(r"[^a-z0-9]", "-", title.lower())
'''
TESTS = '''from textkit import slugify


def test_simple():
    assert slugify("hello") == "hello"
'''
ISSUE = {"summary": "slugify leaves repeated and trailing hyphens",
         "description": "slugify('Hello  World!') returns 'hello--world-'. Expected 'hello-world': runs of "
                        "non-alphanumeric characters become one hyphen, and there is no leading or trailing hyphen.",
         "type": "Bug", "priority": "Medium", "reporter": "pm"}


def make_repo(root: Path) -> Path:
    r = root / "textkit-repo"
    (r / "tests").mkdir(parents=True)
    (r / "textkit.py").write_text(SLUG)
    (r / "conftest.py").write_text("")
    (r / "tests" / "test_textkit.py").write_text(TESTS)
    (r / "CLAUDE.md").write_text("Small text helpers. Tests: pytest.\n")
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"],
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"]):
        subprocess.run(cmd, cwd=r, check=True)
    return r


def routing_summary(repo, key):
    log = Path(repo, ".sdlc", key, "routing.jsonl")
    if not log.exists():
        return "routing: single agent (no task log)"
    rows = [json.loads(l) for l in log.read_text().splitlines()]
    return "routing:\n" + "\n".join(f"  {r['task']:4} {r['model']:14} try {r['attempt']} {r['result']:12} {(r['why'] or '')[:90]}" for r in rows)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        repo = make_repo(Path(tmp))
        from bench.swe_pro import ARMS
        arm = ARMS[sys.argv[sys.argv.index("--arm") + 1]] if "--arm" in sys.argv else {"routed": "--single" not in sys.argv}
        c = pipeline.Ctx(Store(), mock_adapters({"TXT-1": ISSUE}), repo,
                         test_cmd=f"{sys.executable} -m pytest -q -p no:cacheprovider", budget_usd=1.5, **arm)
        t = pipeline.ticket_ready(c, "TXT-1")
        print("after Gate A:", t.state.value)
        t = build.drive(c, "TXT-1")
        for _, _, text in c.adapters["jira"].posts:
            print("jira:", text[:200])
        sd = repo / ".sdlc" / "TXT-1"
        status = {n: json.loads((sd / n).read_text())["status"] for n in ("repro.json", "verify.json") if (sd / n).exists()}
        diff = runner.git(repo, "diff", "--stat", f"main..{runner.branch('TXT-1')}", check=False)
        print("final:", t.state.value, "| records:", status, f"| agent cost ${sum(c.costs):.2f}")
        print(diff)
        print(routing_summary(repo, "TXT-1"))
        for n in ("plan_review.jsonl", "spend.json"):
            if (sd / n).exists():
                print(n + ":", (sd / n).read_text()[:600])
        ok = t.state == S.GATE_B_EVAL and status == {"repro.json": "failing", "verify.json": "passing"}
        runner.remove_worktree(repo, "TXT-1")
    sys.exit(0 if ok else "FAIL: synthetic bug did not reach GATE_B_EVAL with a verified fix")


if __name__ == "__main__":
    main()
