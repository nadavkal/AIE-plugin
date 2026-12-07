"""Routed build: split the plan into atomic tasks and run each on the cheapest model that does it well.

For each task, in order: a fresh agent on the task's start rung makes the change; the runner keeps it
only if the diff stays inside the task's files, the task's check passes, and a strong Claude reviewer
says PASS. Otherwise the attempt is discarded: one retry with the reason on the same model, then the
next rung up. A gateway error skips that model. Accepted tasks are committed one by one, so a failed
attempt never undoes earlier work. Every attempt is logged to .sdlc/<KEY>/routing.jsonl.
"""
import json
import re
import shlex
from datetime import datetime, timezone
from pathlib import Path

from orchestrator import llm, models, runner
from orchestrator.policy import is_protected, is_test, load
from orchestrator.repro import record
from orchestrator.state.machine import S, fire

MAX_TASKS = 6
TOOLS_WORK = ["Read", "Glob", "Grep", "Edit", "Write", "Bash"]
TYPES = {"add-test", "edit-code", "doc-update", "rename-refactor", "new-module", "debug-failure"}
SAFE_ARGS = __import__("re").compile(r"[^;&|`$<>(){}\\\n\r]*")

SPLIT = """You are splitting the plan for ticket {key} into the smallest atomic tasks. Read .sdlc/{key}/intent.md,
.sdlc/{key}/plan.md and the code it names. Change nothing.
Each task is one change that a small model can make on its own, in 1-3 files, with a test that proves it:
- type: one of add-test, edit-code, doc-update, rename-refactor, new-module, debug-failure
- tags: "security", "production" or "money" if the task touches auth, secrets, deploy/prod config or payments
- files: every repo-relative file the task may touch, and no others
- check: arguments for {run} (test selection only) that FAIL now and PASS as soon as this task alone is done,
  without any later task. Put a new test in the same task as the code it tests, never in a task before it.
  Use the same test runner syntax as this command: {run} {example}
{repro_note}At most {max} tasks, in an order where each check can pass once its own task is done.
End your reply with JSON only:
{{"tasks": [{{"id": "t1", "goal": "...", "type": "edit-code", "tags": [], "files": ["..."], "check": "..."}}]}}"""

WORK = """Goal: {goal}
Files you may change: {files}
Check that must pass when you are done: {run} {check}
Rules: change only the files above; the only shell commands you may run are {run} <test args> and ./.sdlc/rm <file> (deletes a file); do not touch .sdlc/;
make the smallest correct change, correct in general and not only for the check.{prev}
End your reply with JSON only: {{"status": "done"}} or {{"status": "blocked", "why": "<reason>"}}"""

REVIEW = """You review one atomic code change in an automated pipeline. Be strict.
PASS only if the diff does exactly the goal, is correct in general (not just for the check's inputs),
special-cases nothing to make a test pass, changes no unrelated behaviour, and leaves no debug code.
Be strict about behaviour, not polish. These alone are never a FAIL: how thorough or tidy the NEW tests are (coverage
gaps, fixtures or data files not added, test style or hard-coded values in a test), whitespace or wording in comments
and generated docs, lint or type-annotation points, naming, and style. List them in reasons and PASS.
An existing test's expected behaviour may change only when the goal explicitly asks for that new behaviour;
a test edited to fit the code is a FAIL.
The goal is the planner's reading of the ticket and can be wrong. Before you FAIL a change for leaving out part of the
goal, check the changed files' full text (shown after the diff) that the part is right to do (an import called unused
must be unused); if it is not, the change was right to leave it out.
Earlier tasks of the same build may already have done part of the goal; their changes are shown before the diff.
Judge the goal against both together.
If a KEEP list is given (existing behaviour the reviewed plan says must not change), a change that breaks an item on
it is a FAIL, unless the ticket itself asks for that change.
The ticket comes first, for reference only: judge the goal, not the whole ticket. But any exact value the ticket
states (a string, format, field, return value) that this diff's code or tests use must match it. The ticket's
values are what callers and acceptance tests will observe: a test that expects a different value than the ticket
states is a FAIL even when it passes and even when a library explains the difference (e.g. the ticket says None,
the test expects ''); the code must change so the observed value is the ticket's.
If a NOTE says the ORIGINAL version of an existing test fails on this change, PASS only if you can quote the ticket line
that asks for that exact break (a name removed, a return or message changed). A ticket that names a new function, field or
format is not asking to remove the old one. Put the quote in reasons; with no such line, FAIL and say what to keep.
Reply with JSON only: {"verdict": "PASS" or "FAIL", "reasons": ["..."]}"""


