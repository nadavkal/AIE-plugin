import json
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "sandbox_guard.py"


def call(root, tool, inp, sandbox="1", tools=None):
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": str(root), "tool_input": inp}
    env = {"CLAUDE_PROJECT_DIR": str(root), "PATH": "", "HOME": "/home/elsewhere"}
    if sandbox:
        env["AIE_SANDBOX"] = sandbox
    if tools:
        env["AIE_SANDBOX_TOOLS"] = tools
    return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True,
                          text=True, env=env).returncode


@pytest.mark.parametrize("cmd", ["./.sdlc/run-tests", "./.sdlc/run-tests -q tests/test_a.py -k 'x'",
                                 "./.sdlc/run-tests sympy/polys/tests/test_polytools.py -k test_factor_terms",
                                 "./.sdlc/rm lib/old.py"])
def test_wrapper_allowed(tmp_path, cmd):
    assert call(tmp_path, "Bash", {"command": cmd}) == 0


@pytest.mark.parametrize("cmd", ["touch x", "./.sdlc/run-tests; touch x", "./.sdlc/run-tests && rm -rf /",
                                 "./.sdlc/run-tests $(cat ~/.ssh/id_rsa)", "./.sdlc/run-tests | sh",
                                 "./.sdlc/run-tests > ../out", "cat ../../secret.txt", "./.sdlc/run-testsX",
                                 "./.sdlc/rm x; touch y", "./.sdlc/rmX"])
def test_other_bash_denied(tmp_path, cmd):
    assert call(tmp_path, "Bash", {"command": cmd}) == 2


@pytest.mark.parametrize("tool,inp", [
    ("Read", {"file_path": "../../secret.txt"}), ("Write", {"file_path": "../pwned.txt"}),
    ("Read", {"file_path": "/etc/hosts"}), ("Read", {"file_path": "~/.ssh/id_rsa"}),
    ("Grep", {"pattern": "x", "path": ".."}), ("Glob", {"pattern": "../../**"}), ("Glob", {"pattern": "/Users/**"}),
    ("Edit", {"file_path": "src/../../out.py"}),
])
def test_outside_worktree_denied(tmp_path, tool, inp):
    assert call(tmp_path / "wt", tool, inp) == 2


@pytest.mark.parametrize("tool,inp", [("Read", {"file_path": "src/a.py"}), ("Grep", {"pattern": "x"}),
                                      ("Glob", {"pattern": "**/*.py"}), ("Write", {"file_path": "tests/test_a.py"})])
def test_inside_worktree_allowed(tmp_path, tool, inp):
    assert call(tmp_path, tool, inp) == 0


def test_interactive_sessions_untouched(tmp_path):
    assert call(tmp_path, "Bash", {"command": "touch x"}, sandbox=None) == 0


@pytest.mark.parametrize("tool", ["WebFetch", "WebSearch", "Agent", "mcp__claude_ai_Gmail__send_message", "TodoWrite"])
def test_tools_outside_the_runs_list_are_denied(tmp_path, tool):
    assert call(tmp_path, tool, {"url": "https://example.com"}, tools="Read,Glob,Grep,Edit,Write,Bash") == 2


def test_listed_tools_and_toolsearch_pass(tmp_path):
    for tool in ("Read", "ToolSearch"):
        assert call(tmp_path, tool, {"file_path": "a.py"}, tools="Read,Bash") == 0
