import pytest
import json
import sys
from pathlib import Path

from orchestrator import build, models, pipeline, routed, runner
from orchestrator.adapters.mock import mock_adapters
from orchestrator.state.machine import S
from orchestrator.state.store import Store
from tests.test_build import CLEAR, ISSUES, REPRO_TEST, git, repo  # noqa: F401  (repo is a fixture)

GOOD = "def add(a, b):\n    return a + b\n"
WRONG = "def add(a, b):\n    return a * b\n"
TASK = {"id": "t1", "goal": "make add return the sum", "type": "edit-code", "tags": [], "files": ["calc.py"],
        "check": "tests/test_add.py"}


DS = "gw:openrouter/deepseek/deepseek-v4.1-flash-1017"  # a gateway first rung, so the gateway paths stay tested
LADDER = {"gateway": "http://127.0.0.1:20128", "ladder": [DS, "haiku", "sonnet", "opus"], "disabled": [],
          "claude_only_tags": ["security", "production", "money"], "reviewer": "opus",
          "task_types": {"add-test": DS, "edit-code": DS, "doc-update": DS, "rename-refactor": DS,
                         "new-module": "sonnet", "debug-failure": "sonnet"}}


@pytest.fixture(autouse=True)
def _ladder(monkeypatch):  # the tests pin their own ladder; the live routing.json may change
    monkeypatch.setattr(models, "config", lambda: LADDER)

def fake(worker, tasks=None):
    """Fake agent for every phase. worker(model, wt) does the task and returns its reply dict."""
    seen = []

    def run(wt, prompt, *, tools, model="sonnet", **kw):
        wt = Path(wt)
        if "regression test" in prompt:
            (wt / "tests" / "test_add.py").write_text(REPRO_TEST)
            return {"out": {"status": "reproduced", "test_args": "tests/test_add.py"}, "text": "", "cost": 0.0}
        if "You are planning" in prompt:
            return {"out": {"plan": "fix add"}, "text": "", "cost": 0.0}
        if "smallest atomic tasks" in prompt:
            assert "Edit" not in tools
            return {"out": {"tasks": tasks or [TASK]}, "text": "", "cost": 0.0}
        seen.append(model)
        return {"text": "", "cost": 0.0, **worker(model, wt)}
    run.seen = seen
    return run


def ctx(repo, agent, review=None):
    ok = review or (lambda *a: (True, [], 0.0))
    return pipeline.Ctx(Store(repo.parent / "r.db"), mock_adapters(ISSUES), repo, CLEAR, agent=agent,
                        test_cmd=f"{sys.executable} -m pytest -q -p no:cacheprovider", review=ok, routed=True)


def write(wt, name, body):
    (wt / name).parent.mkdir(parents=True, exist_ok=True)
    (wt / name).write_text(body)


def log(repo):
    return [json.loads(l) for l in (repo / ".sdlc" / "B-1" / "routing.jsonl").read_text().splitlines()]


def run_bug(c):
    pipeline.ticket_ready(c, "B-1")
    return build.drive(c, "B-1")


def test_cheapest_model_does_it(repo):
    def worker(model, wt):
        write(wt, "calc.py", GOOD)
        return {"out": {"status": "done"}}
    a = fake(worker)
    t = run_bug(ctx(repo, a))
    assert t.state == S.GATE_B_EVAL and a.seen == [DS]
    assert [(e["model"], e["result"]) for e in log(repo)] == [(DS, "pass")]
    assert git(repo, "log", "-1", "--format=%s", runner.branch("B-1")).startswith("task t1:")


def test_escalates_after_two_failures_per_rung(repo):
    def worker(model, wt):
        write(wt, "calc.py", GOOD if model == "haiku" else WRONG)
        return {"out": {"status": "done"}}
    a = fake(worker)
    assert run_bug(ctx(repo, a)).state == S.GATE_B_EVAL
    assert a.seen == [DS, DS, "haiku"]
    assert [e["result"] for e in log(repo)] == ["check_fail"] * 2 + ["pass"]


def test_unreachable_model_is_skipped_without_retry(repo):
    def worker(model, wt):
        if model == DS:
            return {"out": None, "routing_fail": True, "text": "API Error: 404 model_not_found"}
        write(wt, "calc.py", GOOD)
        return {"out": {"status": "done"}}
    a = fake(worker)
    assert run_bug(ctx(repo, a)).state == S.GATE_B_EVAL
    assert a.seen == [DS, "haiku"]


