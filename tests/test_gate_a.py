from orchestrator.gates.gate_a import decide

CLEAR = {"clear": True, "missing": [], "questions": []}
Q = {"text": "Raise or warn?", "options": ["raise", "warn"], "default": "raise", "kind": "product"}
VAGUE = {"clear": False, "missing": ["expected behaviour"], "questions": [Q]}


def test_clear_feature_is_ready():
    assert decide("feature", CLEAR) == ("ready", [], [])


def test_vague_feature_asks_the_scan_questions():
    verdict, reasons, qs = decide("feature", VAGUE)
    assert verdict == "ambiguous" and reasons == ["missing: expected behaviour"] and qs == [Q]


def test_bug_needs_recorded_failing_repro():
    assert decide("bug", CLEAR, repro_failing=True)[0] == "ready"
    for repro in (None, False):
        verdict, reasons, qs = decide("bug", CLEAR, repro_failing=repro)
        assert verdict == "ambiguous" and reasons == ["no recorded failing repro test"]
        assert qs[0]["kind"] == "repro"  # still asks something answerable


def test_repro_rule_can_be_turned_off_for_benchmarks():
    assert decide("bug", CLEAR, require_repro=False)[0] == "ready"


def test_more_than_five_questions_are_trimmed():
    scan = {"clear": False, "missing": [], "questions": [Q] * 8}
    assert len(decide("feature", scan)[2]) == 5


def test_clear_with_open_questions_is_not_ready():
    assert decide("feature", {"clear": True, "questions": [Q]})[0] == "ambiguous"
