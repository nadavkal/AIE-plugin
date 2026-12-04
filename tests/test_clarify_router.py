import pytest

from orchestrator.adapters.mock import mock_adapters
from orchestrator.clarify import router


def q(kind="product", text="Which?"):
    return {"text": text, "options": ["a", "b"], "default": "a", "kind": kind}


def test_cap_is_five():
    a = mock_adapters()
    router.ask("K", [q() for _ in range(5)], a)
    with pytest.raises(ValueError):
        router.ask("K", [q() for _ in range(6)], a)
    with pytest.raises(ValueError):
        router.ask("K", [], a)


def test_question_without_default_is_rejected():
    with pytest.raises(ValueError):
        router.ask("K", [{"text": "x", "kind": "product"}], mock_adapters())


def test_routes_by_kind_one_message_per_channel():
    a = mock_adapters()
    threads = router.ask("K", [q("product"), q("product"), q("repro"), q("scope"), q("technical")], a)
    assert set(threads) == {"slack", "jira", "github"}
    assert [len(a[c].posts) for c in ("slack", "jira", "github")] == [1, 1, 1]
    assert a["slack"].posts[0][2].count("\n") == 1  # both product questions in one message
    assert "(recommended: a)" in a["jira"].posts[0][2]


def test_unknown_kind_falls_back_to_jira():
    assert set(router.ask("K", [q("weird")], mock_adapters())) == {"jira"}


def test_slack_answer_is_mirrored_to_jira():
    a = mock_adapters()
    th = router.ask("K", [q("product")], a)["slack"]
    router.record_answer("K", "slack", th, "pick b", a)
    assert a["slack"].replies[th] == ["pick b"]
    assert a["jira"].posts[-1][0] == "K" and "pick b" in a["jira"].posts[-1][2]


def test_jira_answer_is_not_duplicated():
    a = mock_adapters()
    th = router.ask("K", [q("repro")], a)["jira"]
    router.record_answer("K", "jira", th, "steps...", a)
    assert len(a["jira"].posts) == 1


def test_expire_sets_needs_clarification_and_drops_label():
    a = mock_adapters()
    a["jira"].labels["K"] = {"ai-ready", "bug"}
    router.expire("K", a)
    assert a["jira"].status["K"] == "Needs Clarification" and a["jira"].labels["K"] == {"bug"}


def test_numbers_are_global_across_channels():
    a = mock_adapters()
    router.ask("K", [q("product", "A?"), q("repro", "B?"), q("product", "C?")], a)
    assert a["slack"].posts[0][2].splitlines()[1].startswith("3. C?")
    assert a["jira"].posts[0][2].startswith("2. B?")
