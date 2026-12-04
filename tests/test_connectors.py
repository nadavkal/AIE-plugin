import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from orchestrator import pipeline
from orchestrator.adapters.connectors import ATL, SLACK, ConnectorJira, ConnectorSlack, GhGitHub
from orchestrator.adapters.mock import mock_adapters
from orchestrator.state.machine import S
from orchestrator.state.store import Store
from tests.test_pipeline import ISSUES, scanner

GUARD = Path(__file__).resolve().parents[1] / "hooks" / "connector_guard.py"


class FakeCall:
    def __init__(self, *results):
        self.results, self.calls = list(results), []

    def __call__(self, tool, args, batch=False):
        self.calls.append((tool, args, batch))
        return self.results.pop(0)


def test_jira_get_issue_reads_raw_fields():
    raw = {"data": {"fields": {"summary": "Crash", "description": "**bold** text", "issuetype": {"name": "Bug"},
                               "priority": {"name": "High"}, "reporter": {"displayName": "Ann"}, "labels": ["ai-ready"]}}}
    assert ConnectorJira("c", FakeCall(raw)).get_issue("K-1") == {
        "summary": "Crash", "description": "**bold** text", "type": "Bug", "priority": "High", "reporter": "Ann", "labels": ["ai-ready"]}


def test_jira_post_builds_args_and_thread_id():
    f = FakeCall({"data": {"id": "1001"}})
    assert ConnectorJira("cloud-1", f).post("K-1", "Which columns?") == "jira:K-1:1001"
    assert f.calls == [(ATL + "addOrEditJiraIssueComment", {"cloudId": "cloud-1", "issueIdOrKey": "K-1",
                                                            "commentBody": "Which columns?", "contentFormat": "markdown"}, False)]


def test_jira_replies_are_comments_after_the_question_minus_our_own():
    f = FakeCall([{"data": {"comments": [{"id": "1000", "body": "old"}, {"id": "1001", "body": "Q?"},
                                         {"id": "1002", "body": "visible only"}, {"id": "1003", "body": "Reminder"}]}}])
    got = ConnectorJira("c", f).fetch_replies(["jira:K-1:1001"], own={"1001", "1003"})
    assert got == {"jira:K-1:1001": ["visible only"]}
    assert f.calls[0][2] is True  # one batched call for all issues


def test_jira_transition_by_name_and_label_removal_rewrites_labels():
    issue = {"data": {"fields": {"labels": ["ai-ready", "bug"]}}}
    f = FakeCall({}, issue, {})
    j = ConnectorJira("c", f)
    j.set_status("K-1", "Needs Clarification")
    j.remove_label("K-1", "ai-ready")
    assert f.calls[0][1]["transitionName"] == "Needs Clarification"
    assert f.calls[2] == (ATL + "editJiraIssue", {"cloudId": "c", "issueIdOrKey": "K-1", "fields": {"labels": ["bug"]}}, False)


def test_slack_post_in_thread_and_replies():
    f = FakeCall({"ts": "171.5"}, [{"messages": [{"ts": "171.1", "text": "Q"}, {"ts": "171.2", "text": "2. click save"},
                                                 {"ts": "171.5", "text": "Reminder"}]}])
    s = ConnectorSlack("C1", f)
    assert s.post("K", "reminder", thread="slack:C1:171.1") == "slack:C1:171.5"
    assert f.calls[0][1] == {"channel_id": "C1", "message": "reminder", "thread_ts": "171.1"}
    assert s.fetch_replies(["slack:C1:171.1"], own={"171.5"}) == {"slack:C1:171.1": ["2. click save"]}


def test_github_uses_gh_only_and_reads_every_page():
    runs = []

    def run(cmd, **kw):
        runs.append(cmd)
        if "-f" in cmd:
            return SimpleNamespace(stdout="555\n")
        lines = [{"id": 554, "body": "x"}, {"id": 555, "body": "Q"}, {"id": 556, "body": "use B"}]
        return SimpleNamespace(stdout="\n".join(json.dumps(x) for x in lines))
    g = GhGitHub("o/r", 7, run=run)
    th = g.post("K", "Q")
    assert th == "github:o/r#7:555" and runs[0][:2] == ["gh", "api"]
    assert g.fetch_replies([th]) == {th: ["use B"]}
    assert "--paginate" in runs[1] and ".[] | {id, body}" in runs[1]


def test_raw_results_come_from_the_stream_not_the_model():
    from orchestrator.adapters.connectors import _tool_results
    stream = "\n".join(json.dumps(e) for e in [
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "u1", "name": "T"}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "u1", "content": [{"type": "text", "text": '{"data": {"id": "9"}}'}]}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": '{"data": {"id": "FAKE"}}'}]}},
    ])
    assert _tool_results(stream, "T") == [{"data": {"id": "9"}}]


def guard(tool, allowed):
    env = {"PATH": "", **({"AIE_CONNECTOR_TOOL": allowed} if allowed else {})}
    return subprocess.run([sys.executable, str(GUARD)], input=json.dumps({"tool_name": tool}),
                          capture_output=True, text=True, env=env).returncode


@pytest.mark.parametrize("tool,code", [(ATL + "getJiraIssue", 0), ("ToolSearch", 0), ("Bash", 2),
                                       ("mcp__claude_ai_Gmail__send_message", 2), (ATL + "editJiraIssue", 2)])
def test_connector_guard_allows_one_tool(tool, code):
    assert guard(tool, ATL + "getJiraIssue") == code


def test_connector_guard_off_outside_connector_calls():
    assert guard("Bash", None) == 0


def test_poll_feeds_human_replies_and_ignores_our_own(tmp_path):
    c = pipeline.Ctx(Store(tmp_path / "s.db"), mock_adapters(ISSUES), tmp_path, scanner())
    t = pipeline.ticket_ready(c, "F-1")
    th = t.threads["slack"]
    assert pipeline.poll(c) == []
    c.adapters["slack"].human_says(th, "visible only")
    assert pipeline.poll(c) == [th]
    assert c.store.get("F-1").state == S.READY_FOR_PLAN
    assert th in c.store.own_ids() or th.rsplit(":", 1)[1] in c.store.own_ids()



def test_slack_markdown_read_is_parsed():
    from orchestrator.adapters.connectors import slack_messages
    md = ("=== Message from Ann <a@x> (U1) at 2026-12-04 ===\nMessage TS: 171.1\n> Which columns?\n> Reactions: eyes (1)\n\n"
          "=== Message from Bob <b@x> (U2) at 2026-12-04 ===\nMessage TS: 171.2\n> visible only\n>\n> thanks\n")
    assert slack_messages({"text": md}) == [{"ts": "171.1", "text": "Which columns?"}, {"ts": "171.2", "text": "visible only\n\nthanks"}]
    s = ConnectorSlack("C1", FakeCall([{"text": md}]))
    assert s.fetch_replies(["slack:C1:171.1"]) == {"slack:C1:171.1": ["visible only\n\nthanks"]}
