import json
import sys
from pathlib import Path

from orchestrator import build, pipeline, runner
from orchestrator.adapters.mock import mock_adapters
from orchestrator.state.machine import S
from orchestrator.state.store import Store
from tests.test_build import CLEAR, ISSUES, REPRO_TEST, repo  # noqa: F401  (repo is a fixture)

GOOD = "def add(a, b):\n    return a + b\n"
REC = {"behaviour": "add returns the sum", "assumptions": [{"claim": "ints only", "evidence": "calc.py:1"}],
       "preserve": ["add keeps its name and signature (calc.py:1)"], "checks": ["tests/test_add.py"], "plan": "fix add"}


def fake(review_verdicts=("PASS",), fixes=(GOOD,)):
    calls = {"plan": [], "review": 0, "build": 0}
    verdicts, fix_list = list(review_verdicts), list(fixes)

    def run(wt, prompt, *, tools, model="sonnet", **kw):
        wt = Path(wt)
        if "regression test" in prompt:
            (wt / "tests" / "test_add.py").write_text(REPRO_TEST)
            return {"out": {"status": "reproduced", "test_args": "tests/test_add.py"}, "text": "", "cost": 0.5}
        if "You are planning" in prompt:
            assert "Edit" not in tools
            calls["plan"].append(prompt)
            return {"out": dict(REC, behaviour=f"v{len(calls['plan'])}"), "text": "", "cost": 0.5}
        if "You check a plan" in prompt:
            assert "Edit" not in tools and json.loads((wt / ".sdlc" / "B-1" / "plan.json").read_text())["plan"]
            calls["review"] += 1
            v = verdicts.pop(0)
            return {"out": {"verdict": v, "issues": ["checks miss the negative case"] if v == "REVISE" else []},
                    "text": "", "cost": 0.5}
        calls["build"] += 1
        (wt / "calc.py").write_text(fix_list.pop(0) if fix_list else GOOD)
        return {"out": {"status": "done", "summary": "add adds"}, "text": "", "cost": 0.5}
    run.calls = calls
    return run


def ctx(repo, agent, review=None, **kw):
    kw.setdefault("single_review", False)
    return pipeline.Ctx(Store(repo.parent / "p.db"), mock_adapters(ISSUES), repo, CLEAR, agent=agent,
                        test_cmd=f"{sys.executable} -m pytest -q -p no:cacheprovider", routed=False,
                        review=review or (lambda *a: (True, [], 0.1)), plan_review=True, **kw)


def test_revise_gets_one_revision_then_builds(repo):
    a = fake(review_verdicts=("REVISE",))
    c = ctx(repo, a)
    pipeline.ticket_ready(c, "B-1")
    assert build.drive(c, "B-1").state == S.GATE_B_EVAL  # no hard stop after the revision
    assert len(a.calls["plan"]) == 2 and a.calls["review"] == 1
    assert "checks miss the negative case" in a.calls["plan"][1]
    md = (repo / ".sdlc" / "B-1" / "plan.md").read_text()
    assert "## Keep" in md and "add keeps its name" in md and "v2" in md
    logged = [json.loads(l) for l in (repo / ".sdlc" / "B-1" / "plan_review.jsonl").read_text().splitlines()]
    assert logged[0]["verdict"] == "REVISE"


def test_keep_list_reaches_the_code_reviewer(repo):
    seen = []
    c = ctx(repo, fake(), review=lambda goal, files, diff, tail: seen.append(diff) or (True, [], 0.0), single_review=True)
    pipeline.ticket_ready(c, "B-1")
    build.drive(c, "B-1")
    assert seen and "KEEP" in seen[0] and "add keeps its name" in seen[0] and "TICKET:" in seen[0]


def test_single_review_reject_gets_one_repair(repo):
    a = fake(fixes=("def add(a, b):\n    return 5\n", GOOD))
    verdicts = [(False, ["special-cases the test"], 0.1), (True, [], 0.1)]
    c = ctx(repo, a, review=lambda *x: verdicts.pop(0), single_review=True)
    pipeline.ticket_ready(c, "B-1")
    assert build.drive(c, "B-1").state == S.GATE_B_EVAL and a.calls["build"] == 2


