import json
from datetime import timedelta

from orchestrator import pipeline
from orchestrator.adapters.mock import mock_adapters
from orchestrator.repro import record
from orchestrator.state.machine import S
from orchestrator.state.store import Store

ISSUES = {"F-1": {"summary": "Export", "description": "Add CSV export.", "type": "Story"},
          "B-1": {"summary": "Crash", "description": "save() raises KeyError on empty doc; expect no error.", "type": "Bug"},
          "P-1": {"summary": "Outage", "description": "Checkout broken.", "type": "Story", "priority": "P1"}}
Q = {"text": "Which columns?", "options": ["all", "visible"], "default": "visible", "kind": "product"}


def scanner(clear_after_answer=True):
    """Fake judge: unclear until an answer shows up in the intent."""
    calls = []

    def scan(text, scale):
        calls.append(scale)
        answered = "answer (" in text
        if answered and clear_after_answer:
            return {"clear": True, "missing": [], "questions": []}, 0.0
        return {"clear": False, "missing": ["columns"], "questions": [Q]}, 0.0
    scan.calls = calls
    return scan


def ctx(tmp_path, scan, **kw):
    return pipeline.Ctx(Store(tmp_path / "s.db"), mock_adapters(ISSUES), tmp_path, scan, **kw)


def test_ask_then_resume_from_a_fresh_process(tmp_path):
    t = pipeline.ticket_ready(ctx(tmp_path, scanner()), "F-1")
    assert t.state == S.WAITING_FOR_HUMAN and t.rounds == 1
    thread = t.threads["slack"]

    c2 = ctx(tmp_path, scanner())  # new Store connection + new adapters: nothing kept in memory
    t2 = pipeline.reply(c2, thread, "visible only")
    assert t2.state == S.READY_FOR_PLAN
    assert c2.adapters["jira"].posts[0][2].startswith("Answer from Slack")  # mirrored to Jira
    intent = (tmp_path / ".sdlc" / "F-1" / "intent.md").read_text()
    assert "visible only" in intent and 'status: "ready_for_plan"' in intent


def test_duplicate_ready_event_does_not_ask_twice(tmp_path):
    c = ctx(tmp_path, scanner())
    pipeline.ticket_ready(c, "F-1")
    pipeline.ticket_ready(c, "F-1")
    assert len(c.adapters["slack"].posts) == 1


def test_unknown_thread_and_late_reply_are_ignored(tmp_path):
    c = ctx(tmp_path, scanner())
    assert pipeline.reply(c, "nope", "x") is None
    t = pipeline.ticket_ready(c, "F-1")
    th = t.threads["slack"]
    pipeline.reply(c, th, "visible")
    late = pipeline.reply(c, th, "actually all")  # recorded, but no second evaluation
    assert late.state == S.READY_FOR_PLAN and len(c.scan.calls) == 2


def test_round_cap_goes_to_needs_clarification(tmp_path):
    c = ctx(tmp_path, scanner(clear_after_answer=False))
    t = pipeline.ticket_ready(c, "F-1")
    t = pipeline.reply(c, t.threads["slack"], "no idea")
    assert t.state == S.WAITING_FOR_HUMAN and t.rounds == 2
    t = pipeline.reply(c, t.threads["slack"], "still no idea")
    assert t.state == S.NEEDS_CLARIFICATION and c.adapters["jira"].status["F-1"] == "Needs Clarification"
    assert len(c.scan.calls) == 3  # no fourth paid call


def test_clear_bug_waits_for_agent_repro_then_passes(tmp_path):
    clear = lambda text, scale: ({"clear": True, "missing": [], "questions": []}, 0.0)
    c = ctx(tmp_path, clear)
    t = pipeline.ticket_ready(c, "B-1")
    assert t.state == S.GATE_A_EVAL and not c.adapters["slack"].posts  # nobody asked the reporter
    assert json.loads((tmp_path / ".sdlc" / "active.json").read_text())["scale"] == "bug"

    import sys
    record("B-1", [sys.executable, "-c", "raise SystemExit(1)"], root=tmp_path)
    t.state = S.INGESTED  # ponytail: slice 3 runner owns this re-entry; simulate it here
    c.store.put(t)
    assert pipeline.ticket_ready(c, "B-1").state == S.READY_FOR_PLAN


