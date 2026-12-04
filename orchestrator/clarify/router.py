"""Batched Ask-a-Human dispatch (spec section 4): at most 5 questions, routed by kind."""

MAX_QUESTIONS = 5
ROUTES = {"product": "slack", "repro": "jira", "scope": "jira", "technical": "github"}


def render(questions) -> str:
    lines = []
    for i, q in enumerate(questions, 1):
        opts = " / ".join(q.get("options") or ["yes", "no"])
        lines.append(f"{i}. {q['text']} [{opts}] (recommended: {q['default']})")
    return "\n".join(lines)


def ask(key, questions, adapters) -> dict:
    """Post one message per channel. Returns {channel: thread_id}."""
    if not 1 <= len(questions) <= MAX_QUESTIONS:
        raise ValueError(f"need 1-{MAX_QUESTIONS} questions, got {len(questions)}")
    by_channel = {}
    for q in questions:
        if not q.get("default"):
            raise ValueError(f"question has no recommended default: {q['text']}")
        by_channel.setdefault(ROUTES.get(q.get("kind"), "jira"), []).append(q)
    return {ch: adapters[ch].post(key, render(qs)) for ch, qs in by_channel.items()}


def record_answer(key, channel, thread, answer, adapters):
    adapters[channel].reply(thread, answer)
    if channel == "slack":  # Slack answers are mirrored to Jira, the system of record
        adapters["jira"].post(key, f"Answer from Slack thread {thread}:\n{answer}")


def expire(key, adapters):
    """48h with no answer: Jira goes to Needs Clarification and loses ai-ready."""
    adapters["jira"].set_status(key, "Needs Clarification")
    adapters["jira"].remove_label(key, "ai-ready")
