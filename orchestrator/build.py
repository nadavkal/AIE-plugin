"""Gate A repro, plan and build phases, each run by an agent in the ticket's worktree.

GATE_A_EVAL (bug, no repro) --repro--> READY_FOR_PLAN --plan--> (bugs auto-accept) BUILDING --build--> GATE_B_EVAL
The runner, not the agent, records the repro, verifies the fix and makes the commits.
"""
from contextlib import contextmanager
import json
import re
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
- Change only test files (under a tests/, test/ or __tests__/ directory, or named like test_*.py, *_test.go, *.test.ts, *.spec.js). Never change app code.
- The only shell command you may run is {run} <test args>. Use it to confirm your test fails, and fails for the reported reason.
- Do not touch .sdlc/.
End your reply with JSON only, one of:
{{"status": "reproduced", "test_args": "<args to {run} that run only your new test>"}}
{{"status": "cannot_reproduce", "missing": "<what the reporter must tell us>"}}"""

PLAN = """You are planning ticket {key}. Read .sdlc/{key}/intent.md{extra}.
Read the code; change nothing. Write a short plan: files to change, the change, and how to verify.
{ask_rule}End your reply with JSON only: {{"plan": "<markdown plan>", "questions": []}}"""

# Plan-time questions: the planner has read the code, so it can tell a real fork from a question the code answers.
# Bounded so people are not pestered: at most PLAN_QUESTIONS, one batch per ticket, and only while the ticket is under
# pipeline.MAX_ROUNDS batches in all. Usually none.
PLAN_QUESTIONS = 3
ASK_RULE = """Before you plan, look for forks: points where (a) the ticket contradicts itself, or contradicts code or tests
it does not ask to change, or (b) two readings of the ticket give different behaviour that a caller or a test would
observe (a public name kept or removed, a signature, a return value or shape, message text, a format, a default) and
neither the ticket, the code nor the tests settle it. Not forks: implementation choices, style, anything one reading
clearly dominates, anything the code answers. Usually there are none; then "questions" is []. Otherwise put at most
{n} in "questions", the ones most likely to make the change wrong, each as
{{"text": "<the question in the reporter's terms, no code>", "options": ["...", "..."], "default": "<your pick>"}}.
Still write the full plan, using your defaults.
"""

PLAN_RECORD = """You are planning ticket {key}. Read .sdlc/{key}/intent.md{extra}. Read the code; change nothing.
Record, before any code is written:
- behaviour: what the ticket asks for, in its own terms; copy every exact value it states (names, strings, formats, return values)
- assumptions: each point the ticket does not settle, your choice, and the repo evidence (file:line) for it
- preserve: existing behaviour the change must keep (public names and signatures, return shapes, messages, what existing
  tests expect), each with file:line. A change the ticket does not ask for is not part of the plan.
- checks: the tests that will prove the change (existing or new) and what each asserts
- plan: markdown, the files to change and the change
End your reply with JSON only:
{{"behaviour": "...", "assumptions": [{{"claim": "...", "evidence": "..."}}], "preserve": ["..."], "checks": ["..."], "plan": "<markdown>"}}"""

PLAN_REVIEW = """You check a plan for ticket {key} before any code is written. Someone else wrote it; be strict.
Read .sdlc/{key}/intent.md{extra}, the plan in .sdlc/{key}/plan.json, and the code it cites. Change nothing.
- Does `behaviour` say what the ticket asks, no more and no less, with the ticket's exact values?
- Is each assumption backed by its evidence? Does the ticket, an answer, or an existing test contradict one?
- Does `preserve` list the existing behaviour (names, signatures, return shapes, messages, tests) this change could
  break, and does the plan keep it? Does the plan change anything the ticket does not ask to change?
