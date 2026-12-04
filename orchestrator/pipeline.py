"""Event driver for intake through Gate A. Every call loads from the store, acts, saves and returns,
so nothing runs while a ticket waits on a human. Webhook handlers (deferred) call these functions.
"""
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from orchestrator.clarify import router
from orchestrator.gates import gate_a, judge
from orchestrator.hydrator.hydrate import add_answer, add_questions, hydrate
from orchestrator.state.machine import S, Ticket, due, fire
from orchestrator.state.store import Store

MAX_ROUNDS = 2  # question batches before a ticket goes to Needs Clarification


@dataclass
class Ctx:
    store: Store
    adapters: dict
    repo: Path
    scan: Callable = field(default=lambda text, scale: judge.scan(text, scale))  # -> (scan dict, cost)
    require_repro: bool = True


def ticket_ready(c: Ctx, key: str, priority="standard") -> Ticket:
    """Jira ticket created or labelled ai-ready. A repeat event for a ticket already in flight is ignored."""
    t = c.store.get(key)
    if t and t.state != S.INGESTED:
        return t
    t = t or Ticket(key, priority)
    fire(t, "hydrate")
    return _evaluate(c, t)


def reply(c: Ctx, thread: str, text: str) -> Ticket | None:
    """A human answered in a Slack/Jira/GitHub thread. Resumes on the first answer; later ones are recorded only."""
    key = c.store.key_for_thread(thread)
    if key is None:
        return None
    t = c.store.get(key)
    channel = next(ch for ch, th in t.threads.items() if th == thread)
    router.record_answer(key, channel, thread, text, c.adapters)
    add_answer(c.repo, key, t.rounds, channel, text)
    if t.state != S.WAITING_FOR_HUMAN:
        return t
    fire(t, "reply")
    return _evaluate(c, t)


def tick(c: Ctx, at: datetime | None = None) -> list[tuple[str, str]]:
    """Timer pass over waiting tickets. Returns (key, action) for what it did."""
    done = []
    for t in c.store.waiting():
        for act in due(t, at):
            if act == "expire":
                router.expire(t.key, c.adapters)
                fire(t, "sla_expired", at)
            else:
                for ch, th in t.threads.items():
                    c.adapters[ch].post(t.key, "Reminder: these questions still need an answer.", thread=th)
                if act == "escalate":
                    c.adapters["slack"].post("oncall", f"P1 {t.key} is blocked on unanswered questions.")
                t.reminded = True
            c.store.put(t)
            done.append((t.key, act))
    return done


def _evaluate(c: Ctx, t: Ticket) -> Ticket:
    text, scale = hydrate(t, c.adapters, c.repo)
    fire(t, "intent_drafted")
    scan, _ = c.scan(text, scale)
    verdict, reasons, qs = gate_a.decide(scale, scan, repro_failing=_repro_failing(c.repo, t.key),
                                         require_repro=c.require_repro)
    if verdict == "ready":
        fire(t, "ready")
        c.adapters["jira"].post(t.key, "Gate A passed: intent is clear. Planning next.")
    elif verdict == "needs_repro":
        # ponytail: stays in GATE_A_EVAL until the slice 3 runner writes a failing test
        c.adapters["jira"].post(t.key, "Gate A: intent is clear; waiting for an agent-written failing repro test.")
    elif t.rounds >= MAX_ROUNDS:
        fire(t, "round_cap")
        router.expire(t.key, c.adapters)
        c.adapters["jira"].post(t.key, "Still unclear after %d rounds of questions: %s" % (t.rounds, "; ".join(reasons)))
    else:
        fire(t, "ambiguous")
        t.rounds += 1
        t.threads = router.ask(t.key, qs, c.adapters)
        add_questions(c.repo, t.key, t.rounds, router.render(qs))
    hydrate(t, c.adapters, c.repo)  # refresh status and thread ids in intent.md; no model call
    c.store.put(t)
    return t


def _repro_failing(repo, key) -> bool:
    p = Path(repo, ".sdlc", key, "repro.json")
    return p.exists() and json.loads(p.read_text()).get("status") == "failing"
