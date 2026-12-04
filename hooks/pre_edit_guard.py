#!/usr/bin/env python3
"""PreToolUse guard for Write/Edit: blocks protected paths, and app-code edits on a bug ticket
until a failing repro test is recorded in .sdlc/<KEY>/repro.json. Exit 2 blocks the tool call."""
import json
import os
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))
from orchestrator.policy import is_protected, load  # noqa: E402

REPRO = f"python3 {PLUGIN_ROOT / 'orchestrator' / 'repro.py'}"
CONTROL_FILES = {".sdlc/config.json", ".sdlc/active.json"}  # editing these would switch the guard off


def is_test(rel):
    parts = rel.split("/")
    name = parts[-1]
    return any(p in ("tests", "test") for p in parts[:-1]) or name.startswith("test_") or name.endswith("_test.py")


def check(rel, root: Path):
    if rel in CONTROL_FILES:
        return f"{rel} is pipeline control state; only the orchestrator changes it"
    if rel.startswith(".sdlc/") and rel.endswith("/repro.json"):
        return f"repro.json is written only by `{REPRO} <KEY> -- <test cmd>`"
    if rel.startswith(".sdlc/") and rel.endswith(("/intent.md", "/clarifications.md")):
        return f"{rel} records the reporter's words; only the orchestrator writes it"
    if is_protected(rel, load(root)["protected"]):
        return f"{rel} is a protected path; this change needs human approval"
    active = root / ".sdlc" / "active.json"
    if active.exists() and not rel.startswith(".sdlc/") and not is_test(rel):
        t = json.loads(active.read_text())
        if t.get("scale") == "bug":
            repro = root / ".sdlc" / t["jira_key"] / "repro.json"
            if not (repro.exists() and json.loads(repro.read_text()).get("status") == "failing"):
                return (f"bug {t['jira_key']}: write a failing regression test and record it with "
                        f"`{REPRO} {t['jira_key']} -- <test cmd>` before editing app code")
    return None


def main():
    try:
        data = json.load(sys.stdin)
        root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or ".").resolve()
        inp = data.get("tool_input") or {}
        path = inp.get("file_path") or inp.get("notebook_path")
        if not path:
            return 0
        p = Path(path)
        try:
            rel = (p if p.is_absolute() else root / p).resolve().relative_to(root).as_posix()
        except ValueError:
            return 0  # outside the project: not this policy's call
        reason = check(rel, root)
    except Exception as e:  # fail closed: a broken guard must not let edits through
        reason = f"pre_edit_guard error: {e}"
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