def test_out_of_scope_edit_is_discarded(repo):
    calls = []

    def worker(model, wt):
        calls.append(model)
        write(wt, "calc.py", GOOD)
        if len(calls) == 1:  # once only: the same extra file twice would re-split instead
            write(wt, "other.py", "x = 1\n")
        return {"out": {"status": "done"}}
    run_bug(ctx(repo, fake(worker)))
    assert [e["result"] for e in log(repo)] == ["scope", "pass"]
    assert "other.py" not in git(repo, "ls-tree", "-r", "--name-only", runner.branch("B-1")).split()


def test_review_fail_escalates_even_when_check_passes(repo):
    def worker(model, wt):
        write(wt, "calc.py", GOOD)
        return {"out": {"status": "done"}}
    calls = []

    def review_by_model(goal, files, diff, tail):
        calls.append(1)
        return (len(calls) >= 3, ["hard-codes 5"], 0.0)
    run_bug(ctx(repo, fake(worker), review_by_model))
    assert [e["result"] for e in log(repo)] == ["review_fail", "review_fail", "pass"]
    assert "hard-codes 5" in json.dumps(log(repo)[0])


def test_sensitive_task_never_goes_to_the_gateway(repo):
    def worker(model, wt):
        write(wt, "calc.py", GOOD)
        return {"out": {"status": "done"}}
    a = fake(worker, [{**TASK, "tags": ["money"]}])
    assert run_bug(ctx(repo, a)).state == S.GATE_B_EVAL
    assert a.seen == ["opus"]
    assert models.next_rung("haiku", ["money"]) == "sonnet" and models.next_rung("opus", ["money"]) is None


def test_bad_task_split_is_rejected(repo):
    a = fake(lambda m, wt: {"out": {"status": "done"}}, [{**TASK, "files": ["auth/login.py"]}])
    c = ctx(repo, a)
    t = run_bug(c)
    assert t.state == S.BUILDING and "protected path auth/login.py" in c.adapters["jira"].posts[-1][2]
    assert a.seen == []


def test_validate_catches_shell_in_checks_and_escapes():
    bad = [{**TASK, "check": "tests; rm -rf /"}, {**TASK, "id": "t2", "files": ["../x.py"]},
           {**TASK, "id": "t3", "files": [".sdlc/x"]}, {**TASK, "id": "t1"}]
    probs = " | ".join(routed.validate(bad, "/nonexistent"))
    for want in ("check must be plain", "outside the repo", "duplicate id"):
        assert want in probs
    assert routed.validate([TASK], "/nonexistent") == []


def test_every_rung_failing_rejects_the_build(repo):
    a = fake(lambda m, wt: (write(wt, "calc.py", WRONG), {"out": {"status": "done"}})[1])
    c = ctx(repo, a)
    t = run_bug(c)
    assert t.state == S.BUILDING and "failed on every model" in c.adapters["jira"].posts[-1][2]
    assert a.seen == [DS] * 2 + ["haiku"] * 2 + ["sonnet"] * 2 + ["opus"] * 2
    assert runner.changed(runner.worktree_path(repo, "B-1")) == []


def test_vacuous_check_triggers_one_resplit(repo):
    splits = []

    def run(wt, prompt, *, tools, model="sonnet", **kw):
        if "smallest atomic tasks" in prompt:
            splits.append("A previous split was rejected" in prompt)
            check = "tests/test_other.py" if len(splits) == 1 else "tests/test_add.py"  # first one already passes
            return {"out": {"tasks": [{**TASK, "check": check}]}, "text": "", "cost": 0.0}
        return fake(lambda m, w: (write(w, "calc.py", GOOD), {"out": {"status": "done"}})[1])(wt, prompt, tools=tools, model=model)

    assert run_bug(ctx(repo, run)).state == S.GATE_B_EVAL
    assert splits == [False, True]
    assert [e["result"] for e in log(repo)] == ["vacuous_check", "pass"]


def test_two_vacuous_splits_reject_the_build(repo):
    a = fake(lambda m, wt: {"out": {"status": "done"}}, [{**TASK, "check": "tests/test_other.py"}])
    c = ctx(repo, a)
    t = run_bug(c)
    assert t.state == S.BUILDING and "already passes before" in c.adapters["jira"].posts[-1][2] and a.seen == []