def default_review(goal, files, diff, check_tail):
    try:
        out, cost = llm.ask_json(REVIEW, f"GOAL: {goal}\nFILES: {', '.join(files)}\nCHECK OUTPUT (passed):\n{check_tail[-800:]}\n\nDIFF:\n{diff[:50000]}",
                                 model=models.config()["reviewer"], budget_usd=1.0)
    except ValueError as e:  # unreadable verdict: a failed review, not a crashed build
        return False, [f"review unreadable: {e}"[:300]], None
    return out.get("verdict") == "PASS", out.get("reasons") or [], cost


def validate(tasks, repo) -> list[str]:
    """Problems with a task list; empty means usable."""
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= MAX_TASKS:
        return [f"need 1-{MAX_TASKS} tasks"]
    probs, ids = [], set()
    protected = load(repo)["protected"]
    for t in tasks:
        tid = t.get("id")
        if not tid or tid in ids:
            probs.append(f"bad or duplicate id {tid!r}")
        ids.add(tid)
        if t.get("type") not in TYPES:
            probs.append(f"{tid}: unknown type {t.get('type')!r}")
        files = t.get("files")
        if not isinstance(files, list) or not files or not all(isinstance(f, str) for f in files):
            probs.append(f"{tid}: files must be a non-empty list")
            continue
        for f in files:
            if f.startswith(("/", "~")) or ".." in Path(f).parts or f.startswith(".sdlc"):
                probs.append(f"{tid}: file outside the repo or pipeline state: {f}")
            elif is_protected(f, protected):
                probs.append(f"{tid}: protected path {f} needs a human")
        chk = t.get("check")
        if isinstance(chk, str):  # the planner sometimes writes the runner too; the runner adds it itself
            chk = t["check"] = re.sub(r"^\s*(\./)?\.sdlc/run-tests\s+", "", chk)
        if not isinstance(chk, str) or not chk.strip() or not SAFE_ARGS.fullmatch(chk):
            probs.append(f"{tid}: check must be plain test arguments")
    return probs


def ticket_context(repo, key) -> str:
    """What every reviewer sees first: the ticket, and the reviewed plan's KEEP list when there is one."""
    from orchestrator.build import keep_list
    intent = Path(repo, ".sdlc", key, "intent.md")
    keep = keep_list(repo, key)
    return ((f"TICKET:\n{intent.read_text()[:6000]}\n\n" if intent.exists() else "")
            + ("KEEP (existing behaviour the reviewed plan says must not change):\n" + "\n".join(f"- {k}" for k in keep)[:3000]
               + "\n\n" if keep else ""))


def diff_text(wt, files) -> str:
    tracked = runner.git(wt, "diff", "--name-only", "HEAD").split()
    return runner.git(wt, "diff", "HEAD") + "".join(
        f"\n+++ new file {f}\n" + Path(wt, f).read_text(errors="replace") for f in files if f not in tracked)


