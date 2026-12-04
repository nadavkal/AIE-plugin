"""Gate A ambiguity scan: the only model call in Gate A. gate_a.decide() applies the rules to its output."""
from orchestrator.llm import ask_json

SYSTEM = """You are the readiness gate of a software delivery pipeline. You see the ticket's intent \
document (ticket text, log signals, some repo context and any answers so far), not the code. Decide \
whether an engineer could resolve it without guessing what the reporter wants.

{scale_rule}

Recommended defaults on earlier questions are suggestions, not answers. A question counts as answered \
only if the reporter replied to it: a choice, a fact, or an explicit "use the default" / "no preference". \
A reply that does not address it ("thanks", "will check", "later") leaves it open, so the ticket is not \
ready while it depends on that question.

If it is not ready, write 1-5 questions for the reporter. Each is multiple-choice or yes/no with a \
recommended default, and has a kind: "product" (what behaviour is wanted), "repro" (steps, input, \
environment), "scope" (what is in or out), or "technical" (an implementation trade-off).

Reply with JSON only:
{{"clear": true|false, "missing": ["..."], "questions": [{{"text": "...", "options": ["..."], "default": "...", "kind": "..."}}]}}
If clear, "missing" and "questions" are []."""

SCALE_RULES = {
    "bug": "This is a BUG. It is ready only if it gives (1) a concrete trigger: the call, input, command or "
           "steps that show the problem, (2) the observed result, and (3) the expected result. A general "
           "description of a problem area is not enough; list each of the three that is missing.",
    "feature": "This is a FEATURE. It is ready only if the wanted behaviour and how to tell it works are stated "
               "or follow from one clearly dominant reading.",
    "system": "This is a SYSTEM epic. It is ready only if service boundaries, data contracts and the order of "
              "delivery are stated or clearly implied.",
}


def scan(intent: str, scale: str) -> tuple[dict, float]:
    out, cost = ask_json(SYSTEM.format(scale_rule=SCALE_RULES[scale]), intent)
    out["clear"] = bool(out.get("clear"))
    return out, cost