def test_tick_reminds_once_then_expires(tmp_path):
    c = ctx(tmp_path, scanner())
    t = pipeline.ticket_ready(c, "F-1")
    t0 = t.entered_at
    assert pipeline.tick(c, t0 + timedelta(hours=1)) == []
    assert pipeline.tick(c, t0 + timedelta(hours=25)) == [("F-1", "remind")]
    assert pipeline.tick(c, t0 + timedelta(hours=26)) == []
    c.adapters["jira"].labels["F-1"] = {"ai-ready"}
    assert pipeline.tick(c, t0 + timedelta(hours=48)) == [("F-1", "expire")]
    assert c.store.get("F-1").state == S.NEEDS_CLARIFICATION
    assert c.adapters["jira"].status["F-1"] == "Needs Clarification" and c.adapters["jira"].labels["F-1"] == set()
    assert pipeline.tick(c, t0 + timedelta(days=9)) == []


def test_p1_escalates_to_oncall(tmp_path):
    c = ctx(tmp_path, scanner())
    t = pipeline.ticket_ready(c, "P-1")  # P1 comes from the Jira priority
    assert pipeline.tick(c, t.entered_at + timedelta(hours=1)) == [("P-1", "escalate")]
    assert any(k == "oncall" for k, _, _ in c.adapters["slack"].posts)


Q2 = {"text": "Steps?", "options": ["will add", "n/a"], "default": "will add", "kind": "repro"}


def split_scanner():
    """Unclear until both channels have answered; asks one Slack and one Jira question."""
    def scan(text, scale):
        if text.count("answer (") >= 2:
            return {"clear": True, "missing": [], "questions": []}, 0.0
        return {"clear": False, "missing": ["x"], "questions": [Q, Q2]}, 0.0
    return scan


def test_split_batch_waits_for_every_thread(tmp_path):
    c = ctx(tmp_path, split_scanner())
    t = pipeline.ticket_ready(c, "F-1")
    assert set(t.threads) == {"slack", "jira"}
    t = pipeline.reply(c, t.threads["slack"], "1. visible")
    assert t.state == S.WAITING_FOR_HUMAN  # Jira question still open: no paid scan, no round burned
    pipeline.tick(c, t.entered_at + timedelta(hours=25))
    assert [p for p in c.adapters["slack"].posts if "Reminder" in p[2]] == []  # answered thread not nagged
    t = pipeline.reply(c, t.threads["jira"], "2. click save")
    assert t.state == S.READY_FOR_PLAN


def test_reply_to_an_earlier_round_is_recorded_not_resumed(tmp_path):
    c = ctx(tmp_path, scanner(clear_after_answer=False))
    t = pipeline.ticket_ready(c, "F-1")
    old = t.threads["slack"]
    t = pipeline.reply(c, old, "first answer")  # round 2 opens
    assert t.rounds == 2
    t2 = pipeline.reply(c, old, "late extra detail")  # must not crash or resume
    assert t2.state == S.WAITING_FOR_HUMAN and t2.rounds == 2
    assert "late extra detail" in (tmp_path / ".sdlc" / "F-1" / "clarifications.md").read_text()


def test_needs_clarification_reopens_on_ai_ready(tmp_path):
    c = ctx(tmp_path, scanner(clear_after_answer=False))
    t = pipeline.ticket_ready(c, "F-1")
    t = pipeline.reply(c, t.threads["slack"], "a")
    t = pipeline.reply(c, t.threads["slack"], "b")
    assert t.state == S.NEEDS_CLARIFICATION
    c.scan = scanner()  # reporter rewrote the ticket; answers already on file now satisfy the judge
    assert pipeline.ticket_ready(c, "F-1").state == S.READY_FOR_PLAN