def test_add_test_task_is_exempt_from_fail_first(repo):
    t_add = {"id": "t1", "goal": "add a test", "type": "add-test", "tags": [], "files": ["tests/test_more.py"],
             "check": "tests/test_other.py"}  # passes before: allowed for add-test
    t_fix = {**TASK, "id": "t2"}

    a = fake(lambda m, wt: (write(wt, "tests/test_more.py", "def test_more():\n    assert 1\n") if not (wt / "tests/test_more.py").exists() else write(wt, "calc.py", GOOD), {"out": {"status": "done"}})[1],
             [t_add, t_fix])
    assert run_bug(ctx(repo, a)).state == S.GATE_B_EVAL
    assert [e["result"] for e in log(repo)] == ["pass", "pass"]


def test_check_on_a_test_file_the_task_creates_counts_as_failing_first(repo):
    new_file_task = {**TASK, "type": "new-module", "files": ["calc.py", "tests/test_new.py"], "check": "tests/test_new.py"}

    def worker(model, wt):
        write(wt, "calc.py", GOOD)
        write(wt, "tests/test_new.py", "from calc import add\n\n\ndef test_new():\n    assert add(1, 1) == 2\n")
        return {"out": {"status": "done"}}
    a = fake(worker, [new_file_task])
    assert run_bug(ctx(repo, a)).state == S.GATE_B_EVAL
    assert [e["result"] for e in log(repo)] == ["pass"]
    assert routed._creates_test_file(repo, "tests/test_nope.py::test_x") and not routed._creates_test_file(repo, "tests/test_other.py")


def test_strong_model_blocking_twice_replans_instead_of_climbing(repo):
    splits = []

    def run(wt, prompt, *, tools, model="sonnet", **kw):
        if "smallest atomic tasks" in prompt:
            splits.append("could not be done on its own" in prompt)
            first = {**TASK, "type": "new-module"}  # starts at sonnet
            return {"out": {"tasks": [first if len(splits) == 1 else TASK]}, "text": "", "cost": 0.0}
        if "Goal:" in prompt and len(splits) == 1:
            return {"out": {"status": "blocked", "why": "needs another task first"}, "text": "", "cost": 0.0}
        return fake(lambda m, w: (write(w, "calc.py", GOOD), {"out": {"status": "done"}})[1])(wt, prompt, tools=tools, model=model)

    assert run_bug(ctx(repo, run)).state == S.GATE_B_EVAL
    assert splits == [False, True]
    assert [e["result"] for e in log(repo)] == ["blocked", "blocked", "task_unworkable", "pass"]


def test_jira_edit_cancels_a_routed_build(repo):
    import subprocess
    import threading
    import time
    started = threading.Event()

    def slow(model, wt):
        p = subprocess.Popen(["sleep", "30"], start_new_session=True)
        slow.on_start(p.pid)
        started.set()
        p.wait()
        return {"out": {"status": "done"}}

    def agent(wt, prompt, *, tools, model="sonnet", on_start=None, **kw):
        slow.on_start = on_start or (lambda pid: None)
        return fake(slow)(wt, prompt, tools=tools, model=model)

    c = ctx(repo, agent)
    pipeline.ticket_ready(c, "B-1")
    result = {}
    th = threading.Thread(target=lambda: result.update(t=build.drive(ctx(repo, agent), "B-1")))
    th.start()
    assert started.wait(30)
    t0 = time.time()
    t = build.issue_updated(ctx(repo, agent), "B-1")
    th.join(30)
    assert time.time() - t0 < 15 and not th.is_alive()
    assert t.state == S.GATE_A_EVAL and result["t"].state != S.GATE_B_EVAL
    assert not runner.worktree_path(repo, "B-1").exists()


def test_last_json_ignores_braces_in_prose():
    from orchestrator.llm import last_json
    text = "A string starting with `{` parses to a dict, e.g. {'a': 1}.\n\n{\"status\": \"done\"}"
    assert last_json(text) == {"status": "done"}
    assert last_json('Fixed it.\n```json\n{"status": "blocked", "why": "x {y}"}\n```') == {"status": "blocked", "why": "x {y}"}
    assert last_json('```json\n{"verdict": "FAIL", "reasons": ["a {b"]}\n```\nThat is my review.') == {"verdict": "FAIL", "reasons": ["a {b"]}


