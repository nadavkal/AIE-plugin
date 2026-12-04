import json
import subprocess
import sys
from pathlib import Path

import pytest

from orchestrator.repro import record

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "pre_edit_guard.py"


def edit(root, path, tool="Edit"):
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": str(root), "tool_input": {"file_path": path}}
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True,
                       env={"CLAUDE_PROJECT_DIR": str(root), "PATH": ""})
    return r.returncode, r.stderr


def bug(root, key="BUG-1"):
    (root / ".sdlc").mkdir(exist_ok=True)
    (root / ".sdlc" / "active.json").write_text(json.dumps({"jira_key": key, "scale": "bug"}))


def test_plain_edit_allowed(tmp_path):
    assert edit(tmp_path, "src/app.py")[0] == 0


@pytest.mark.parametrize("path", ["src/auth/x.py", "infra/main.tf", ".github/workflows/ci.yml", ".claude/hooks/g.py"])
def test_protected_path_blocked(tmp_path, path):
    code, err = edit(tmp_path, str(tmp_path / path), tool="Write")
    assert code == 2 and "protected" in err


def test_repo_config_overrides_globs(tmp_path):
    (tmp_path / ".sdlc").mkdir()
    (tmp_path / ".sdlc" / "config.json").write_text(json.dumps({"protected": ["payments/**"]}))
    assert edit(tmp_path, "payments/a.py")[0] == 2
    assert edit(tmp_path, "src/auth/x.py")[0] == 0


def test_path_traversal_into_protected_dir_blocked(tmp_path):
    assert edit(tmp_path, "src/../infra/x.tf")[0] == 2


def test_outside_project_is_not_judged(tmp_path):
    assert edit(tmp_path / "proj", str(tmp_path / "elsewhere" / "auth" / "x.py"))[0] == 0


def test_bug_blocks_app_code_until_failing_repro(tmp_path):
    bug(tmp_path)
    code, err = edit(tmp_path, "src/app.py")
    assert code == 2 and "failing regression test" in err
    assert edit(tmp_path, "tests/test_app.py")[0] == 0  # writing the test itself is allowed

    rec = record("BUG-1", [sys.executable, "-c", "import sys; sys.exit(1)"], root=tmp_path)
    assert rec["status"] == "failing"
    assert edit(tmp_path, "src/app.py")[0] == 0


def test_crashing_repro_does_not_count(tmp_path):
    bug(tmp_path)
    assert record("BUG-1", [sys.executable, "-c", "import sys; sys.exit(4)"], root=tmp_path)["status"] == "error"
    assert edit(tmp_path, "src/app.py")[0] == 2


def test_agent_cannot_write_repro_record(tmp_path):
    code, err = edit(tmp_path, ".sdlc/BUG-1/repro.json", tool="Write")
    assert code == 2 and "orchestrator/repro.py" in err


@pytest.mark.parametrize("path", [".sdlc/config.json", ".sdlc/active.json", ".sdlc/K-1/intent.md", ".sdlc/K-1/clarifications.md", ".sdlc/run-tests", ".sdlc/K-1/verify.json", ".sdlc/K-1/plan.md"])
def test_agent_cannot_edit_control_files(tmp_path, path):
    code, err = edit(tmp_path, path)
    assert code == 2 and "orchestrator" in err


def test_agent_may_write_spec(tmp_path):
    assert edit(tmp_path, ".sdlc/K-1/spec.md")[0] == 0


def test_repro_script_runs_from_any_directory(tmp_path):
    bug(tmp_path)
    err = edit(tmp_path, "src/app.py")[1]
    cmd = err.split("`")[1].replace("<test cmd>", "").split()  # the exact command the agent is told to run
    cmd = cmd + [sys.executable, "-c", "import sys; sys.exit(1)"]
    r = subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True)
    assert r.stdout.strip() == "failing", r.stderr
    assert edit(tmp_path, "src/app.py")[0] == 0


def test_bad_input_fails_closed(tmp_path):
    r = subprocess.run([sys.executable, str(HOOK)], input="not json", capture_output=True, text=True)
    assert r.returncode == 2