- Do the checks prove the ticket's behaviour?
Reply with JSON only: {{"verdict": "PASS" or "REVISE", "issues": ["<what is wrong, and the fix>"]}}"""

QUOTE_RULE = """PASS only if you can quote the ticket line that asks for that exact break (a name removed, a return or message
changed). A ticket that names a new function, field or format is not asking to remove the old one. Put the quote in
reasons; with no such line, FAIL and say what to keep.
"""

# fresh50f trace: 757fcf4 moved build_titles with no re-export (shipped, failed); 6cc9744 and 811093f did 1-3 of ~8
# requirements and passed review; d6d2251 was rejected on a ticket line that only paraphrased integration-test output.
TRACE_BUILD = """- If you move a public function, class or constant to another module and the ticket does not ask to remove it from
  the old one, keep it importable from the old path (a re-export).
- Do every requirement in the ticket and its interface, not a subset. Before you reply, go through them one by one.
"""
TRACE_REVIEW = """NOTE: a ticket line that only describes observed run output (log or debug lines and counts, integration-test
results) and names no function, option, field or message is context, not a requirement: do not FAIL on it alone. A
finding you would call minor, or one that rests on code outside the diff you have not seen, goes in reasons; it is
not a FAIL on its own.

"""

BUILD = """You are building ticket {key}. Read .sdlc/{key}/intent.md and the plan in .sdlc/{key}/plan.md.
Implement the fix. Rules:
{repro_rule}- The only shell commands you may run are {run} <test args> and ./.sdlc/rm <file> (deletes a file). Run the nearby existing tests (and the repro test, if there is one).
- Do not touch .sdlc/ or protected paths.
- When done, ask the verifier agent to check your change against the plan, and fix what it reports.
End your reply with JSON only, one of:
{{"status": "done", "summary": "<one line>", "test_args": "<args to {run} for the existing tests you ran>"}}
{{"status": "blocked", "why": "<reason>"}}"""


MAX_BUILDS = 2  # build attempts per ticket, across every drive call
SPEND_CAP = 15.0  # USD per ticket, all agent and review runs (Claude-equivalent cost on a subscription)


def spend(repo, key) -> dict:
    p = Path(repo, ".sdlc", key, "spend.json")
    return json.loads(p.read_text()) if p.exists() else {"usd": 0.0, "builds": 0}


def over_cap(c, key) -> bool:
    """Spend recorded for the ticket plus this drive's own spend so far."""
    return spend(c.repo, key)["usd"] + sum(x or 0.0 for x in c.costs[getattr(c, "_drive_mark", len(c.costs)):]) >= SPEND_CAP


def drive(c, key, max_steps=4):
    """Run phases until the ticket rests (waiting on a human, a review, or Gate B).
    A ticket gets at most MAX_BUILDS builds and SPEND_CAP dollars over its whole life."""
    t = c.store.get(key)
    c._drive_mark = mark = len(c.costs)
    try:
        return _drive(c, t, key, max_steps)
    finally:
        sp = spend(c.repo, key)
        sp["usd"] = round(sp["usd"] + sum(x or 0.0 for x in c.costs[mark:]), 4)
        Path(c.repo, ".sdlc", key).mkdir(parents=True, exist_ok=True)
        Path(c.repo, ".sdlc", key, "spend.json").write_text(json.dumps(sp))
        del c._drive_mark