def test_check_on_a_test_file_the_task_edits_is_not_vacuous(repo):
    edit_task = {**TASK, "files": ["calc.py", "tests/test_other.py"], "check": "tests/test_other.py"}  # passes before

    def worker(model, wt):
        write(wt, "calc.py", GOOD)
        write(wt, "tests/test_other.py", "from calc import add\n\n\ndef test_other():\n    assert add(2, 2) == 4\n")
        return {"out": {"status": "done"}}
    assert run_bug(ctx(repo, fake(worker, [edit_task]))).state == S.GATE_B_EVAL
    assert [e["result"] for e in log(repo)] == ["pass"]


def test_existing_test_edit_is_flagged_to_reviewer_and_jira(repo):
    edit_task = {**TASK, "files": ["calc.py", "tests/test_other.py"], "check": "tests/test_other.py"}
    seen = []

    def worker(model, wt):
        write(wt, "calc.py", GOOD)
        write(wt, "tests/test_other.py", "from calc import add\n\n\ndef test_other():\n    assert add(2, 2) == 4\n")
        return {"out": {"status": "done"}}

    def review(goal, files, diff, tail):
        seen.append("\n\nNOTE: this change edits or removes lines of existing tests in: tests/test_other.py" in diff)
        return True, [], 0.0
    c = ctx(repo, fake(worker, [edit_task]))
    c.review = review
    assert run_bug(c).state == S.GATE_B_EVAL
    assert seen == [True]
    assert "Existing tests changed (check before merge): tests/test_other.py" in c.adapters["jira"].posts[-1][2]


def test_new_test_file_is_not_flagged(repo):
    assert routed._edited_tests(repo, ["tests/test_brand_new.py"]) == []


def test_no_reply_is_not_a_refusal(repo):
    calls = []

    def worker(model, wt):
        calls.append(model)
        if len(calls) <= 2:
            return {"out": None, "text": "no reply: error_max_turns after 40 turns"}
        write(wt, "calc.py", GOOD)
        return {"out": {"status": "done"}}
    a = fake(worker, [TASK])
    assert run_bug(ctx(repo, a)).state == S.GATE_B_EVAL
    assert [e["result"] for e in log(repo)] == ["no_reply", "no_reply", "pass"]
    assert a.seen == [DS, "haiku", "sonnet"]  # no same-model retry after a run that did not finish


def test_timeout_moves_to_the_next_model(repo):
    def worker(model, wt):
        if model == DS:
            return {"out": None, "text": "timed out after 600s"}
        write(wt, "calc.py", GOOD)
        return {"out": {"status": "done"}}
    a = fake(worker, [TASK])
    assert run_bug(ctx(repo, a)).state == S.GATE_B_EVAL
    assert a.seen == [DS, "haiku"] and log(repo)[0]["result"] == "timeout"


def test_validate_strips_runner_prefix_from_check():
    tasks = [{**TASK, "check": "./.sdlc/run-tests tests/test_x.py::test_a"}]
    assert routed.validate(tasks, "/nonexistent") == []
    assert tasks[0]["check"] == "tests/test_x.py::test_a"


def test_same_extra_files_twice_resplits_instead_of_climbing(repo):
    calls = []

    def worker(model, wt):
        calls.append(model)
        write(wt, "calc.py", GOOD)
        if len(calls) <= 2:
            write(wt, "notes.py", "x = 1\n")
        return {"out": {"status": "done"}}
    a = fake(worker)
    assert run_bug(ctx(repo, a)).state == S.GATE_B_EVAL
    assert a.seen == [DS] * 3
    assert [e["result"] for e in log(repo)] == ["scope", "scope", "scope_repeat", "pass"]


def test_reviewer_sees_what_earlier_tasks_changed(repo):
    t2 = {**TASK, "id": "t2", "goal": "document add", "files": ["calc.py", "tests/test_t2.py"], "check": "tests/test_t2.py"}
    calls, diffs = [], []

    def worker(model, wt):
        calls.append(model)
        if len(calls) == 1:
            write(wt, "calc.py", GOOD)
        else:  # t1 already did calc.py's part: only the test is new
            write(wt, "tests/test_t2.py", "from calc import add\n\n\ndef test_t2():\n    assert add(1, 1) == 2\n")
        return {"out": {"status": "done"}}

    def review(goal, files, diff, tail):
        diffs.append(diff)
        return True, [], 0.0
    c = ctx(repo, fake(worker, [TASK, t2]))
    c.review = review
    assert run_bug(c).state == S.GATE_B_EVAL
    assert "EARLIER TASKS" not in diffs[0]
    assert "EARLIER TASKS OF THIS BUILD ALREADY CHANGED" in diffs[1] and "+    return a + b" in diffs[1]
    # the reviewer sees the ticket, to check exact values (qutebrowser 305e7c9: a new test expected '' where
    # the ticket said None, and passed review)
    intent = (repo / ".sdlc" / "B-1" / "intent.md").read_text()
    assert all(d.startswith("TICKET:\n" + intent[:200]) for d in diffs)


