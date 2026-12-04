from datetime import timedelta

import pytest

from orchestrator.state.machine import S, TRANSITIONS, IllegalTransition, Ticket, due, fire, now
from orchestrator.state.store import Store


def walk(t, *events):
    for e in events:
        fire(t, e)
    return t.state


def test_happy_path_reaches_completed():
    t = Ticket("ENG-1")
    assert walk(t, "hydrate", "intent_drafted", "ready", "plan_accepted", "pr_opened",
                "auto_ship", "deployed", "healthy") == S.COMPLETED


def test_every_state_but_terminal_has_an_exit():
    sources = {s for s, _ in TRANSITIONS}
    assert set(S) - sources == {S.NEEDS_CLARIFICATION, S.COMPLETED}


def test_mid_build_jira_edit_rehydrates():
    t = Ticket("ENG-2")
    walk(t, "hydrate", "intent_drafted", "ready", "plan_accepted")
    assert fire(t, "issue_updated") == S.HYDRATING


def test_issue_updated_outside_build_is_illegal():
    t = Ticket("ENG-3")
    walk(t, "hydrate", "intent_drafted", "ready")
    with pytest.raises(IllegalTransition):
        fire(t, "issue_updated")


def test_ask_and_resume_loop():
    t = Ticket("ENG-4")
    assert walk(t, "hydrate", "intent_drafted", "ambiguous", "reply", "intent_drafted", "ready") == S.READY_FOR_PLAN


def test_human_reject_goes_back_to_build_and_breach_reopens():
    t = Ticket("ENG-5")
    walk(t, "hydrate", "intent_drafted", "ready", "plan_accepted", "pr_opened", "needs_human")
    assert fire(t, "rejected") == S.BUILDING
    assert walk(t, "pr_opened", "auto_ship", "deployed", "breach", "reopened") == S.INGESTED


def waiting(priority):
    t = Ticket("ENG-6", priority)
    walk(t, "hydrate", "intent_drafted", "ambiguous")
    return t


def test_standard_sla_remind_at_24h_expire_at_48h():
    t = waiting("standard")
    t0 = t.entered_at
    assert due(t, t0 + timedelta(hours=23)) == []
    assert due(t, t0 + timedelta(hours=24)) == ["remind"]
    t.reminded = True
    assert due(t, t0 + timedelta(hours=30)) == []
    assert due(t, t0 + timedelta(hours=48)) == ["expire"]
    assert fire(t, "sla_expired") == S.NEEDS_CLARIFICATION


def test_p1_escalates_fast_and_never_expires():
    t = waiting("p1")
    t0 = t.entered_at
    assert due(t, t0 + timedelta(minutes=59)) == []
    assert due(t, t0 + timedelta(hours=1)) == ["escalate"]
    t.reminded = True
    assert due(t, t0 + timedelta(days=5)) == []


def test_no_timers_outside_waiting():
    assert due(Ticket("ENG-7"), now() + timedelta(days=9)) == []


def test_store_round_trip(tmp_path):
    db = tmp_path / "s.db"
    t = waiting("p1")
    t.threads, t.rounds = {"slack": "slack-1", "jira": "jira-2"}, 1
    Store(db).put(t)
    s2 = Store(db)  # fresh connection: survives a process restart
    got = s2.get(t.key)
    assert got == t
    assert s2.key_for_thread("jira-2") == t.key and s2.key_for_thread("x") is None
    assert [w.key for w in s2.waiting()] == [t.key]
    assert s2.get("nope") is None