def test_ticket_build_cap_across_drives(repo):
    c = ctx(repo, fake(), review=lambda *x: (False, ["no"], 0.0), single_review=True)
    pipeline.ticket_ready(c, "B-1")
    for _ in range(4):
        build.drive(c, "B-1")
    assert c.agent.calls["build"] == 2 * build.MAX_BUILDS  # two attempts per build, then the cap holds
    sp = json.loads((repo / ".sdlc" / "B-1" / "spend.json").read_text())
    assert sp["builds"] == build.MAX_BUILDS and sp["usd"] > 0
    assert "Build stopped: ticket cap" in c.adapters["jira"].posts[-1][2]


def test_spend_cap_stops_a_build(repo, monkeypatch):
    monkeypatch.setattr(build, "SPEND_CAP", 1.0)  # repro 0.5 + plan 0.5 + review 0.5 spend it before any build
    a = fake()
    c = ctx(repo, a)
    pipeline.ticket_ready(c, "B-1")
    t = build.drive(c, "B-1")
    assert t.state == S.BUILDING and a.calls["build"] == 0
    assert "cap" in c.adapters["jira"].posts[-1][2]


def test_single_build_may_change_older_tests_in_the_repro_file(repo):
    """Only the repro commit's own lines are locked, as in the routed build."""
    def run(wt, prompt, *, tools, model="sonnet", **kw):
        wt, f = Path(wt), Path(wt) / "tests" / "test_other.py"
        if "regression test" in prompt:  # the repro goes into an existing test file
            f.write_text(f.read_text() + "\n\n" + REPRO_TEST)
            return {"out": {"status": "reproduced", "test_args": "tests/test_other.py"}, "text": "", "cost": 0.0}
        if "You are planning" in prompt:
            return {"out": REC, "text": "", "cost": 0.0}
        if "You check a plan" in prompt:
            return {"out": {"verdict": "PASS", "issues": []}, "text": "", "cost": 0.0}
        (wt / "calc.py").write_text(GOOD)
        f.write_text(f.read_text().replace("assert True", "assert 1"))  # an older test's line changes
        return {"out": {"status": "done"}, "text": "", "cost": 0.0}
    c = ctx(repo, run)
    pipeline.ticket_ready(c, "B-1")
    assert build.drive(c, "B-1").state == S.GATE_B_EVAL


def test_single_build_may_not_change_the_repro_test(repo):
    def run(wt, prompt, *, tools, model="sonnet", **kw):
        wt, f = Path(wt), Path(wt) / "tests" / "test_add.py"
        if "regression test" in prompt:
            f.write_text(REPRO_TEST)
            return {"out": {"status": "reproduced", "test_args": "tests/test_add.py"}, "text": "", "cost": 0.0}
        if "You are planning" in prompt:
            return {"out": REC, "text": "", "cost": 0.0}
        if "You check a plan" in prompt:
            return {"out": {"verdict": "PASS", "issues": []}, "text": "", "cost": 0.0}
        (wt / "calc.py").write_text(GOOD)
        f.write_text(REPRO_TEST.replace("== 5", "== add(2, 3)"))
        return {"out": {"status": "done"}, "text": "", "cost": 0.0}
    c = ctx(repo, run)
    pipeline.ticket_ready(c, "B-1")
    assert build.drive(c, "B-1").state == S.BUILDING
    assert "repro test changed" in c.adapters["jira"].posts[-1][2]


def _repro_editor(test_after):
    """The repro checks a wrong value (6); the builder fixes add and corrects the check to test_after."""
    def run(wt, prompt, *, tools, model="sonnet", **kw):
        wt, f = Path(wt), Path(wt) / "tests" / "test_add.py"
        if "regression test" in prompt:
            f.write_text(REPRO_TEST.replace("== 5", "in (6,)"))
            return {"out": {"status": "reproduced", "test_args": "tests/test_add.py"}, "text": "", "cost": 0.0}
        if "You are planning" in prompt:
            return {"out": REC, "text": "", "cost": 0.0}
        if "You check a plan" in prompt:
            return {"out": {"verdict": "PASS", "issues": []}, "text": "", "cost": 0.0}
        assert "may correct that check" in prompt
        (wt / "calc.py").write_text(GOOD)
        f.write_text(test_after)
        return {"out": {"status": "done"}, "text": "", "cost": 0.0}
    return run