def build(c, t):
    from orchestrator.build import SPEND_CAP, _prepare, _repro_files, _sync_back, over_cap  # shared helpers
    wt = _prepare(c, t)
    start = runner.git(wt, "rev-parse", "HEAD").strip()
    log = Path(c.repo, ".sdlc", t.key, "routing.jsonl")
    repro_rec = json.loads(Path(c.repo, ".sdlc", t.key, "repro.json").read_text()) if t.scale == "bug" else None
    repro_args = shlex.join(repro_rec["cmd"][1:]) if repro_rec else ""
    ticket = ticket_context(c.repo, t.key)
    note = (f"The committed repro test must pass once all tasks are done ({runner.RUN_TESTS} {repro_args}); "
            "never change it.\n") if repro_rec else ""

    def reject(why):
        runner.git(wt, "reset", "-q", "--hard", start)
        runner.git(wt, "clean", "-qfd")
        c.adapters["jira"].post(t.key, "Build rejected: " + why)
        return t

    def cancelled():
        now = c.store.get(t.key)
        return now is None or now.state != S.BUILDING

    reason = ""
    example = repro_args or "<test file>"
    for split_round in (1, 2):
        res = c.agent(wt, SPLIT.format(key=t.key, run=runner.RUN_TESTS, repro_note=note, max=MAX_TASKS, example=example) + reason,
                      tools=["Read", "Glob", "Grep"], model="sonnet", budget_usd=c.budget_usd)
        c.costs.append(res["cost"] or 0.0)
        if cancelled():
            return c.store.get(t.key)
        tasks = (res["out"] or {}).get("tasks")
        probs = validate(tasks, c.repo)
        if probs:  # one more split with the problems, as for a bad task; then reject
            bad = "; ".join(probs)
            shown = [x.get("check") for x in tasks if isinstance(x, dict)] if isinstance(tasks, list) else []
            _log(log, {"task": "-", "type": "-", "model": "sonnet", "attempt": split_round, "cost": res["cost"]},
                 "split_unusable", f"{bad} | checks: {shown}"[:500])
            if split_round == 2:
                return reject(f"task split unusable: {bad} (checks: {shown})"[:1500])
            reason = (f"\n\nA previous split was unusable: {bad}. Each check is plain arguments to {runner.RUN_TESTS}: "
                      f"file paths, test ids and -k/-m words, no shell characters ;&|`$<>(){{}}\\ (it was: {shown})")[:1500]
            continue
        Path(c.repo, ".sdlc", t.key, "tasks.json").write_text(json.dumps(tasks, indent=2))
        repro_files = _repro_files(wt)
        repro_lines = _repro_lines(wt)
        broken = _broken(wt, tasks, c.test_cmd, repro_args)  # tests already failing on the untouched code
        replan = None  # (task, log result, reason for the planner)
        tests_edited = set()  # existing test files whose lines a kept task changed: a human checks these
        for task in tasks:
            # add-test: the test does not exist yet, and some runners exit 0 on "no tests" (sympy's bin/test);
            # the reviewer sees the check output and rejects a run of zero tests
            # a check on a test file the task edits passes before the edit by design: review + pass-after guard it
            if (task["type"] != "add-test" and not _creates_test_file(wt, task["check"])
                    and not _check_files(task["check"]) & set(task["files"])
                    and runner.run_tests(wt, shlex.split(task["check"]), c.test_cmd)[0] == 0):
                replan = (task, "vacuous_check", f"task {task['id']}'s check `{task['check']}` already passes before "
                          "any change, so it proves nothing (it may select no tests). Every check must fail now and "
                          "pass only after its task.")
                break
            model, tags, prev, done = models.start(task["type"], task.get("tags", [])), task.get("tags", []), "", False
            while model and not done and not replan:
                blocked, scopes = 0, []  # scopes: extra files each attempt touched, when it went out of scope
                for attempt in (1, 2):
                    if cancelled():
                        return c.store.get(t.key)
                    if over_cap(c, t.key):
                        return reject(f"ticket spend cap ${SPEND_CAP} reached during task {task['id']}")
                    prompt = WORK.format(goal=task["goal"], files=", ".join(task["files"]), run=runner.RUN_TESTS,
                                         check=task["check"], prev=prev) + _broken_note(broken, task)
                    r = c.agent(wt, prompt, tools=TOOLS_WORK, model=model, budget_usd=c.budget_usd,
                                timeout=600 if model.startswith("gw:") else 1200,
                                on_start=lambda pid: c.store.set_run(t.key, pid))
                    c.store.set_run(t.key, None)
                    c.costs.append(r["cost"] or 0.0)
                    entry = {"task": task["id"], "type": task["type"], "model": model, "attempt": attempt, "cost": r["cost"]}
                    if cancelled():
                        return c.store.get(t.key)
                    if r.get("routing_fail"):
                        _log(log, entry, "routing_fail", r["text"][-200:])
                        runner.discard(wt)
                        break  # model unusable: next rung, no retry
                    files = runner.changed(wt)
                    # the repro test file may gain tests (it is often the file a new test belongs in), but the
                    # repro test itself must not change. Older tests in that file may change when the task lists
                    # the file (a contract change, flagged to the reviewer and a human); if not, the edit counts
                    # as an extra file, so a repeat re-splits the task
                    old = _edited_tests(wt, [f for f in files if f in repro_files])
                    repro_hit = [f for f in old if _removes(wt, f, repro_lines)]
                    extra = [f for f in files if f not in task["files"] and f not in repro_files] + [
                        f for f in old if f not in repro_hit and f not in task["files"]]
                    bad = extra + repro_hit
                    result, why = None, ""
                    if r["out"] is None and r["text"].startswith(("no reply:", "timed out after")):
                        # looped to the turn cap or hung: not a refusal, and a retry on the same model rarely
                        # helps (3 of 24 on SWE-bench Pro), so go straight to the next rung
                        result = "no_reply" if r["text"].startswith("no reply:") else "timeout"
                        _log(log, entry, result, r["text"][:500])
                        runner.discard(wt)
                        prev = f"\nA previous attempt on another model did not finish ({result})."
                        break
                    elif (r["out"] or {}).get("status") != "done" and not (
                            # agents often stop over the old failures they were told to leave: if those are the
                            # check's only failures, the change goes on to review as if done
                            broken and files and not bad
                            and _excuse(*runner.run_tests(wt, shlex.split(task["check"]), c.test_cmd), broken, task)[0] == 0):
                        result, why = "blocked", (r["out"] or {}).get("why") or r["text"][-300:]
                    elif not files:
                        result, why = "no_change", "no file changed"
                    elif bad:
                        scopes.append(sorted(extra))
                        result, why = "scope", "changed files outside the task (or the repro test): " + ", ".join(bad)
                    else:
                        rc, tail = runner.run_tests(wt, shlex.split(task["check"]), c.test_cmd)
                        rc, tail = _excuse(rc, tail, broken, task)
                        if rc != 0:
                            result, why = "check_fail", "the check failed:\n" + tail[-800:]
                        else:
                            diff = diff_text(wt, files)
                            edited = _edited_tests(wt, files)
                            if edited:
                                diff = (f"NOTE: this change edits or removes lines of existing tests in: {', '.join(edited)}. "
                                        "Check each such edit against the goal.\n\n" + diff)
                            earlier = runner.git(wt, "diff", start, "HEAD", "--", *task["files"])
                            if earlier:
                                diff = (f"EARLIER TASKS OF THIS BUILD ALREADY CHANGED THESE FILES:\n{earlier[:8000]}\n\n"
                                        f"THIS TASK'S DIFF:\n{diff}")
                            ok, reasons, rc_cost = c.review(task["goal"], task["files"], ticket + diff + _after(wt, files), tail)
                            c.costs.append(rc_cost or 0.0)
                            if cancelled():  # a Jira edit during review: the worktree may be gone
                                return c.store.get(t.key)
                            if not ok:
                                result, why = "review_fail", "a reviewer rejected it: " + "; ".join(reasons)
                    if result:
                        blocked += result == "blocked"
                        _log(log, entry, result, why[:500])
                        runner.discard(wt)
                        prev = f"\nA previous attempt was rejected ({result}): {why[:800]}"
                        continue
                    tests_edited.update(_edited_tests(wt, files))
                    runner.commit(wt, f"task {task['id']}: {task['goal'][:60]} [{model}]")
                    _log(log, entry, "pass", "")
                    done = True
                    break
                if not done and blocked == 2 and model in ("sonnet", "opus"):
                    # a strong model refused twice: the task is wrong, not the model; climbing further only costs
                    replan = (task, "task_unworkable", f"task {task['id']} ({task['goal'][:120]}) could not be done on "
                              f"its own; the {model} agent said: {why[:400]}")
                elif not done and len(scopes) == 2 and scopes[0] and scopes[0] == scopes[1]:
                    # both attempts needed the same extra files: the split is wrong, a stronger model would be too
                    replan = (task, "scope_repeat", f"task {task['id']} ({task['goal'][:120]}) needs to change "
                              f"{', '.join(scopes[0])} too; every attempt did. Give the task every file it must change.")
                elif not done:
                    model = models.next_rung(model, tags)
            if replan:
                break
            if not done:
                return reject(f"task {task['id']} ({task['goal'][:80]}) failed on every model it could use")
        if replan is None:
            break
        bad_task, kind, why_text = replan
        _log(log, {"task": bad_task["id"], "type": bad_task["type"], "model": "-", "attempt": 0, "cost": None},
             kind, why_text[:500])
        runner.git(wt, "reset", "-q", "--hard", start)
        runner.git(wt, "clean", "-qfd")
        reason = f"\n\nA previous split was rejected: {why_text}"
    else:
        return reject(f"both task splits failed; last: {why_text[:300]}")

    changed_all = runner.git(wt, "diff", "--name-only", start, "HEAD").split()
    if repro_rec and all(is_test(f) or f.endswith("conftest.py") for f in changed_all):
        return reject("a bug fix must change app code, not only tests")
    for task in tasks:  # later tasks must not have broken earlier ones
        rc, tail = _excuse(*runner.run_tests(wt, shlex.split(task["check"]), c.test_cmd), broken, task)
        if rc != 0:
            return reject(f"task {task['id']}'s check fails after all tasks:\n{tail[-800:]}")
    if repro_rec:
        runner.write_wrapper(wt, c.test_cmd)
        v = record(t.key, repro_rec["cmd"], root=wt, name="verify.json")
        _sync_back(c, wt, t.key, "verify.json")
        if v["status"] != "passing":
            return reject(f"repro test still {v['status']}")
    sha = runner.git(wt, "rev-parse", "HEAD").strip()
    fire(t, "pr_opened")
    c.adapters["jira"].post(t.key, f"Build done in {len(tasks)} routed tasks: {sha[:10]} on {runner.branch(t.key)}. Gate B next."
                               + (f"\nExisting tests changed (check before merge): {', '.join(sorted(tests_edited))}" if tests_edited else ""))
    c.store.put(t)
    return t