def _drive(c, t, key, max_steps):
    for _ in range(max_steps):
        before = t.state
        if t.state == S.BUILDING:
            sp = spend(c.repo, key)
            if sp["builds"] >= MAX_BUILDS or over_cap(c, key):
                c.adapters["jira"].post(key, f"Build stopped: ticket cap reached ({sp['builds']} of {MAX_BUILDS} builds, "
                                             f"${sp['usd']:.2f} of ${SPEND_CAP:.0f}). A human decides what next.")
                break
            sp["builds"] += 1
            Path(c.repo, ".sdlc", key, "spend.json").write_text(json.dumps(sp))
        if t.state == S.GATE_A_EVAL and t.scale == "bug" and not _status(c.repo, key, "repro.json") == "failing":
            t = repro(c, t)
        elif t.state == S.READY_FOR_PLAN and not Path(c.repo, ".sdlc", key, "plan.md").exists():
            t = plan(c, t)
        elif t.state == S.BUILDING:
            t = routed.build(c, t) if c.routed else build(c, t)
            if t.state == S.GATE_B_EVAL:
                gate_b_shadow(c, t)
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
    if c.plan_review:
        text = _reviewed_plan(c, t, wt)
    else:
        may_ask = c.plan_questions and _may_ask(c, t)
        prompt = PLAN.format(key=t.key, extra=_extra(c, t), ask_rule=ASK_RULE.format(n=PLAN_QUESTIONS) if may_ask else "")
        res = c.agent(wt, prompt, tools=TOOLS_READ, budget_usd=c.budget_usd)
        c.costs.append(res["cost"])
        out = res["out"] or {}
        text = out.get("plan")
        qs = [q for q in out.get("questions") or [] if isinstance(q, dict) and q.get("text") and q.get("default")]
        if may_ask and qs:
            return _ask_plan(c, t, qs[:PLAN_QUESTIONS])
        if not text:
            c.adapters["jira"].post(t.key, "Planning failed: " + res["text"][-300:])
            return t
    if not text:
        c.adapters["jira"].post(t.key, "Planning failed: no usable plan")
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


def gate_b_shadow(c, t) -> dict:
    """Gate B in shadow mode (plan slice 4): decide auto-ship vs human on the built branch, log it, change nothing.
    Tests and review passed already (the build only gets here when they did)."""
    from orchestrator.gates import gate_b
    wt = runner.worktree_path(c.repo, t.key)
    base = runner.git(c.repo, "rev-parse", "HEAD").strip()
    changes = [tuple(l.split("\t")[::len(l.split("\t")) - 1]) for l in
               runner.git(wt, "diff", "--name-status", base, "HEAD").splitlines() if l.strip()]
    top = {p.split("/")[0] for p in runner.git(c.repo, "ls-tree", "--name-only", "HEAD").split()}
    gone = gate_b.removed_names(runner.git(wt, "diff", base, "HEAD"))
    cfg = load(c.repo)
    failed = gate_b.scout(changes, base_top_dirs=top, tests_passed=True, review_passed=True, breaking_contract=bool(gone),
                          protected=cfg["protected"], max_files=cfg["max_files"])
    if gone:
        failed = [f if f != "breaking API/schema change" else "removed public names: " + ", ".join(gone) for f in failed]
    rec = {"decision": "needs_human" if failed else "auto_ship", "failed": failed, "files": len(changes)}
    Path(c.repo, ".sdlc", t.key, "gate_b.json").write_text(json.dumps(rec, indent=2))  # shadow: a log, no Jira post
    return rec


def _may_ask(c, t) -> bool:
    return t.rounds < pipeline.MAX_ROUNDS and not Path(c.repo, ".sdlc", t.key, "plan_questions.json").exists()


def _ask_plan(c, t, qs):
    """One batch of plan-time questions, then wait (zero compute) like any Gate A question."""
    from orchestrator.clarify import router
    from orchestrator.hydrator.hydrate import add_questions
    qs = [{**q, "kind": q.get("kind") or "product", "options": q.get("options") or ["yes", "no"]} for q in qs]
    Path(c.repo, ".sdlc", t.key, "plan_questions.json").write_text(json.dumps(qs, indent=2))
    fire(t, "plan_question")
    t.rounds += 1
    t.threads, t.answered = router.ask(t.key, qs, c.adapters), []
    add_questions(c.repo, t.key, t.rounds, router.render(qs))
    c.store.put(t)
    return t


