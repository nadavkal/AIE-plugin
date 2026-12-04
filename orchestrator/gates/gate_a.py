"""Gate A readiness decision. Deterministic rules over the ambiguity scan and the recorded repro."""
from orchestrator.clarify.router import MAX_QUESTIONS


def decide(scale, scan, *, repro_failing=None, require_repro=True):
    """scale: bug|feature|system. scan: {"clear": bool, "missing": [...], "questions": [...]}.
    Returns (verdict, reasons, questions), verdict "ready" or "ambiguous"."""
    reasons = []
    if not scan["clear"]:
        reasons = [f"missing: {m}" for m in scan.get("missing") or []] or ["scan: not clear"]
    questions = list(scan.get("questions") or [])[:MAX_QUESTIONS]
    if scan["clear"] and questions:
        reasons.append("scan says clear but still has open questions")
    if scale == "bug" and require_repro and repro_failing is not True:
        reasons.append("no recorded failing repro test")
    if not reasons:
        return "ready", [], []
    if not questions:
        # A bug with no repro and no question to ask still needs a human: ask for repro steps.
        questions = [{"text": "Can you share exact steps or input that reproduce this?",
                      "options": ["yes, adding to ticket", "cannot reproduce"],
                      "default": "yes, adding to ticket", "kind": "repro"}]
    return "ambiguous", reasons, questions
