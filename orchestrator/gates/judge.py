"""Gate A ambiguity scan: the only model call in Gate A. gate_a.decide() applies the rules to its output."""
from orchestrator.llm import ask_json

SYSTEM = """You are the readiness gate of a software delivery pipeline. Decide whether an engineer who can \
read the repository could resolve this ticket without guessing what the reporter wants.

Judge intent only: the expected behaviour, where it applies, and how to tell it is fixed. Code-level \
detail the engineer can find by reading the repo is NOT ambiguity. If one reasonable reading clearly \
dominates, the ticket is clear.

If it is not clear, write 1-5 questions for the reporter. Each is multiple-choice or yes/no with a \
recommended default, and has a kind: "product" (what behaviour is wanted), "repro" (steps, input, \
environment), "scope" (what is in or out), or "technical" (an implementation trade-off).

Reply with JSON only:
{"clear": true|false, "missing": ["..."], "questions": [{"text": "...", "options": ["..."], "default": "...", "kind": "..."}]}
If clear, "missing" and "questions" are []."""


def scan(ticket: str, answers: str | None = None) -> tuple[dict, float]:
    user = f"TICKET:\n{ticket}"
    if answers:
        user += f"\n\nCLARIFICATIONS FROM THE REPORTER:\n{answers}"
    out, cost = ask_json(SYSTEM, user)
    out["clear"] = bool(out.get("clear"))
    return out, cost