def _extra(c, t):
    p = Path(c.repo, ".sdlc", t.key)
    return "".join([", the answers in .sdlc/{0}/clarifications.md".format(t.key) if (p / "clarifications.md").exists() else "",
                    ", the repro test named in .sdlc/{0}/repro.json".format(t.key) if (p / "repro.json").exists() else ""])


def _reviewed_plan(c, t, wt):
    """Structured plan, checked by a fresh reviewer before any code; one revision, then build anyway
    (a hard stop here lost 21 of 136 SWE-bench Pro tasks in aie-oss). Returns the plan markdown or None."""
    log = Path(c.repo, ".sdlc", t.key, "plan_review.jsonl")
    extra, issues, rec = _extra(c, t), [], None
    for rnd in (1, 2):
        prompt = PLAN_RECORD.format(key=t.key, extra=extra) + (
            "\n\nA reviewer found these problems in your last plan; fix them:\n- " + "\n- ".join(issues) if issues else "")
        res = c.agent(wt, prompt, tools=TOOLS_READ, model=c.planner, budget_usd=c.budget_usd)
        c.costs.append(res["cost"] or 0.0)
        out = res["out"] or {}
        if not out.get("plan"):
            return rec and _render(rec)  # a failed revision keeps the first plan
        rec = out
        for root in (c.repo, wt):
            Path(root, ".sdlc", t.key, "plan.json").write_text(json.dumps(rec, indent=2))
        if rnd == 2:
            break
        rv = c.agent(wt, PLAN_REVIEW.format(key=t.key, extra=extra), tools=TOOLS_READ, model=c.plan_reviewer,
                     budget_usd=c.budget_usd)
        c.costs.append(rv["cost"] or 0.0)
        v = rv["out"] or {}
        issues = [str(i) for i in v.get("issues") or []]
        with open(log, "a") as f:
            f.write(json.dumps({"round": rnd, "verdict": v.get("verdict"), "issues": issues, "cost": rv["cost"]}) + "\n")
        if v.get("verdict") != "REVISE" or not issues:
            break
    return _render(rec)


def _render(rec):
    lst = lambda xs: "\n".join(f"- {x}" for x in xs) or "- (none)"
    asm = [f"{a.get('claim')} ({a.get('evidence')})" if isinstance(a, dict) else str(a) for a in rec.get("assumptions") or []]
    return (f"## Behaviour\n{rec.get('behaviour', '')}\n\n## Assumptions\n{lst(asm)}\n\n"
            f"## Keep (existing behaviour that must not change)\n{lst(rec.get('preserve') or [])}\n\n"
            f"## Checks\n{lst(rec.get('checks') or [])}\n\n## Plan\n{rec['plan']}\n")


def keep_list(repo, key) -> list:
    p = Path(repo, ".sdlc", key, "plan.json")
    return [str(x) for x in json.loads(p.read_text()).get("preserve") or []] if p.exists() else []


def plan_accepted(c, key):
    t = c.store.get(key)
    fire(t, "plan_accepted")
    c.store.put(t)
    return t


