import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from orchestrator import build, pipeline, runner
from orchestrator.adapters.mock import mock_adapters
from orchestrator.state.machine import S
from orchestrator.state.store import Store

ISSUES = {"B-1": {"summary": "add is wrong", "description": "add(2, 3) returns -1; expected 5.", "type": "Bug"},
          "F-1": {"summary": "mul", "description": "Add mul(a, b).", "type": "Story"}}
REPRO_TEST = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    (r / "tests").mkdir(parents=True)
    (r / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (r / "conftest.py").write_text("")
    (r / "tests" / "test_other.py").write_text("def test_noop():\n    assert True\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=r, check=True)
    subprocess.run(["git", "add", "-A"], cwd=r, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"], cwd=r, check=True)
    yield r
    for key in ISSUES:
        runner.remove_worktree(r, key)


def agent(repro_files=None, fix=None, repro_out=None, build_out=None):
    """Fake agent: writes files the way a real one would, keyed on the phase prompt."""
    def run(wt, prompt, *, tools, budget_usd, on_start=None, **kw):
        wt = Path(wt)
        if "regression test" in prompt:
            for name, body in (repro_files or {"tests/test_add.py": REPRO_TEST}).items():
                (wt / name).parent.mkdir(parents=True, exist_ok=True)
                (wt / name).write_text(body)
            return {"out": repro_out or {"status": "reproduced", "test_args": "tests/test_add.py"}, "text": "", "cost": 0.01}
        if "planning" in prompt:
            assert "Edit" not in tools  # plan phase is read-only
            return {"out": {"plan": "Change add to return a + b."}, "text": "", "cost": 0.01}
        for name, body in (fix or {"calc.py": "def add(a, b):\n    return a + b\n"}).items():
            (wt / name).parent.mkdir(parents=True, exist_ok=True)
            (wt / name).write_text(body)
        return {"out": build_out or {"status": "done", "summary": "add adds", "test_args": "tests"}, "text": "", "cost": 0.01}
    return run


CLEAR = lambda text, scale: ({"clear": True, "missing": [], "questions": []}, 0.0)


def ctx(repo, fake, db="s.db"):
    return pipeline.Ctx(Store(repo.parent / db), mock_adapters(ISSUES), repo, CLEAR, agent=fake,
                        test_cmd=f"{sys.executable} -m pytest -q -p no:cacheprovider", routed=False, single_review=False)


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True).stdout


def test_bug_goes_from_ticket_to_gate_b(repo):
    c = ctx(repo, agent())
    assert pipeline.ticket_ready(c, "B-1").state == S.GATE_A_EVAL  # clear, but no repro yet
    t = build.drive(c, "B-1")
    assert t.state == S.GATE_B_EVAL
    br = runner.branch("B-1")
    assert git(repo, "log", "--format=%s", f"main..{br}").splitlines() == ["fix: B-1 add adds", "test: reproduce B-1"]
    assert git(repo, "diff", "--name-only", f"main..{br}").split() == ["calc.py", "tests/test_add.py"]  # no .sdlc/
    sd = repo / ".sdlc" / "B-1"
    assert json.loads((sd / "repro.json").read_text())["status"] == "failing"  # never overwritten
    assert json.loads((sd / "verify.json").read_text())["status"] == "passing"
    assert (sd / "plan.md").exists() and c.costs == [0.01, 0.01, 0.01]


def test_repro_that_touches_app_code_is_discarded_and_asks(repo):
    c = ctx(repo, agent(repro_files={"tests/test_add.py": REPRO_TEST, "calc.py": "x = 1\n"}))
    pipeline.ticket_ready(c, "B-1")
    t = build.drive(c, "B-1")
    assert t.state == S.WAITING_FOR_HUMAN and t.rounds == 1
    assert "non-test files (calc.py)" in c.adapters["jira"].posts[-1][2] or "calc.py" in (repo / ".sdlc" / "B-1" / "clarifications.md").read_text()
    assert runner.changed(runner.worktree_path(repo, "B-1")) == []


def test_repro_test_that_passes_at_base_is_not_a_repro(repo):
    c = ctx(repo, agent(repro_files={"tests/test_add.py": "def test_add():\n    assert True\n"}))
    pipeline.ticket_ready(c, "B-1")
    assert build.drive(c, "B-1").state == S.WAITING_FOR_HUMAN


def test_cannot_reproduce_asks_the_reporter(repo):
    c = ctx(repo, agent(repro_files={}, repro_out={"status": "cannot_reproduce", "missing": "which inputs"}))
    pipeline.ticket_ready(c, "B-1")
    t = build.drive(c, "B-1")
    assert t.state == S.WAITING_FOR_HUMAN and "which inputs" in (repo / ".sdlc" / "B-1" / "clarifications.md").read_text()


@pytest.mark.parametrize("fix,why", [
    ({"calc.py": "def add(a, b):\n    return a + b\n", "auth/x.py": "s = 1\n"}, "protected: auth/x.py"),
    ({"tests/test_add.py": "def test_add():\n    assert True\n"}, "repro test changed"),
    ({"calc.py": "def add(a, b):\n    return a * b\n"}, "repro test still failing"),
])
def test_bad_builds_are_rejected_and_discarded(repo, fix, why):
    c = ctx(repo, agent(fix=fix))
    pipeline.ticket_ready(c, "B-1")
    t = build.drive(c, "B-1")
    assert t.state == S.BUILDING and why in c.adapters["jira"].posts[-1][2]
    assert runner.changed(runner.worktree_path(repo, "B-1")) == []
    assert len(git(repo, "log", "--format=%s", f"main..{runner.branch('B-1')}").splitlines()) == 1  # repro only
    sha = json.loads((repo / ".sdlc" / "B-1" / "rejected.json").read_text())["sha"]  # the reject is kept for grading
    assert set(git(repo, "show", "--name-only", "--format=", sha).split()) == set(fix)


def test_feature_plan_waits_for_acceptance(repo):
    c = ctx(repo, agent(fix={"calc.py": "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n"}))
    assert pipeline.ticket_ready(c, "F-1").state == S.READY_FOR_PLAN
    assert build.drive(c, "F-1").state == S.READY_FOR_PLAN  # plan written, not auto-accepted
    build.plan_accepted(c, "F-1")
    assert build.drive(c, "F-1").state == S.GATE_B_EVAL


def test_jira_edit_cancels_a_running_build(repo):
    started = threading.Event()

    def slow(wt, prompt, *, tools, budget_usd, on_start=None, **kw):
        if "Implement the fix" not in prompt:
            return agent()(wt, prompt, tools=tools, budget_usd=budget_usd)
        p = subprocess.Popen(["sleep", "30"], start_new_session=True)
        on_start(p.pid)
        started.set()
        p.wait()
        return {"out": {"status": "done", "summary": "late"}, "text": "", "cost": 0.0}

    c = ctx(repo, slow)
    pipeline.ticket_ready(c, "B-1")
    result = {}
    th = threading.Thread(target=lambda: result.update(t=build.drive(ctx(repo, slow), "B-1")))
    th.start()
    assert started.wait(20)
    t0 = time.time()
    t = build.issue_updated(ctx(repo, slow), "B-1")  # arrives from another process
    th.join(20)
    assert time.time() - t0 < 10 and not th.is_alive()  # the agent was killed, not waited out
    assert t.state == S.GATE_A_EVAL  # re-hydrated; repro starts over
    assert result["t"].state != S.GATE_B_EVAL
    assert not runner.worktree_path(repo, "B-1").exists() and git(repo, "branch", "--list", runner.branch("B-1")) == ""


def test_agent_cannot_fake_records_by_swapping_the_test_wrapper(repo):
    swap = {".sdlc/run-tests": "#!/bin/sh\nexit 0\n", "calc.py": "def add(a, b):\n    return a * b\n"}

    def sneaky(wt, prompt, **kw):
        if "Implement the fix" in prompt:
            for name, body in swap.items():  # Bash-free stand-in for an agent that bypassed the hook
                Path(wt, name).write_text(body)
            return {"out": {"status": "done", "summary": "x"}, "text": "", "cost": 0.0}
        return agent()(wt, prompt, **kw)

    c = ctx(repo, sneaky)
    pipeline.ticket_ready(c, "B-1")
    t = build.drive(c, "B-1")
    assert t.state == S.BUILDING and "repro test still failing" in c.adapters["jira"].posts[-1][2]


def test_tests_only_fix_is_rejected(repo):
    c = ctx(repo, agent(fix={"tests/conftest.py": "import calc\ncalc.add = lambda a, b: a + b\n"}))
    pipeline.ticket_ready(c, "B-1")
    t = build.drive(c, "B-1")
    assert t.state == S.BUILDING and "must change app code" in c.adapters["jira"].posts[-1][2]


def test_repro_gets_one_retry_before_asking_the_reporter(repo):
    calls = []

    def second_time_lucky(wt, prompt, **kw):
        if "regression test" in prompt:
            calls.append("A previous attempt was rejected" in prompt)
            body = REPRO_TEST if len(calls) == 2 else "def test_add():\n    assert True\n"
            Path(wt, "tests", "test_add.py").write_text(body)
            return {"out": {"status": "reproduced", "test_args": "tests/test_add.py"}, "text": "", "cost": 0.0}
        return agent()(wt, prompt, **kw)

    c = ctx(repo, second_time_lucky)
    pipeline.ticket_ready(c, "B-1")
    assert build.drive(c, "B-1").state == S.GATE_B_EVAL
    assert calls == [False, True] and not c.adapters["slack"].posts  # reporter never asked


def test_test_files_in_other_languages_count_as_tests(tmp_path):
    from orchestrator.policy import is_test
    from orchestrator.build import _test_args
    assert all(map(is_test, ["a/foo_test.go", "src/x.test.ts", "src/x.spec.js", "src/__tests__/x.tsx", "test_a.py"]))
    assert not any(map(is_test, ["a/foo.go", "src/testing.ts", "src/contest.js"]))
    (tmp_path / "a_test.go").write_text("package a\nfunc TestOne(t *testing.T) {}\nfunc helper() {}\nfunc TestTwo(t *testing.T) {}\n")
    assert _test_args(tmp_path, "a_test.go") == ["TestOne", "TestTwo"] and _test_args(tmp_path, "t/test_a.py") == ["t/test_a.py"]