SUMMARY = re.compile(r"^.*\b\d+ (?:passed|failed|errors?)\b.* in [\d.]+s\b.*$", re.M)
FAILED_ID = re.compile(r"^(?:FAILED|ERROR) (\S+::\S+)|^(\S+::\S+) (?:FAILED|ERROR)\b", re.M)


def _failures(out):
    """pytest ids that failed or errored in a run, or None when they cannot all be read (no summary line,
    a collection error, an id with spaces): then nothing is excused."""
    out = re.sub(r"\x1b\[[0-9;]*m", "", out)
    n = sum(int(k) for line in SUMMARY.findall(out) for k in re.findall(r"(\d+) (?:failed|errors?)\b", line))
    ids = {a or b for a, b in FAILED_ID.findall(out)}
    return ids if ids and len(ids) == n else None


def _broken(wt, tasks, test_cmd, repro_args) -> set:
    """Tests the tasks' checks select that already fail before any change (a broken test environment, say).
    One run of every check's whole files together: a check names tests that do not exist yet, and one unknown
    id makes pytest stop with nothing run. The repro test's file is never in it: that failure is the bug."""
    args = list(dict.fromkeys(a.split("::")[0] for task in tasks if task["type"] != "debug-failure"
                              for a in shlex.split(task["check"]) if not a.startswith("-") and Path(wt, a.split("::")[0]).exists()))
    if not args:
        return set()
    rc, out = runner.run_tests(wt, args, test_cmd)
    repro = _check_files(repro_args) if repro_args else set()
    return {i for i in (_failures(out) or ()) if i.split("::")[0] not in repro} if rc else set()


