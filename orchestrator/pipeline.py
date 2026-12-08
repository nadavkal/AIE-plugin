"""Event driver for intake through Gate A. Every call loads from the store, acts, saves and returns,
so nothing runs while a ticket waits on a human. Webhook handlers (deferred) call these functions.
"""
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from orchestrator import routed as routed_mod
from orchestrator import runner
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
    agent: Callable = field(default=lambda wt, prompt, **kw: runner.run_agent(wt, prompt, **kw))
    test_cmd: str = "python3 -m pytest -q"  # what ./.sdlc/run-tests runs; a Docker command for third-party repos
    budget_usd: float = 2.0  # per agent run
    costs: list = field(default_factory=list)
    routed: bool = False  # True = atomic tasks on the model ladder; default one Sonnet coder (pair3: 17 vs 14 of 24, cheaper)
    review: Callable = field(default=lambda *a: routed_mod.default_review(*a))  # -> (ok, reasons, cost)
    plan_review: bool = False  # structured plan checked by a fresh reviewer before any code (one revision)
    # Rename-without-alias hard reject + reviewer must quote the ticket for a broken original test. Off: fresh50c
    # resolved 24 vs fresh50's 26 (bar was >= 25) and likely lost a correct fix (openlibrary 8a5a63a).
    old_test_rules: bool = False
    plan_questions: bool = False  # off: oracle re-run 2026-12-07 resolved 1 of 4 asked, same as without answers. The planner may send one bounded batch of questions about forks the ticket leaves open
    planner: str = runner.MODEL
    plan_reviewer: str = "sonnet"
    coder: str = runner.MODEL  # the one agent of a non-routed build
    single_review: bool = True  # non-routed build: review the whole change, one repair on a reject
    # From the fresh50f miss trace: builder keeps moved public names importable and does every requirement; the
    # reviewer treats observed-output ticket lines and its own minor findings as notes. On: held50 resolved 36 vs 34
    # without them, paired on 50 new tasks (bar was >= the default).
    trace_rules: bool = True

    def __post_init__(self):
        self.adapters = {k: _Own(a, self.store) if hasattr(a, "post") and not isinstance(a, _Own) else a
                         for k, a in self.adapters.items()}


P1 = {"p1", "highest", "blocker", "critical"}  # Jira priority names that get the P1 SLA


class _Own:
    """Wraps an adapter so every message the pipeline posts is recorded as its own."""

    def __init__(self, inner, store):
        self._inner, self._store = inner, store

    def post(self, key, text, thread=None):
        msg = self._inner.post(key, text, thread=thread)
        self._store.add_own(msg)
        return msg

    def __getattr__(self, name):
        return getattr(self._inner, name)


def poll(c: Ctx) -> list[str]:
    """Fetch new human replies for every open question thread (one fetch per channel) and feed them in.
    Replaces inbound webhooks. Returns the threads that got an answer."""
    open_threads = {}
    for t in c.store.waiting():
        for ch, th in t.threads.items():
            if th not in t.answered:
                open_threads.setdefault(ch, []).append(th)
    own, done = c.store.own_ids(), []
    for ch, threads in open_threads.items():
        for th, texts in c.adapters[ch].fetch_replies(threads, own).items():
            reply(c, th, "\n".join(texts))
            done.append(th)
    return done


def ticket_ready(c: Ctx, key: str) -> Ticket:
    """Jira ticket created or labelled ai-ready. A repeat event for a ticket in flight is ignored;
    re-adding ai-ready to a ticket in Needs Clarification starts it over (answers so far are kept)."""
    t = c.store.get(key)
    if t and t.state == S.NEEDS_CLARIFICATION:
        fire(t, "reopened")
        t.rounds, t.threads, t.answered = 0, {}, []
    elif t and t.state != S.INGESTED:
        return t
    if t is None:
        prio = str(c.adapters["jira"].get_issue(key).get("priority", "")).lower()
        t = Ticket(key, "p1" if prio in P1 else "standard")
    fire(t, "hydrate")
    return _evaluate(c, t)


def reply(c: Ctx, thread: str, text: str) -> Ticket | None:
    """A human answered in a Slack/Jira/GitHub thread. Every answer is recorded. The ticket resumes once
    every thread of the open batch has an answer; replies to earlier rounds are recorded only."""
    found = c.store.thread(thread)
    if found is None:
        return None
    key, channel, rnd = found
    t = c.store.get(key)
    router.record_answer(key, channel, thread, text, c.adapters)
    add_answer(c.repo, key, rnd, channel, text)
    if t.state != S.WAITING_FOR_HUMAN or thread not in t.threads.values():
        return t
    if thread not in t.answered:
        t.answered.append(thread)
    if set(t.answered) < set(t.threads.values()):
        c.store.put(t)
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
                    if th in t.answered:
                        continue
                    c.adapters[ch].post(t.key, "Reminder: these questions still need an answer.", thread=th)
                if act == "escalate":  # on-call: the "oncall" adapter if set, else Slack, else Jira
                    ch = next(x for x in ("oncall", "slack", "jira") if x in c.adapters)
                    c.adapters[ch].post("oncall" if ch != "jira" else t.key, f"P1 {t.key} is blocked on unanswered questions.")
                t.reminded = True
            c.store.put(t)
            done.append((t.key, act))
    return done


def _evaluate(c: Ctx, t: Ticket) -> Ticket:
    text, scale = hydrate(t, c.adapters, c.repo)
    t.scale = scale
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
    else:
        return ask(c, t, qs, reasons)
    hydrate(t, c.adapters, c.repo)  # refresh status and thread ids in intent.md; no model call
    c.store.put(t)
    return t


def ask(c: Ctx, t: Ticket, qs, reasons) -> Ticket:
    """From GATE_A_EVAL: send a question batch, or stop at the round cap."""
    if t.rounds >= MAX_ROUNDS:
        fire(t, "round_cap")
        router.expire(t.key, c.adapters)
        c.adapters["jira"].post(t.key, "Still unclear after %d rounds of questions: %s" % (t.rounds, "; ".join(reasons)))
    else:
        fire(t, "ambiguous")
        t.rounds += 1
        t.threads, t.answered = router.ask(t.key, qs, c.adapters), []
        add_questions(c.repo, t.key, t.rounds, router.render(qs))
    hydrate(t, c.adapters, c.repo)
    c.store.put(t)
    return t


def _repro_failing(repo, key) -> bool:
    p = Path(repo, ".sdlc", key, "repro.json")
    return p.exists() and json.loads(p.read_text()).get("status") == "failing"