def test_reviewed_build_may_correct_a_wrong_repro_check(repo):
    """fresh50 openlibrary 43f9e7e: the repro read a key that does not exist; the fix was right but could not pass it."""
    seen = []
    c = ctx(repo, _repro_editor(REPRO_TEST), review=lambda g, f, ctx_, tail: seen.append(ctx_) or (True, [], 0.0),
            single_review=True)
    pipeline.ticket_ready(c, "B-1")
    assert build.drive(c, "B-1").state == S.GATE_B_EVAL
    assert "edits the committed repro test" in seen[-1] and "ORIGINAL" not in seen[-1]


def test_repro_edit_that_passes_on_unfixed_code_is_rejected(repo):
    c = ctx(repo, _repro_editor(REPRO_TEST.replace("== 5", "== add(2, 3)")), single_review=True)
    pipeline.ticket_ready(c, "B-1")
    assert build.drive(c, "B-1").state == S.BUILDING
    assert "repro test changed" in c.adapters["jira"].posts[-1][2]


def test_usage_limit_stops_the_run(monkeypatch, tmp_path):
    import subprocess as sp
    import pytest
    out = json.dumps({"is_error": True, "result": "Claude AI usage limit reached|1765000000", "api_error_status": 429})
    class P:
        pid, returncode = 1, 1
        def communicate(self, *a, **k):
            return out, ""
    monkeypatch.setattr(sp, "Popen", lambda *a, **k: P())
    with pytest.raises(runner.UsageLimit):
        runner.run_agent(tmp_path, "x", tools=["Read"], model="haiku")


def test_blocked_reply_with_a_passing_fix_goes_to_review(repo):
    """The checks and the reviewer decide, not the builder's own 'blocked'."""
    a = fake()
    def run(wt, prompt, **kw):
        r = a(wt, prompt, **kw)
        return {**r, "out": {"status": "blocked", "why": "repro test not found"}} if r["out"].get("status") == "done" else r
    seen = []
    c = ctx(repo, run, review=lambda goal, files, diff, tail: seen.append(diff) or (True, [], 0.0), single_review=True)
    pipeline.ticket_ready(c, "B-1")
    assert build.drive(c, "B-1").state == S.GATE_B_EVAL
    assert "replied blocked: repro test not found" in seen[0]


def test_repair_keeps_the_rejected_change(repo):
    seen = []
    a = fake(fixes=("def add(a, b):\n    return a + b  # v1\n",))
    def run(wt, prompt, **kw):
        if "still in the worktree" in prompt:
            seen.append((Path(wt) / "calc.py").read_text())
        return a(wt, prompt, **kw)
    verdicts = [(False, ["needs a docstring"], 0.1), (True, [], 0.1)]
    c = ctx(repo, run, review=lambda *x: verdicts.pop(0), single_review=True)
    pipeline.ticket_ready(c, "B-1")
    assert build.drive(c, "B-1").state == S.GATE_B_EVAL
    assert seen and "# v1" in seen[0]


def _helpers(repo):
    import subprocess
    (repo / "helpers.py").write_text("def old_name():\n    return 1\n")
    (repo / "tests" / "test_helpers.py").write_text("from helpers import old_name\n\n\ndef test_it():\n    assert old_name() == 1\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "helpers"], cwd=repo, check=True)


def _builder(helpers, test):
    a = fake()
    def run(wt, prompt, **kw):
        r = a(wt, prompt, **kw)
        if r["out"].get("status") == "done":
            (Path(wt) / "helpers.py").write_text(helpers)
            (Path(wt) / "tests" / "test_helpers.py").write_text(test)
        return r
    return run


def test_rename_without_alias_that_old_tests_use_is_rejected(repo):
    """pair3 f0341c0: a rename with no alias, and the old test's import rewritten to fit."""
    _helpers(repo)
    # the ticket names add (calc.add); the change renames add_old to add with no alias
    (repo / "helpers.py").write_text("def add_old():\n    return 1\n")
    (repo / "tests" / "test_helpers.py").write_text("from helpers import add_old\n\n\ndef test_it():\n    assert add_old() == 1\n")
    import subprocess
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "rename base"], cwd=repo, check=True)
    run = _builder("def add():\n    return 1\n", "from helpers import add\n\n\ndef test_it():\n    assert add() == 1\n")
    c = ctx(repo, run, review=lambda *a: (True, [], 0.0), single_review=True, old_test_rules=True)
    pipeline.ticket_ready(c, "B-1")
    assert build.drive(c, "B-1").state == S.BUILDING
    assert "removes add_old" in c.adapters["jira"].posts[-1][2]


