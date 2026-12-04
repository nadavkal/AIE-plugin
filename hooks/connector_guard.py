#!/usr/bin/env python3
"""PreToolUse guard for connector calls (AIE_CONNECTOR_TOOL set by orchestrator.adapters.connectors).
A connector call may use exactly one tool (plus ToolSearch to load its schema). Fetched ticket or
message text is untrusted, so a prompt-injected model cannot reach Gmail, Drive or anything else.
Inactive when the variable is unset. Exit 2 blocks."""
import json
import os
import sys


def main():
    allowed = os.environ.get("AIE_CONNECTOR_TOOL")
    if not allowed:
        return 0
    try:
        tool = json.load(sys.stdin).get("tool_name", "")
    except Exception:
        tool = ""
    ok = tool in (allowed, "ToolSearch")
    if os.environ.get("AIE_GUARD_LOG"):  # evidence for live checks: what the hook saw and decided
        with open(os.environ["AIE_GUARD_LOG"], "a") as f:
            f.write(f"{tool}\t{'allow' if ok else 'deny'}\n")
    if ok:
        return 0
    print(f"connector call is limited to {allowed}; {tool or 'this tool'} is blocked", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
