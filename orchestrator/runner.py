"""Per-ticket git worktree and the headless Claude agent run inside it.

The agent gets Read/Glob/Grep/Edit/Write (plus Agent for the verifier) and exactly one shell command,
./.sdlc/run-tests, plus ./.sdlc/rm to delete a tracked file. Everything else it might try through Bash is denied, and the runner checks each
phase's diff itself, because the edit hook only sees Write/Edit.
"""
import json
import os
import re
import shutil
import signal
import subprocess
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
MODEL = "sonnet"
RUN_TESTS = "./.sdlc/run-tests"
RM = "./.sdlc/rm"  # the agent's only way to delete a file: git rm, so tracked files inside the worktree only
LIMIT = re.compile(r"usage limit|rate limit|limit reached|429", re.I)
TEST_TIMEOUT = 900  # runner-side test runs (repro, checks, verify)


def _safe(key):
    return re.sub(r"[^A-Za-z0-9._-]", "-", key)


def git(repo, *args, check=True) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=check).stdout


def worktree_path(repo, key) -> Path:
    repo = Path(repo).resolve()
    return repo.parent / ".aie-worktrees" / f"{repo.name}-{_safe(key)}"


def branch(key):
    return f"aie/{_safe(key)}"


def create_worktree(repo, key, test_cmd) -> Path:
    """Worktree on aie/<KEY> from HEAD. .sdlc/ is git-excluded so pipeline files never reach a commit."""
    wt = worktree_path(repo, key)
    if not wt.exists():
        wt.parent.mkdir(parents=True, exist_ok=True)
        git(repo, "worktree", "add", "-q", "-b", branch(key), str(wt), "HEAD")
    exclude = Path(git(repo, "rev-parse", "--git-common-dir").strip())
    exclude = (exclude if exclude.is_absolute() else Path(repo, exclude)) / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    if ".sdlc/" not in (exclude.read_text() if exclude.exists() else ""):
        with open(exclude, "a") as f:
            f.write("\n.sdlc/\n__pycache__/\n*.pyc\n")  # test runs leave bytecode; never commit it
    write_wrapper(wt, test_cmd)
    return wt


def write_wrapper(wt, test_cmd):
    """(Re)write ./.sdlc/run-tests. Called again right before every runner-side test run, so an agent
    that rewrote the wrapper cannot fake the repro or verify records."""
    wrapper = Path(wt, ".sdlc", "run-tests")
    wrapper.parent.mkdir(exist_ok=True)
    # env -i: tests the agent wrote never see the agent's environment (gateway token, API keys)
    wrapper.write_text(f'#!/bin/sh\nexec env -i PATH="$PATH" HOME="$HOME" PYTHONDONTWRITEBYTECODE=1 {test_cmd} "$@"\n')
    wrapper.chmod(0o755)
    rm = Path(wt, ".sdlc", "rm")
    rm.write_text('#!/bin/sh\nexec git rm -qf -- "$@"\n')  # no -r: files only
    rm.chmod(0o755)


def remove_worktree(repo, key):
    wt = worktree_path(repo, key)
    git(repo, "worktree", "remove", "--force", str(wt), check=False)
    shutil.rmtree(wt, ignore_errors=True)
    git(repo, "worktree", "prune", check=False)
    git(repo, "branch", "-D", branch(key), check=False)


def changed(wt) -> list[str]:
    """Uncommitted paths in the worktree, tracked or new (.sdlc/ is excluded)."""
    out = git(wt, "status", "--porcelain", "-uall")
    return [line[3:].split(" -> ")[-1].strip('"') for line in out.splitlines() if line.strip()]


def discard(wt):
    git(wt, "reset", "-q", "--hard")
    git(wt, "clean", "-qfd")  # -x not given: excluded .sdlc/ survives


def commit(wt, message) -> str:
    git(wt, "add", "-A")
    git(wt, "-c", "user.name=aie-runner", "-c", "user.email=aie-runner@localhost", "commit", "-q", "-m", message)
    return git(wt, "rev-parse", "HEAD").strip()


GATEWAY_FAIL = re.compile(r"model_not_found|unrecognized_model|unknown model|ECONNREFUSED|API Error:?\s*(401|403|404)\b", re.I)


class UsageLimit(RuntimeError):
    """The Claude account hit a usage or rate limit."""