def test_new_test_in_the_repro_file_is_allowed_but_changing_the_repro_test_is_not(repo):
    calls = []

    def worker(model, wt):
        calls.append(model)
        write(wt, "calc.py", GOOD)
        body = (wt / "tests" / "test_add.py").read_text()
        if len(calls) == 1:  # rewrites the repro test
            write(wt, "tests/test_add.py", body.replace("assert", "assert True or"))
        else:  # only adds a test next to it
            write(wt, "tests/test_add.py", body + "\n\ndef test_more():\n    assert True\n")
        return {"out": {"status": "done"}}
    assert run_bug(ctx(repo, fake(worker))).state == S.GATE_B_EVAL
    assert [e["result"] for e in log(repo)] == ["scope", "pass"]


@pytest.mark.parametrize("status", ["done", "blocked"])  # agents often stop over the old failure anyway
def test_test_already_failing_before_the_build_does_not_block_the_task(repo, status):
    # a test broken on the untouched code (SWE-bench Pro openlibrary 6fdbbee: web.ctx.env missing) sits in the
    # check's file; every model tried to repair it and the reviewer rightly rejected that, 10 runs, build rejected
    write(repo, "tests/test_sum.py", "def test_env():\n    assert False, 'broken environment'\n")
    write(repo, "tests/test_other.py", "def test_ok():\n    pass\n")
    git(repo, "add", "-A"); git(repo, "commit", "-qm", "broken test")
    # the check also names a test that does not exist yet, in another file: run as given, pytest stops with
    # nothing run ("not found"), so the before-run must run whole files
    task = {**TASK, "files": ["calc.py", "tests/test_sum.py", "tests/test_other.py"],
            "check": "tests/test_sum.py tests/test_other.py::test_new"}
    prompts, reviewed = [], []

    def worker(model, wt):
        write(wt, "calc.py", GOOD)
        write(wt, "tests/test_other.py", (wt / "tests/test_other.py").read_text()
              + "\n\ndef test_new():\n    from calc import add\n    assert add(1, 2) == 3\n")
        return {"out": {"status": status}}
    a = fake(worker, [task])
    orig = a

    def agent(wt, prompt, **kw):
        prompts.append(prompt)
        return orig(wt, prompt, **kw)
    c = ctx(repo, agent, review=lambda goal, files, diff, tail: (reviewed.append(tail), (True, [], 0.0))[1])
    assert run_bug(c).state == S.GATE_B_EVAL
    assert [e["result"] for e in log(repo)] == ["pass"]
    assert "tests/test_sum.py::test_env" in prompts[-1]  # the worker is told to leave it
    assert "IGNORED, already failing before this build and still failing: tests/test_sum.py::test_env" in reviewed[0]


def test_only_old_failures_are_excused():
    out = ("FAILED t.py::test_old - x\nFAILED t.py::test_new - y\n2 failed, 1 passed in 0.1s\n")
    task = {**TASK, "check": "t.py"}
    assert routed._excuse(1, out, {"t.py::test_old"}, task)[0] == 1  # a new failure is never excused
    one = "t.py::test_old FAILED [50%]\nFAILED t.py::test_old - x\n=== 1 failed, 1 passed in 0.1s ===\n"
    assert routed._excuse(1, one, {"t.py::test_old"}, task)[0] == 0
    assert routed._excuse(1, one, {"t.py::test_old"}, {**task, "check": "t.py::test_old"})[0] == 1  # named: the target
    assert routed._excuse(1, one, {"t.py::test_old"}, {**task, "type": "debug-failure"})[0] == 1
    assert routed._excuse(1, "FAILED t.py::test_old - x\n2 failed in 0.1s\n", {"t.py::test_old"}, task)[0] == 1  # unread id
    assert routed._excuse(1, "\x1b[31mFAILED t.py::test_old\x1b[0m - x\n1 failed in 0.1s\n", {"t.py::test_old"}, task)[0] == 0


OLD_TEST = "from calc import add\n\n\ndef test_old():\n    assert add(2, 2) == 0\n"


