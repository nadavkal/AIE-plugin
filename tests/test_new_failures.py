from orchestrator import build, runner


def _runs(monkeypatch, after, before):
    outs = iter([after, before])
    monkeypatch.setattr(runner, "run_tests", lambda wt, args, cmd: next(outs))
    monkeypatch.setattr(runner, "git", lambda *a: "")
    return build._new_failures(type("C", (), {"test_cmd": None})(), "wt", [])


def test_non_pytest_runs_compare_failed_counts(monkeypatch):
    v = lambda n: f"AIE-VERDICT fail 9 tests parsed, {n} failed"
    assert _runs(monkeypatch, (1, v(2)), (1, v(2))) == ""  # the same failures were there before the change
    assert _runs(monkeypatch, (1, v(3)), (1, v(2)))
    assert _runs(monkeypatch, (1, v(1)), (0, "AIE-VERDICT pass 9 tests parsed, 0 failed"))