def build(c, t):
    """One agent builds the whole plan (c.coder). With c.single_review, a reviewer checks the whole change
    and a rejected attempt gets one repair with the reasons, as in aie-oss."""
    wt = _prepare(c, t)
    # Read the record from the orchestrator's copy, not the worktree the agent works in.
    repro_rec = json.loads(Path(c.repo, ".sdlc", t.key, "repro.json").read_text()) if t.scale == "bug" else None
    repro_args = repro_rec["cmd"][1:] if repro_rec else []
    repro_rule = (f"- The committed repro test must go from failing to passing. Command: {runner.RUN_TESTS} {shlex.join(repro_args)}\n"
                  + ("- Do not weaken the repro test. If it checks something the ticket does not ask for (a wrong name, key or "
                     "value), you may correct that check only; it must still fail without your fix, and a reviewer checks "
                     "the edit against the ticket.\n" if c.single_review else "- Do not modify the repro test.\n")
                  ) if repro_rec else ""  # a story has no repro test
    base = BUILD.format(key=t.key, run=runner.RUN_TESTS, repro_rule=repro_rule + (TRACE_BUILD if c.trace_rules else ""))
    prompt, problems = base, []
    for attempt in (1, 2):
        if over_cap(c, t.key):
            problems = [f"ticket spend cap ${SPEND_CAP} reached"]
            break
        res = c.agent(wt, prompt, tools=TOOLS_BUILD, model=c.coder, budget_usd=c.budget_usd,
                      on_start=lambda pid: c.store.set_run(t.key, pid))
        c.costs.append(res["cost"] or 0.0)
        c.store.set_run(t.key, None)  # agent is gone: a later cancel must not signal a recycled pid
        now = c.store.get(t.key)
        if now is None or now.state != S.BUILDING:
            return now  # cancelled mid-build (issue_updated); its worktree is already gone
        out = res["out"] or {}
        files = runner.changed(wt)
        problems = [f"protected: {f}" for f in files if is_protected(f, load(c.repo)["protected"])]
        repro_edit = []
        if repro_rec:  # as in routed: only the repro commit's own lines are locked; older tests in its file may change
            rlines = routed._repro_lines(wt)
            repro_edit = [f for f in files if f in _repro_files(wt) and routed._removes(wt, f, rlines)]
            # A reviewed build may correct a repro check the ticket never asked for (fresh50 openlibrary 43f9e7e: the
            # repro read a key that does not exist, so the builder added it to the app). The edited test must still
            # fail on the unfixed app code; the reviewer then judges the edit.
            if repro_edit and not (c.single_review and _still_reproduces(c, t, wt, files, repro_rec["cmd"])):
                problems += [f"repro test changed: {f}" for f in repro_edit]
        # A blocked reply with a change still goes through the checks and the review: the tests decide, not the
        # agent's own report (pair2: 7 of 10 single-build rejects were "blocked" with the fix in place).
        why = "" if out.get("status") == "done" else (out.get("why") or res["text"][-300:])
        if why and (not files or not c.single_review):
            problems.append("agent: " + why)
        if not files:
            problems.append("no changes")
        elif repro_rec and all(is_test(f) or f.endswith("conftest.py") for f in files):
            problems.append("a bug fix must change app code, not only tests")
        tail = ""
        if not problems and repro_rec:
            runner.write_wrapper(wt, c.test_cmd)
            v = record(t.key, repro_rec["cmd"], root=wt, name="verify.json")
            _sync_back(c, wt, t.key, "verify.json")
            tail = v.get("tail", "")
            if v["status"] != "passing":
                problems.append(f"repro test still {v['status']}")
        broke = ""
        if not problems and out.get("test_args") and (broke := _new_failures(c, wt, shlex.split(out["test_args"]))):
            problems.append("existing tests the agent ran now fail")
        if not problems and c.single_review:
            plan_md = Path(c.repo, ".sdlc", t.key, "plan.md")
            goal = "The whole ticket, as planned:\n" + (plan_md.read_text()[:4000] if plan_md.exists() else "(no plan)")
            edited = routed._edited_tests(wt, files)
            note = (f"NOTE: this change edits or removes lines of existing tests in: {', '.join(edited)}. "
                    "Check each such edit against the ticket.\n\n") if edited else ""
            broken = _old_tests_break(c, wt, [f for f in edited if f not in repro_edit], files)  # the repro is ours, not an old test
            gone = _removed_and_used(c, t, wt, files, broken) if c.old_test_rules else []
            if gone:  # deterministic: a rename with no alias that existing tests still import (pair3 f0341c0)
                problems.append(f"the change removes {', '.join(gone)}, which the original version of an existing test still "
                                "uses and the ticket never names; keep the old name (an alias is enough) and keep the test")
                broken = []
            if broken:
                note += (f"NOTE: the ORIGINAL (unedited) version of {', '.join(f for f, _ in broken)} fails on this change and passed "
                         "before it. The change breaks behaviour those tests rely on (a removed or renamed name, a "
                         "changed return or message). FAIL unless the ticket explicitly requires breaking it; keeping "
                         "the old name as an alias or the old behaviour alongside the new one is the usual fix.\n"
                         + (QUOTE_RULE if c.old_test_rules else "") + "\n")
            if repro_edit:
                note += (f"NOTE: the change edits the committed repro test in {', '.join(repro_edit)} (it still fails on the "
                         "unfixed code). PASS only if the original check asks for something the ticket does not (quote the "
                         "ticket line it contradicts or goes beyond) and the edited test still checks the reported bug.\n\n")
            if c.trace_rules:
                note += TRACE_REVIEW
            if why:
                note += f"NOTE: the builder replied blocked: {why[:600]}\nJudge the change itself.\n\n"
            ok, reasons, rc_cost = (True, [], 0.0) if gone else c.review(goal, files, routed.ticket_context(c.repo, t.key) + note
                                            + routed.diff_text(wt, files) + routed._after(wt, files), tail)
            c.costs.append(rc_cost or 0.0)
            with open(Path(c.repo, ".sdlc", t.key, "reviews.jsonl"), "a") as f:  # every verdict, not only the last one posted
                f.write(json.dumps({"attempt": attempt, "pass": ok, "reasons": reasons}) + "\n")
            if not ok:
                problems.append("a reviewer rejected it: " + "; ".join(reasons))
        with open(Path(c.repo, ".sdlc", t.key, "attempts.jsonl"), "a") as f:  # every attempt's problems, a repaired one too
            f.write(json.dumps({"attempt": attempt, "problems": problems,
                                "new_failures": sorted(routed._failures(broke) or []) or broke[-800:]}) + "\n")
        if not problems:
            break
        if not c.single_review:
            break
        # The repair works on the rejected change, unless it touched what it may not (then start clean).
        if any(x.startswith(("protected:", "repro test changed")) for x in problems):
            runner.discard(wt)
            prompt = base + f"\n\nA previous attempt was rejected and undone: {'; '.join(problems)[:1500]}"
        else:
            prompt = base + ("\n\nYour previous change is still in the worktree and was rejected. Fix it: "
                             f"{'; '.join(problems)[:1500]}")
    if problems:
        if runner.changed(wt):  # kept as an unreferenced commit, so a reject can be checked later (was it right?)
            sha = runner.commit(wt, f"rejected: {t.key}")
            runner.git(wt, "reset", "-q", "--hard", "HEAD~1")
            Path(c.repo, ".sdlc", t.key, "rejected.json").write_text(json.dumps({"sha": sha, "problems": problems}))
        runner.discard(wt)
        c.adapters["jira"].post(t.key, "Build rejected: " + "; ".join(problems))
        return t
    sha = runner.commit(wt, f"fix: {t.key} {out.get('summary', '')}".strip())
    fire(t, "pr_opened")
    c.adapters["jira"].post(t.key, f"Build done: {sha[:10]} on {runner.branch(t.key)}. Gate B next.")
    c.store.put(t)
    return t


