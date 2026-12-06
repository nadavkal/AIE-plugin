"""Gate A repro, plan and build phases, each run by an agent in the ticket's worktree.

GATE_A_EVAL (bug, no repro) --repro--> READY_FOR_PLAN --plan--> (bugs auto-accept) BUILDING --build--> GATE_B_EVAL
The runner, not the agent, records the repro, verifies the fix and makes the commits.
"""
import json
import shlex
import shutil
from pathlib import Path

from orchestrator import pipeline, routed, runner
from orchestrator.policy import is_protected, is_test, load
from orchestrator.repro import record
from orchestrator.state.machine import S, fire

TOOLS_READ = ["Read", "Glob", "Grep"]
TOOLS_REPRO = TOOLS_READ + ["Edit", "Write", "Bash"]
TOOLS_BUILD = TOOLS_REPRO + ["Agent"]

REPRO = """You are working ticket {key}, a bug. Read .sdlc/{key}/intent.md.
Write a regression test that reproduces the bug as described. Rules:
- Change only test files (under a tests/ or test/ directory, or named test_*.py). Never change app code.
- The only shell command you may run is {run} <test args>. Use it to confirm your test fails, and fails for the reported reason.
- Do not touch .sdlc/.
End your reply with JSON only, one of:
{{"status": "reproduced", "test_args": "<args to {run} that run only your new test>"}}
{{"status": "cannot_reproduce", "missing": "<what the reporter must tell us>"}}"""

PLAN = """You are planning ticket {key}. Read .sdlc/{key}/intent.md and the repro test it names in .sdlc/{key}/repro.json.
Read the code; change nothing. Write a short plan: files to change, the change, and how to verify.
End your reply with JSON only: {{"plan": "<markdown plan>"}}"""

BUILD = """You are building ticket {key}. Read .sdlc/{key}/intent.md and the plan in .sdlc/{key}/plan.md.
Implement the fix. Rules:
- Do not modify the committed repro test; it must go from failing to passing. Command: {run} {repro_args}
- The only shell commands you may run are {run} <test args> and ./.sdlc/rm <file> (deletes a file). Run the repro test and the nearby existing tests.
- Do not touch .sdlc/ or protected paths.
- When done, ask the verifier agent to check your change against the plan, and fix what it reports.
End your reply with JSON only, one of:
{{"status": "done", "summary": "<one line>", "test_args": "<args to {run} for the existing tests you ran>"}}
{{"status": "blocked", "why": "<reason>"}}"""


def drive(c, key, max_steps=4):
    """Run phases until the ticket rests (waiting on a human, a review, or Gate B)."""
    t = c.store.get(key)
    for _ in range(max_steps):
        before = t.state
        if t.state == S.GATE_A_EVAL and t.scale == "bug" and not _status(c.repo, key, "repro.json") == "failing":
            t = repro(c, t)
        elif t.state == S.READY_FOR_PLAN and not Path(c.repo, ".sdlc", key, "plan.md").exists():
            t = plan(c, t)
        elif t.state == S.BUILDING:
            t = routed.build(c, t) if c.routed else build(c, t)
        if t.state == before:
            break
    return t


def repro(c, t):
    """Agent writes a failing test; the runner records it. A test that passes or errors at base gets one
    retry with the reason; only the agent saying it cannot reproduce goes to the reporter."""
    wt = _prepare(c, t)
    prompt = REPRO.format(key=t.key, run=runner.RUN_TESTS)
    for attempt in (1, 2):
        res = c.agent(wt, prompt, tools=TOOLS_REPRO, budget_usd=c.budget_usd)
        c.costs.append(res["cost"])
        out = res["out"] or {}
        if out.get("status") == "cannot_reproduce" or (out.get("status") != "reproduced" and attempt == 2):
            runner.discard(wt)
            return _ask_repro(c, t, out.get("missing") or res["text"][-300:] or "no repro produced")
        app = [f for f in runner.changed(wt) if not is_test(f)]
        if app:
            why = f"your attempt changed non-test files ({', '.join(app)}); change test files only"
        elif out.get("status") != "reproduced":
            why = "you did not report a reproduced test"
        else:
            runner.write_wrapper(wt, c.test_cmd)
            rec = record(t.key, [runner.RUN_TESTS, *shlex.split(out.get("test_args", ""))], root=wt)
            _sync_back(c, wt, t.key, "repro.json")
            if rec["status"] == "failing":
                sha = runner.commit(wt, f"test: reproduce {t.key}")
                fire(t, "ready")
                c.adapters["jira"].post(t.key, f"Reproduced with a failing test ({sha[:10]} on {runner.branch(t.key)}).")
                c.store.put(t)
                return t
            why = f"the runner ran your test and it was {rec['status']}, not failing:\n{rec['tail'][-800:]}"
        runner.discard(wt)
        if attempt == 2:
            return _ask_repro(c, t, why.split(":")[0])
        prompt = REPRO.format(key=t.key, run=runner.RUN_TESTS) + f"\n\nA previous attempt was rejected: {why}"
    return t