def test_original_tests_that_break_are_named_to_the_reviewer(repo):
    _helpers(repo)
    run = _builder("def old_name():\n    return 2\n", "from helpers import old_name\n\n\ndef test_it():\n    assert old_name() == 2\n")
    seen = []
    c = ctx(repo, run, review=lambda goal, files, diff, tail: seen.append(diff) or (True, [], 0.0), single_review=True)
    pipeline.ticket_ready(c, "B-1")
    assert build.drive(c, "B-1").state == S.GATE_B_EVAL
    assert "ORIGINAL (unedited) version of tests/test_helpers.py fails" in seen[0]
    # the agent's edited test is what gets committed, not the original put back for the check
    assert "== 2" in (runner.worktree_path(repo, "B-1") / "tests" / "test_helpers.py").read_text()
    assert json.loads((repo / ".sdlc" / "B-1" / "gate_b.json").read_text())["decision"] == "auto_ship"


def test_gate_b_shadow_flags_removed_public_names():
    from orchestrator.gates.gate_b import removed_names
    d = ("diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n-def old(x):\n+def new(x):\n-def kept():\n+def kept(y):\n"
         "-def _private():\n-class Gone:\n+Gone = Other\n"
         "diff --git a/tests/test_m.py b/tests/test_m.py\n-def test_x():\n")
    assert removed_names(d) == ["m.py: old"]


def test_planner_fork_question_waits_then_plans_with_the_answer(repo):
    asked = []
    def run(wt, prompt, *, tools, **kw):
        wt = Path(wt)
        if "regression test" in prompt:
            (wt / "tests" / "test_add.py").write_text(REPRO_TEST)
            return {"out": {"status": "reproduced", "test_args": "tests/test_add.py"}, "text": "", "cost": 0.0}
        if "You are planning" in prompt:
            asked.append("forks" in prompt)
            q = [{"text": "Keep the old name?", "options": ["yes", "no"], "default": "yes"}] * 5 if "forks" in prompt else []
            return {"out": {"plan": "fix add", "questions": q}, "text": "", "cost": 0.0}
        (wt / "calc.py").write_text(GOOD)
        return {"out": {"status": "done"}, "text": "", "cost": 0.0}
    c = ctx(repo, run, plan_questions=True)  # off by default since the oracle re-run
    c.plan_review = False
    pipeline.ticket_ready(c, "B-1")
    t = build.drive(c, "B-1")
    assert t.state == S.WAITING_FOR_HUMAN and t.rounds == 1
    assert len(json.loads((repo / ".sdlc" / "B-1" / "plan_questions.json").read_text())) == build.PLAN_QUESTIONS
    pipeline.reply(c, next(iter(t.threads.values())), "1. yes\n2. yes\n3. yes")
    assert build.drive(c, "B-1").state == S.GATE_B_EVAL
    assert asked == [True, False]  # one batch per ticket: the second plan may not ask again



def test_trace_rules_reach_the_builder_and_the_reviewer_and_every_review_is_logged(repo):
    a, prompts, seen = fake(fixes=("def add(a, b):\n    return 5\n", GOOD)), [], []
    def agent(wt, prompt, **kw):
        prompts.append(prompt)
        return a(wt, prompt, **kw)
    verdicts = [(False, ["special-cases the test"], 0.1), (True, [], 0.1)]
    c = ctx(repo, agent, review=lambda g, f, diff, t: seen.append(diff) or verdicts.pop(0), single_review=True, trace_rules=True)
    pipeline.ticket_ready(c, "B-1")
    assert build.drive(c, "B-1").state == S.GATE_B_EVAL
    assert any("re-export" in p for p in prompts) and "observed run output" in seen[0]
    log = [json.loads(l) for l in (repo / ".sdlc" / "B-1" / "reviews.jsonl").read_text().splitlines()]
    assert [(r["attempt"], r["pass"]) for r in log] == [(1, False), (2, True)]
    tries = [json.loads(l) for l in (repo / ".sdlc" / "B-1" / "attempts.jsonl").read_text().splitlines()]
    assert [(r["attempt"], bool(r["problems"])) for r in tries] == [(1, True), (2, False)]
