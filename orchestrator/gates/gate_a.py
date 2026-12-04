"""Gate A readiness decision. Deterministic rules over the ambiguity scan and the recorded repro."""
from orchestrator.clarify.router import MAX_QUESTIONS


def decide(scale, scan, *, repro_failing=None, require_repro=True):
    """scale: bug|feature|system. scan: {"clear": bool, "missing": [...], "questions": [...]}.
    Returns (verdict, reasons, questions). Verdicts:
      ready        -> READY_FOR_PLAN
      ambiguous    -> ask the reporter (questions)
      needs_repro  -> intent is clear but no failing test is recorded; the agent writes one, not the reporter
    """
    questions = list(scan.get("questions") or [])[:MAX_QUESTIONS]
    if not scan["clear"] or questions:
        reasons = [f"missing: {m}" for m in scan.get("missing") or []] or ["scan: not clear"]
        if not questions:  # judge said unclear but gave nothing to ask: ask for what it named
            questions = [{"text": "Please add: " + "; ".join(scan.get("missing") or ["the expected behaviour"]),
                          "options": ["answering in this thread", "not needed"],
                          "default": "answering in this thread", "kind": "product"}]
        return "ambiguous", reasons, questions
    if scale == "bug" and require_repro and repro_failing is not True:
        return "needs_repro", ["no recorded failing repro test"], []
    return "ready", [], []