def plan(c, t):
    wt = _prepare(c, t)
    res = c.agent(wt, PLAN.format(key=t.key), tools=TOOLS_READ, budget_usd=c.budget_usd)
    c.costs.append(res["cost"])
    text = (res["out"] or {}).get("plan")
    if not text:
        c.adapters["jira"].post(t.key, "Planning failed: " + res["text"][-300:])
        return t
    for root in (c.repo, wt):
        Path(root, ".sdlc", t.key, "plan.md").write_text(text)
    if t.scale == "bug":
        fire(t, "plan_accepted")
        c.adapters["jira"].post(t.key, "Plan written and auto-accepted (bug).")
    else:
        c.adapters["jira"].post(t.key, "Plan written; waiting for an engineer or lead to accept it.")
    c.store.put(t)
    return t


def plan_accepted(c, key):
    t = c.store.get(key)
    fire(t, "plan_accepted")
    c.store.put(t)
    return t


def build(c, t):
    wt = _prepare(c, t)
    # Read the record from the orchestrator's copy, not the worktree the agent works in.
    repro_rec = json.loads(Path(c.repo, ".sdlc", t.key, "repro.json").read_text()) if t.scale == "bug" else None
    repro_args = repro_rec["cmd"][1:] if repro_rec else []
    prompt = BUILD.format(key=t.key, run=runner.RUN_TESTS, repro_args=shlex.join(repro_args))
    res = c.agent(wt, prompt, tools=TOOLS_BUILD, budget_usd=c.budget_usd, on_start=lambda pid: c.store.set_run(t.key, pid))
    c.costs.append(res["cost"])
    c.store.set_run(t.key, None)  # agent is gone: a later cancel must not signal a recycled pid
    now = c.store.get(t.key)
    if now is None or now.state != S.BUILDING:
        return now  # cancelled mid-build (issue_updated); its worktree is already gone
    out = res["out"] or {}
    files = runner.changed(wt)
    problems = [f"protected: {f}" for f in files if is_protected(f, load(c.repo)["protected"])]
    if repro_rec:
        touched = set(runner.git(wt, "diff", "--name-only", "HEAD").split()) | set(files)
        problems += [f"repro test changed: {f}" for f in touched if f in _repro_files(wt)]
    if out.get("status") != "done":
        problems.append("agent: " + (out.get("why") or res["text"][-300:]))
    if not files:
        problems.append("no changes")
    elif repro_rec and all(is_test(f) or f.endswith("conftest.py") for f in files):
        problems.append("a bug fix must change app code, not only tests")
    if not problems and repro_rec:
        runner.write_wrapper(wt, c.test_cmd)
        v = record(t.key, repro_rec["cmd"], root=wt, name="verify.json")
        _sync_back(c, wt, t.key, "verify.json")
        if v["status"] != "passing":
            problems.append(f"repro test still {v['status']}")
    if not problems and out.get("test_args") and runner.run_tests(wt, shlex.split(out["test_args"]), c.test_cmd)[0] != 0:
        problems.append("existing tests the agent ran now fail")
    if problems:
        runner.discard(wt)
        c.adapters["jira"].post(t.key, "Build rejected: " + "; ".join(problems))
        return t
    sha = runner.commit(wt, f"fix: {t.key} {out.get('summary', '')}".strip())
    fire(t, "pr_opened")
    c.adapters["jira"].post(t.key, f"Build done: {sha[:10]} on {runner.branch(t.key)}. Gate B next.")
    c.store.put(t)
    return t


def issue_updated(c, key):
    """Jira edit while building: stop the agent, drop its worktree and branch, re-hydrate."""
    t = c.store.get(key)
    if t is None or t.state != S.BUILDING:
        return t
    fire(t, "issue_updated")
    c.store.put(t)  # persist before the kill, so the dying build sees it was cancelled
    pid = c.store.run_pid(key)
    if pid:
        runner.kill(pid)
    runner.remove_worktree(c.repo, key)
    for name in ("plan.md", "repro.json", "verify.json"):
        Path(c.repo, ".sdlc", key, name).unlink(missing_ok=True)
    c.adapters["jira"].post(key, "Ticket changed during build: build cancelled, re-reading the ticket.")
    return pipeline._evaluate(c, t)


def _prepare(c, t) -> Path:
    wt = runner.create_worktree(c.repo, t.key, c.test_cmd)
    src, dst = Path(c.repo, ".sdlc", t.key), Path(wt, ".sdlc", t.key)
    dst.mkdir(parents=True, exist_ok=True)
    for f in src.glob("*"):
        if f.is_file() and (f.name in ("intent.md", "clarifications.md") or not (dst / f.name).exists()):
            shutil.copy(f, dst / f.name)
    Path(wt, ".sdlc", "active.json").write_text(json.dumps({"jira_key": t.key, "scale": t.scale}))
    return wt


def _sync_back(c, wt, key, name):
    shutil.copy(Path(wt, ".sdlc", key, name), Path(c.repo, ".sdlc", key, name))


def _status(repo, key, name):
    p = Path(repo, ".sdlc", key, name)
    return json.loads(p.read_text()).get("status") if p.exists() else None


def _repro_files(wt):
    """Files in the runner's repro commit."""
    log = runner.git(wt, "log", "--format=%H", "--grep=^test: reproduce", "-1").strip()
    return set(runner.git(wt, "show", "--name-only", "--format=", log).split()) if log else set()


def _ask_repro(c, t, why):
    q = {"text": f"We could not reproduce this ({why}). Can you add exact steps or input, what happens, and what should happen?",
         "options": ["adding them in this thread", "cannot reproduce either"],
         "default": "adding them in this thread", "kind": "repro"}
    return pipeline.ask(c, t, [q], [f"repro: {why}"])
