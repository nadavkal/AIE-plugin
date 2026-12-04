"""Per-ticket git worktree and the headless Claude agent run inside it.

The agent gets Read/Glob/Grep/Edit/Write (plus Agent for the verifier) and exactly one shell command,
./.sdlc/run-tests. Everything else it might try through Bash is denied, and the runner checks each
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
            f.write("\n.sdlc/\n")
    write_wrapper(wt, test_cmd)
    return wt


def write_wrapper(wt, test_cmd):
    """(Re)write ./.sdlc/run-tests. Called again right before every runner-side test run, so an agent
    that rewrote the wrapper cannot fake the repro or verify records."""
    wrapper = Path(wt, ".sdlc", "run-tests")
    wrapper.parent.mkdir(exist_ok=True)
    wrapper.write_text(f'#!/bin/sh\nexec {test_cmd} "$@"\n')
    wrapper.chmod(0o755)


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


def run_agent(wt, prompt, *, tools, budget_usd=2.0, timeout=1800, on_start=None) -> dict:
    """One headless Claude run in the worktree. Returns {"out": parsed final JSON or None, "text", "cost"}."""
    allowed = [t for t in tools if t != "Bash"] + ([f"Bash({RUN_TESTS}:*)"] if "Bash" in tools else [])
    cmd = ["claude", "-p", "--model", MODEL, "--output-format", "json", "--plugin-dir", str(PLUGIN_ROOT),
           "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence",
           "--permission-mode", "acceptEdits", "--tools", *tools, "--allowedTools", *allowed,
           "--max-budget-usd", str(budget_usd)]
    env = {**os.environ, "AIE_SANDBOX": "1"}  # turns on hooks/sandbox_guard.py for this run only
    p = subprocess.Popen(cmd, cwd=wt, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, start_new_session=True, env=env)
    if on_start:
        on_start(p.pid)
    try:
        stdout, stderr = p.communicate(prompt, timeout=timeout)
    except subprocess.TimeoutExpired:
        kill(p.pid)
        p.communicate()
        return {"out": None, "text": f"timed out after {timeout}s", "cost": 0.0}
    try:
        res = json.loads(stdout)
    except json.JSONDecodeError:
        return {"out": None, "text": f"exit {p.returncode}: {(stdout + stderr)[-500:]}", "cost": 0.0}
    text = res.get("result") or ""
    found = re.findall(r"\{.*\}", text, re.S)
    try:
        out = json.loads(found[-1]) if found else None
    except json.JSONDecodeError:
        out = None
    return {"out": out, "text": text, "cost": res.get("total_cost_usd", 0.0)}


def kill(pid):
    try:
        os.killpg(pid, signal.SIGTERM)  # the run has its own session: take its children too
    except (ProcessLookupError, PermissionError):
        pass


def run_tests(wt, args, test_cmd) -> int:
    write_wrapper(wt, test_cmd)
    return subprocess.run([RUN_TESTS, *args], cwd=wt, capture_output=True, text=True).returncode
