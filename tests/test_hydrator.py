import json
import subprocess

from orchestrator.adapters.mock import mock_adapters
from orchestrator.hydrator.hydrate import add_answer, hydrate
from orchestrator.state.machine import Ticket

ISSUE = {"K-1": {"summary": "Crash on save", "description": "Saving an empty doc raises KeyError.",
                 "type": "Bug", "priority": "High", "reporter": "pm@x"}}


def repo(tmp_path):
    (tmp_path / "CLAUDE.md").write_text("Run tests: pytest")
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "CODEOWNERS").write_text("* @team")
    (tmp_path / ".claude" / "skills" / "api-security").mkdir(parents=True)
    (tmp_path / ".claude" / "skills" / "api-security" / "SKILL.md").write_text("x")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "first"],
                   cwd=tmp_path)
    return tmp_path


def frontmatter(text):
    lines = text.split("---")[1].strip().splitlines()
    return {k: json.loads(v) for k, v in (l.split(": ", 1) for l in lines)}


def test_intent_has_spec_frontmatter_and_context(tmp_path):
    r = repo(tmp_path)
    (r / ".sdlc").mkdir()
    (r / ".sdlc" / "config.json").write_text(json.dumps({"workload_type": "api"}))
    t = Ticket("K-1", threads={"slack": "slack-9"})
    text, scale = hydrate(t, mock_adapters(ISSUE, {"K-1": ["KeyError: 'title' at save.py:12"]}), r)
    fm = frontmatter(text)
    assert set(fm) == {"jira_key", "workload_type", "scale", "status", "correlation_id",
                       "clarification_channel", "clarification_thread_id"}
    assert (fm["workload_type"], fm["scale"], fm["status"], fm["clarification_thread_id"]) == ("api", "bug", "ingested", "slack-9")
    for needle in ("KeyError: 'title'", "Run tests: pytest", "* @team", "Skills: api-security", "first"):
        assert needle in text
    assert (r / ".sdlc" / "K-1" / "intent.md").read_text() == text
    assert json.loads((r / ".sdlc" / "active.json").read_text()) == {"jira_key": "K-1", "scale": "bug"}


def test_scale_and_workload_defaults(tmp_path):
    issues = {"E-1": {"type": "Epic"}, "S-1": {"type": "Story"}}
    a = mock_adapters(issues)
    assert hydrate(Ticket("E-1"), a, tmp_path)[1] == "system"
    text, scale = hydrate(Ticket("S-1"), a, tmp_path)  # not a git repo, no config: still works
    assert scale == "feature" and frontmatter(text)["workload_type"] == "unknown"


def test_answers_and_correlation_id_survive_rehydration(tmp_path):
    t = Ticket("K-1")
    a = mock_adapters(ISSUE)
    hydrate(t, a, tmp_path)
    add_answer(tmp_path, "K-1", 1, "slack", "Expected: save an empty doc with no error.")
    text, _ = hydrate(t, a, tmp_path)
    assert "Expected: save an empty doc" in text and frontmatter(text)["correlation_id"] == t.correlation_id
