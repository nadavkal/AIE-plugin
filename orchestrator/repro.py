"""Record a regression-test run for a bug ticket. The edit guard trusts only this file, not the agent's word.

Usage: python -m orchestrator.repro KEY -- <test command...>
"""
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


def record(key, cmd, root=".", name="repro.json") -> dict:
    try:
        r = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        r = subprocess.CompletedProcess(cmd, 124, "", "timed out after 900s")
    # Exit 1 = tests ran and failed (pytest/unittest). Other non-zero = crash or collection error, not a repro.
    status = {0: "passing", 1: "failing"}.get(r.returncode, "error")
    rec = {"jira_key": key, "cmd": cmd, "exit_code": r.returncode, "status": status,
           "at": datetime.now(timezone.utc).isoformat(), "tail": (r.stdout + r.stderr)[-2000:]}
    out = Path(root, ".sdlc", key, name)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rec, indent=2))
    return rec


if __name__ == "__main__":
    if len(sys.argv) < 4 or sys.argv[2] != "--":
        sys.exit(__doc__)
    print(record(sys.argv[1], sys.argv[3:])["status"])