def _old_tests_break(c, wt, edited, files) -> list:
    """Run the ORIGINAL versions of the existing test files the change edited, on the new code. Returns the files
    that now fail where they did not on the untouched code, with their output. pair3 f0341c0: both builds renamed a function with no
    alias and rewrote the old test's import to match; the hidden test kept the old import."""
    if not edited or all(is_test(f) for f in files):
        return []  # only test edits: the old tests run on unchanged code, nothing new can break
    with _at_head(wt, edited):
        return [(f, out) for f in edited if (out := _new_failures(c, wt, _test_args(wt, f)))]


def _test_args(wt, f) -> list:
    """Go test scripts take test names, not files: a _test.go file becomes its Test functions."""
    if f.endswith("_test.go") and Path(wt, f).exists():
        return re.findall(r"^func (Test\w+)\(", Path(wt, f).read_text(), re.M) or [f]
    return [f]


@contextmanager
def _at_head(wt, paths):
    """Put these paths back as they are at HEAD (a new file is removed) for the duration, then restore the change."""
    saved = {f: Path(wt, f).read_bytes() if Path(wt, f).exists() else None for f in paths}
    tracked = set(runner.git(wt, "ls-tree", "-r", "--name-only", "HEAD", "--", *paths).split()) if paths else set()
    try:
        for f in paths:
            if f in tracked:
                runner.git(wt, "checkout", "HEAD", "--", f)
            else:
                Path(wt, f).unlink(missing_ok=True)
        yield
    finally:
        for f, b in saved.items():
            if b is None:
                Path(wt, f).unlink(missing_ok=True)
            else:
                Path(wt, f).write_bytes(b)