def _excuse(rc, out, broken, task):
    """A failing check passes when every failure was already failing before the build. Never for a
    debug-failure task, and never for a test the check names by id: those are what the task must fix."""
    if rc == 0 or task["type"] == "debug-failure":
        return rc, out
    f = _failures(out)
    if f and f <= broken - {a for a in shlex.split(task["check"]) if "::" in a}:
        return 0, out + ("\nIGNORED, already failing before this build and still failing: " + ", ".join(sorted(f))
                         + ". FAIL if the goal is to make any of them pass.")
    return rc, out


def _broken_note(broken, task):
    mine = sorted(i for i in broken if i.split("::")[0] in _check_files(task["check"]))
    return ("\nThese tests already fail before any change and are not part of this task; leave them as they are: "
            + ", ".join(mine) + ". The check will still show them failing; that is expected and the runner ignores "
            "them. Do not edit them and do not report blocked over them: if only they fail, reply done.") if mine else ""


def _creates_test_file(wt, check) -> bool:
    """True if the check names a test file that does not exist yet: the task must create it, so the check
    cannot have passed before. (Runners like sympy's bin/test exit 0 when a file or test is missing.)"""
    for arg in shlex.split(check):
        path = arg.split("::")[0]
        if (path.endswith(".py") or "/" in path) and not arg.startswith("-") and not Path(wt, path).exists():
            return True
    return False