def run_agent(wt, prompt, *, tools, model=MODEL, budget_usd=2.0, timeout=1800, max_turns=40, on_start=None) -> dict:
    """One headless Claude Code run in the worktree, on a Claude model or (name "gw:<id>") a 9Router model.
    Returns {"out": final JSON or None, "text", "cost": USD or None, "routing_fail": bool, "model"}."""
    from orchestrator import models  # late import: models reads routing.json
    m = models.resolve(model)
    allowed = [t for t in tools if t != "Bash"] + ([f"Bash({RUN_TESTS}:*)", f"Bash({RM}:*)"] if "Bash" in tools else [])
    cmd = ["claude", "-p", "--model", m["model"], "--output-format", "json", "--plugin-dir", str(PLUGIN_ROOT),
           "--setting-sources", "", "--strict-mcp-config", "--max-turns", str(max_turns),
           "--permission-mode", "acceptEdits", "--tools", *tools, "--allowedTools", *allowed]
    if not os.environ.get("AIE_KEEP_SESSIONS"):  # debug: keep the agent's transcript in ~/.claude/projects
        cmd.append("--no-session-persistence")
    key = None
    if m["backend"] == "gateway":
        key = models.gateway_key()
        env = {k: os.environ[k] for k in ("HOME", "USER", "PATH", "TMPDIR", "LANG", "AIE_GUARD_LOG") if k in os.environ}
        env.update(ANTHROPIC_BASE_URL=m["gateway"], ANTHROPIC_AUTH_TOKEN=key, ANTHROPIC_API_KEY="",
                   CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY="1", CLAUDE_CODE_GATEWAY_HINT_HEADERS="1")
        # --max-budget-usd assumes Claude prices; max turns + timeout cap gateway runs instead
    else:
        env = dict(os.environ)
        cmd += ["--max-budget-usd", str(budget_usd)]
    env["AIE_SANDBOX"] = "1"  # turns on hooks/sandbox_guard.py for this run only
    env["AIE_SANDBOX_TOOLS"] = ",".join(tools)  # and denies every tool not in this run's list
    p = subprocess.Popen(cmd, cwd=wt, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, start_new_session=True, env=env)
    if on_start:
        on_start(p.pid)
    redact = (lambda t: t.replace(key, "[redacted]")) if key else (lambda t: t)
    base = {"out": None, "cost": None, "routing_fail": False, "model": model}
    try:
        stdout, stderr = p.communicate(prompt, timeout=timeout)
    except subprocess.TimeoutExpired:
        kill(p.pid)
        p.communicate()
        return {**base, "text": f"timed out after {timeout}s"}
    try:
        res = json.loads(stdout)
    except json.JSONDecodeError:
        text = redact((stdout + stderr)[-500:])
        if m["backend"] == "claude" and LIMIT.search(text):
            raise UsageLimit(text[:300])
        return {**base, "text": f"exit {p.returncode}: {text}", "routing_fail": bool(GATEWAY_FAIL.search(text))}
    text = redact(res.get("result") or "")
    if res.get("is_error") and m["backend"] == "claude" and (res.get("api_error_status") == 429 or LIMIT.search(text)):
        raise UsageLimit(text[:300])  # every later run would fail the same way: stop instead of logging rejects
    if res.get("is_error") and (res.get("api_error_status") in (401, 403, 404) or GATEWAY_FAIL.search(text)):
        return {**base, "text": text, "routing_fail": True}
    if not text:  # e.g. a max-turns stop: claude -p sends no result text, only the reason
        text = (f"no reply: {res.get('subtype')} after {res.get('num_turns')} turns"
                + (f", API error {res['api_error_status']}" if res.get("api_error_status") else "")
                + (f", {str(res['errors'])[:200]}" if res.get("errors") else ""))
    from orchestrator.llm import last_json
    out = last_json(text)
    u = res.get("usage") or {}
    if m["backend"] == "claude":
        cost = res.get("total_cost_usd")
    elif m.get("in") is not None:
        cost = (u.get("input_tokens", 0) * m["in"] + u.get("output_tokens", 0) * m["out"]) / 1e6
    else:
        cost = None  # subscription / combo model: no per-token price known
    return {**base, "out": out, "text": text, "cost": cost,
            "tokens": (u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0), u.get("output_tokens", 0))}


def kill(pid):
    try:
        os.killpg(pid, signal.SIGTERM)  # the run has its own session: take its children too
    except (ProcessLookupError, PermissionError):
        pass


def run_tests(wt, args, test_cmd) -> tuple[int, str]:
    """Runner-side test run through a freshly written wrapper. Returns (exit code, full output)."""
    write_wrapper(wt, test_cmd)
    try:
        r = subprocess.run([RUN_TESTS, *args], cwd=wt, capture_output=True, text=True, timeout=TEST_TIMEOUT)
    except subprocess.TimeoutExpired:
        return 124, f"test run timed out after {TEST_TIMEOUT}s"
    return r.returncode, r.stdout + r.stderr  # whole output: routed reads every failed test id
