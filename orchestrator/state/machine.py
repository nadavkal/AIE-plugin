"""Ticket state machine (spec section 2) and clarification SLA timers."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from uuid import uuid4


class S(StrEnum):
    INGESTED = "INGESTED"
    HYDRATING = "HYDRATING"
    GATE_A_EVAL = "GATE_A_EVAL"
    WAITING_FOR_HUMAN = "WAITING_FOR_HUMAN"
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
    READY_FOR_PLAN = "READY_FOR_PLAN"
    BUILDING = "BUILDING"
    GATE_B_EVAL = "GATE_B_EVAL"
    HUMAN_APPROVAL = "HUMAN_APPROVAL"
    AUTO_SHIPPING = "AUTO_SHIPPING"
    MONITORING = "MONITORING"
    REMEDIATING = "REMEDIATING"
    COMPLETED = "COMPLETED"


TRANSITIONS = {
    (S.INGESTED, "hydrate"): S.HYDRATING,
    (S.HYDRATING, "intent_drafted"): S.GATE_A_EVAL,
    (S.GATE_A_EVAL, "ready"): S.READY_FOR_PLAN,
    (S.GATE_A_EVAL, "ambiguous"): S.WAITING_FOR_HUMAN,
    (S.GATE_A_EVAL, "round_cap"): S.NEEDS_CLARIFICATION,  # still unclear after MAX_ROUNDS of questions
    (S.WAITING_FOR_HUMAN, "reply"): S.HYDRATING,
    (S.WAITING_FOR_HUMAN, "sla_expired"): S.NEEDS_CLARIFICATION,
    (S.NEEDS_CLARIFICATION, "reopened"): S.INGESTED,  # ai-ready label added again
    (S.READY_FOR_PLAN, "plan_accepted"): S.BUILDING,
    (S.READY_FOR_PLAN, "plan_question"): S.WAITING_FOR_HUMAN,  # the planner found a fork the ticket leaves open
    (S.BUILDING, "pr_opened"): S.GATE_B_EVAL,
    (S.BUILDING, "issue_updated"): S.HYDRATING,  # mid-build Jira edit: caller cancels the runner
    (S.GATE_B_EVAL, "auto_ship"): S.AUTO_SHIPPING,
    (S.GATE_B_EVAL, "needs_human"): S.HUMAN_APPROVAL,
    (S.HUMAN_APPROVAL, "approved"): S.AUTO_SHIPPING,
    (S.HUMAN_APPROVAL, "rejected"): S.BUILDING,
    (S.AUTO_SHIPPING, "deployed"): S.MONITORING,
    (S.MONITORING, "healthy"): S.COMPLETED,
    (S.MONITORING, "breach"): S.REMEDIATING,
    (S.REMEDIATING, "reopened"): S.INGESTED,
}

# (reminder after, expire after); P1 never expires, it escalates to on-call at the reminder.
SLA = {"standard": (timedelta(hours=24), timedelta(hours=48)), "p1": (timedelta(hours=1), None)}


def now():
    return datetime.now(timezone.utc)


@dataclass
class Ticket:
    key: str
    priority: str = "standard"  # "standard" | "p1"
    state: S = S.INGESTED
    entered_at: datetime = field(default_factory=now)
    reminded: bool = False
    correlation_id: str = field(default_factory=lambda: str(uuid4()))
    threads: dict = field(default_factory=dict)  # channel -> thread id of the open question batch
    rounds: int = 0  # question batches sent so far
    answered: list = field(default_factory=list)  # thread ids of the open batch that have a reply
    scale: str = ""  # bug | feature | system, set at hydration


class IllegalTransition(ValueError):
    pass


def fire(t: Ticket, event: str, at: datetime | None = None) -> S:
    nxt = TRANSITIONS.get((t.state, event))
    if nxt is None:
        raise IllegalTransition(f"{t.key}: no '{event}' from {t.state}")
    t.state, t.entered_at, t.reminded = nxt, at or now(), False
    return nxt


def due(t: Ticket, at: datetime | None = None) -> list[str]:
    """Timer actions due for a ticket waiting on a human: 'remind', 'escalate', 'expire'."""
    if t.state != S.WAITING_FOR_HUMAN:
        return []
    at = at or now()
    remind, expire = SLA[t.priority]
    waited = at - t.entered_at
    acts = []
    if expire and waited >= expire:
        acts.append("expire")
    elif waited >= remind and not t.reminded:
        acts.append("escalate" if t.priority == "p1" else "remind")
    return acts
