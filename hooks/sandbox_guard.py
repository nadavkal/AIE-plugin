#!/usr/bin/env python3
"""PreToolUse sandbox for pipeline agent runs (AIE_SANDBOX=1, set by orchestrator.runner).
Interactive sessions are untouched. In a runner session:
- Bash: only `./.sdlc/run-tests <args>` or `./.sdlc/rm <file>` (git rm), with no shell operators.
- File tools: only paths inside the project (the ticket's worktree).
CLI tool limits proved not to hold in headless runs, so this hook is the enforcement. Exit 2 blocks."""
import json
import os
import re
import sys
from pathlib import Path

SECRETS = re.compile(r"(^|/)(\.env(\..*)?|.*\.pem|.*\.key|id_[a-z0-9]+|\.netrc|\.npmrc|\.pypirc|credentials[^/]*|secrets?)(/|$)", re.I)
ALLOWED_BASH = re.compile(r"\./\.sdlc/(run-tests|rm)(?: [^;&|`$<>(){}\\\n\r]*)?")


def check(tool, inp, root: Path, allowed=None):
    if allowed is not None and tool not in allowed and tool != "ToolSearch":
        return f"{tool} is not available to this pipeline agent"
    if tool == "Bash":
        cmd = (inp.get("command") or "").strip()
        return None if ALLOWED_BASH.fullmatch(cmd) else f"only `./.sdlc/run-tests <args>` or `./.sdlc/rm <file>` may run here, not: {cmd[:80]}"
    paths = [inp.get(k) for k in ("file_path", "notebook_path", "path") if inp.get(k)]
    pattern = inp.get("pattern") if tool == "Glob" else None
    if pattern and (pattern.startswith("/") or ".." in Path(pattern).parts or pattern.startswith("~")):
        return f"glob must stay inside the worktree: {pattern}"
    for p in paths:
        p = Path(os.path.expanduser(p))
        full = (p if p.is_absolute() else root / p).resolve()
        if full != root and root not in full.parents:
            return f"{p} is outside the ticket worktree"
        if SECRETS.search(full.relative_to(root).as_posix()):
            return f"{p} looks like a secret; pipeline agents may not open it"
    return None


def main():
    if os.environ.get("AIE_SANDBOX") != "1":
        return 0
    try:
        data = json.load(sys.stdin)
        root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or ".").resolve()
        tools = os.environ.get("AIE_SANDBOX_TOOLS")  # the run's own tool list, set by orchestrator.runner
        allowed = set(tools.split(",")) if tools else None
        reason = check(data.get("tool_name", ""), data.get("tool_input") or {}, root, allowed)
    except Exception as e:  # fail closed
        reason = f"sandbox_guard error: {e}"
    if os.environ.get("AIE_GUARD_LOG"):  # evidence for live checks
        with open(os.environ["AIE_GUARD_LOG"], "a") as f:
            f.write(f"{(locals().get('data') or {}).get('tool_name', '?')}\t{'deny' if reason else 'allow'}\n")
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
