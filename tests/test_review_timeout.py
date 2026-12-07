import subprocess

from orchestrator import llm, routed


def test_a_timed_out_review_is_a_failed_review_not_a_crash(monkeypatch):
    def hang(*a):
        raise subprocess.TimeoutExpired("claude", 300)
    monkeypatch.setattr(llm, "_run", hang)
    ok, reasons, cost = routed.default_review("goal", ["a.py"], "diff", "ok")
    assert ok is False and "timed out" in reasons[0] and cost is None
