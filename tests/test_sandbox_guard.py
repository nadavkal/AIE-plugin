import json
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "sandbox_guard.py"


def call(root, tool, inp, sandbox="1"):
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": str(root), "tool_input": inp}
    env = {"CLAUDE_PROJECT_DIR": str(root), "PATH": "", "HOME": "/home/elsewhere"}
    if sandbox:
        env["AIE_SANDBOX"] = sandbox
    return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True,
                          text=True, env=env).returncode


@pytest.mark.parametrize("cmd", ["./.sdlc/run-tests", "./.sdlc/run-tests -q tests/test_a.py -k 'x'",
                                 "./.sdlc/run-tests sympy/polys/tests/test_polytools.py -k test_factor_terms"])
def test_wrapper_allowed(tmp_path, cmd):
    assert call(tmp_path, "Bash", {"command": cmd}) == 0


@pytest.mark.parametrize("cmd", ["touch x", "./.sdlc/run-tests; touch x", "./.sdlc/run-tests && rm -rf /",
                                 "./.sdlc/run-tests $(cat ~/.ssh/id_rsa)", "./.sdlc/run-tests | sh",
                                 "./.sdlc/run-tests > ../out", "cat ../../secret.txt", "./.sdlc/run-testsX"])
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