def _edited_tests(wt, files) -> list:
    """Test files that existed before this task and lost or changed lines in it (additions alone are fine)."""
    out = []
    for f in files:
        if is_test(f) and f in runner.git(wt, "ls-tree", "-r", "--name-only", "HEAD", "--", f).split("\n"):
            removed = [l for l in runner.git(wt, "diff", "HEAD", "--", f).splitlines() if l.startswith("-") and not l.startswith("---")]
            if removed:
                out.append(f)
    return out


def _after(wt, files, cap=15000) -> str:
    """Full text of the changed app files after the change, so the reviewer can check the goal against the code
    and not only the diff (a planner's goal once said to drop an import still used elsewhere in the file)."""
    out = ""
    for f in files:
        p = Path(wt, f)
        if not is_test(f) and p.is_file() and len(out) < cap:
            out += f"\n\nFULL FILE AFTER THE CHANGE: {f}\n" + p.read_text(errors="replace")[:cap - len(out)]
    return out


def _repro_lines(wt) -> set:
    """Lines the runner's repro commit added (stripped), to tell the repro test from older tests in its file."""
    sha = runner.git(wt, "log", "--format=%H", "--grep=^test: reproduce", "-1").strip()
    diff = runner.git(wt, "show", "--format=", sha).splitlines() if sha else []
    return {l[1:].strip() for l in diff if l.startswith("+") and not l.startswith("+++") and l[1:].strip()}


def _removes(wt, f, lines) -> bool:
    """True if this task's diff of f removes or changes one of these lines.
    shortcut: matches by text, so a repro line identical to an older line counts as repro (the safe side)."""
    return any(l.startswith("-") and not l.startswith("---") and l[1:].strip() in lines
               for l in runner.git(wt, "diff", "HEAD", "--", f).splitlines())


def _check_files(check) -> set:
    return {a.split("::")[0] for a in shlex.split(check) if not a.startswith("-")}


def _log(path, entry, result, why):
    with open(path, "a") as f:
        f.write(json.dumps({**entry, "result": result, "why": why, "at": datetime.now(timezone.utc).isoformat()}) + "\n")
