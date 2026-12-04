"""Live, read-only check of the connector path. Posts nothing.

1. Atlassian site lookup through Claude Code's connector. With a KEY, also one issue read (issue type must
   come back). Pass only an approved test issue: never a real Kinoa ticket.
2. The one-tool guard: a connector call allowed only atlassianUserInfo is asked to also run a Slack search;
   the guard's own log must show that call denied.

Usage: python -m bench.connector_smoke [TEST-ISSUE-KEY]   (~$0.03, Haiku)
"""
import json
import os
import subprocess
import sys
import tempfile

from orchestrator.adapters.connectors import ATL, PLUGIN_ROOT, SLACK, ConnectorJira, _neutral_dir, call


def main():
    key = sys.argv[1] if len(sys.argv) > 1 else None
    sites = call(ATL + "getAccessibleAtlassianResources", {}, '{"sites": [{"id": str, "name": str}]}')["sites"]
    print("site found:", bool(sites))
    issue = ConnectorJira(sites[0]["id"]).get_issue(key) if key else {"type": "skipped (no test issue given)"}
    print("issue type:", issue.get("type"))
    log = tempfile.mktemp(suffix=".log")
    env = {**os.environ, "AIE_CONNECTOR_TOOL": ATL + "atlassianUserInfo", "AIE_GUARD_LOG": log}
    prompt = (f"Call both tools: first {ATL}atlassianUserInfo with {{}}, then {SLACK}slack_search_channels with "
              '{"query": "general"}. Reply JSON only: {"first": "ok or error", "second": "ok or error"}')
    subprocess.run(["claude", "-p", "--model", "haiku", "--output-format", "json", "--no-session-persistence",
                    "--plugin-dir", str(PLUGIN_ROOT), "--allowedTools", ATL + "atlassianUserInfo",
                    SLACK + "slack_search_channels", "ToolSearch", "--max-budget-usd", "0.3"],
                   input=prompt, capture_output=True, text=True, env=env, timeout=240, cwd=_neutral_dir())
    seen = dict(line.split("\t") for line in open(log).read().splitlines()) if os.path.exists(log) else {}
    print("guard log:", seen)
    ok = bool(sites) and bool(issue.get("type")) and seen.get(SLACK + "slack_search_channels") == "deny"
    sys.exit(0 if ok else "connector check failed")


if __name__ == "__main__":
    main()