def _still_reproduces(c, t, wt, files, cmd) -> bool:
    """The edited repro test, run on the unfixed app code (every non-test change undone), still fails."""
    runner.write_wrapper(wt, c.test_cmd)
    with _at_head(wt, [f for f in files if not (is_test(f) or f.endswith("conftest.py"))]):
        return record(t.key, cmd, root=wt, name="repro_edit.json")["status"] == "failing"


def _removed_and_used(c, t, wt, files, broken) -> list:
    """Old names the change renamed away (to a new name the ticket gives, which contains or is contained in the old one)
    that a broken original test still imports or reads, when the ticket never names the old one. Only renames: a fix
    that deletes a function outright may be right (gold does that on qutebrowser 3d01c20, ff1c025); that goes to the
    reviewer as a note instead."""
    from orchestrator.gates.gate_b import DEF, removed_names
    if not broken:
        return []
    intent = Path(c.repo, ".sdlc", t.key, "intent.md")
    ticket = intent.read_text() if intent.exists() else ""
    diff = routed.diff_text(wt, files)
    new = {m[2] for l in diff.splitlines() if (m := DEF.match(l)) and m[1] == "+" and m[2] in ticket}
    names = {x.split(": ", 1)[1] for x in removed_names(diff)}
    names = {n for n in names if any(a != n and (a in n or n in a) for a in new)}
    return sorted(n for n in names if n not in ticket and any(
        f"cannot import name '{n}'" in out or f"has no attribute '{n}'" in out or f"name '{n}' is not defined" in out
        for _, out in broken))


def _new_failures(c, wt, args) -> str:
    """The test output (truthy) when the tests fail now and did not fail the same way on the untouched code, else ''."""
    rc, out = runner.run_tests(wt, args, c.test_cmd)
    if rc == 0 or "AIE-VERDICT fail 0 tests parsed" in out:  # nothing ran: no evidence either way
        return ""
    after = routed._failures(out)
    runner.git(wt, "stash", "-q", "-u")
    try:
        rc0, out0 = runner.run_tests(wt, args, c.test_cmd)
    finally:
        runner.git(wt, "stash", "pop", "-q")
    before = routed._failures(out0)
    if rc0 != 0 and after is None and before is None and (n := _judged(out)) is not None and (n0 := _judged(out0)) is not None:
        return out if n > n0 else ""  # non-pytest repos (judge.sh): no ids, so compare failed counts
    if rc0 == 0 or after is None or before is None:
        return out if (rc0 == 0 or after is None) else ""  # unreadable ids: a failure that was not there before counts
    return out if set(after) - set(before) else ""


def _judged(out):
    """Failed-test count from the last `AIE-VERDICT <v> N tests parsed, M failed` line, else None."""
    m = re.findall(r"^AIE-VERDICT \w+ \d+ tests parsed, (\d+) failed", out, re.M)
    return int(m[-1]) if m else None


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