def repro_appends(worker, tasks):
    """fake(), but the repro step adds its test to an existing test file, as real agents often do."""
    run = fake(worker, tasks)

    def wrapped(wt, prompt, **kw):
        if "regression test" in prompt:
            p = Path(wt) / "tests" / "test_add.py"
            p.write_text(p.read_text() + "\n\ndef test_add():\n    assert add(2, 3) == 5\n")
            return {"out": {"status": "reproduced", "test_args": "tests/test_add.py::test_add"}, "text": "", "cost": 0.0}
        return run(wt, prompt, **kw)
    wrapped.seen = run.seen
    return wrapped


@pytest.mark.parametrize("listed", [True, False])
def test_older_tests_in_the_repro_file_may_change_only_when_the_task_lists_it(repo, listed):
    # SWE-bench Pro ansible 0fd8871 / qutebrowser fd6790f: the ticket changes a contract, so an older test in the
    # file the repro test went into must change; with that file locked, 8 of 8 tries were rejected and no re-split
    write(repo, "tests/test_add.py", OLD_TEST)
    git(repo, "add", "-A"); git(repo, "commit", "-qm", "old test")
    task = {**TASK, "files": ["calc.py", "tests/test_add.py"] if listed else ["calc.py"]}

    def worker(model, wt):
        write(wt, "calc.py", GOOD)
        body = (wt / "tests" / "test_add.py").read_text()
        write(wt, "tests/test_add.py", body.replace("add(2, 2) == 0", "add(2, 2) == 4"))
        return {"out": {"status": "done"}}
    c = ctx(repo, repro_appends(worker, [task]))
    state = run_bug(c).state
    results = [e["result"] for e in log(repo)]
    if listed:
        assert state == S.GATE_B_EVAL and results == ["pass"]
        assert "tests/test_add.py" in c.adapters["jira"].posts[-1][2]  # flagged for a human
    else:
        assert results[:3] == ["scope", "scope", "scope_repeat"]


def test_the_repro_test_stays_locked_even_when_listed(repo):
    write(repo, "tests/test_add.py", OLD_TEST)
    git(repo, "add", "-A"); git(repo, "commit", "-qm", "old test")
    task = {**TASK, "files": ["calc.py", "tests/test_add.py"]}
    calls = []

    def worker(model, wt):
        calls.append(model)
        write(wt, "calc.py", GOOD)
        body = (wt / "tests" / "test_add.py").read_text().replace("add(2, 2) == 0", "add(2, 2) == 4")
        write(wt, "tests/test_add.py", body.replace("add(2, 3) == 5", "True") if len(calls) == 1 else body)
        return {"out": {"status": "done"}}
    assert run_bug(ctx(repo, repro_appends(worker, [task]))).state == S.GATE_B_EVAL
    assert [e["result"] for e in log(repo)] == ["scope", "pass"]


def test_reviewer_sees_the_changed_app_files_in_full(repo):
    seen = []

    def review(goal, files, diff, tail):
        seen.append(diff)
        return True, [], 0.0

    def worker(model, wt):
        write(wt, "calc.py", GOOD)
        return {"out": {"status": "done"}}
    assert run_bug(ctx(repo, fake(worker), review=review)).state == S.GATE_B_EVAL
    assert "FULL FILE AFTER THE CHANGE: calc.py\n" + GOOD in seen[0]


def test_unusable_split_gets_a_second_split(repo):
    splits = []

    def agent(wt, prompt, *, tools, model="sonnet", **kw):
        wt = Path(wt)
        if "regression test" in prompt:
            (wt / "tests" / "test_add.py").write_text(REPRO_TEST)
            return {"out": {"status": "reproduced", "test_args": "tests/test_add.py"}, "text": "", "cost": 0.0}
        if "You are planning" in prompt:
            return {"out": {"plan": "fix add"}, "text": "", "cost": 0.0}
        if "smallest atomic tasks" in prompt:
            splits.append(prompt)
            bad = dict(TASK, check="tests/test_add.py -k 'hsv(1, 2)'")
            return {"out": {"tasks": [bad if len(splits) == 1 else TASK]}, "text": "", "cost": 0.0}
        write(wt, "calc.py", GOOD)
        return {"out": {"status": "done"}, "text": "", "cost": 0.0}
    c = ctx(repo, agent)
    pipeline.ticket_ready(c, "B-1")
    assert build.drive(c, "B-1").state == S.GATE_B_EVAL
    assert len(splits) == 2 and "hsv(1, 2)" in splits[1]
