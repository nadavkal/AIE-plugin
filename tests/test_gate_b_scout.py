import pytest

from orchestrator.gates.gate_b import scout

BASE = {"src", "tests", "docs", "infra", ".github"}


def run(paths, **kw):
    args = dict(base_top_dirs=BASE, tests_passed=True, review_passed=True)
    args.update(kw)
    return scout([("M", p) for p in paths], **args)


def test_small_clean_diff_auto_ships():
    assert run([f"src/m{i}.py" for i in range(10)]) == []


def test_eleven_files_needs_human():
    assert run([f"src/m{i}.py" for i in range(11)]) == ["files: 11 > 10"]


@pytest.mark.parametrize("path", [
    "src/auth/login.py", "auth/x.py", "src/billing/charge.py", "app/db/migrations/0001.py",
    "infra/main.tf", "terraform/vpc.tf", ".github/workflows/ci.yml", ".claude/hooks/guard.py",
])
def test_each_protected_glob_blocks(path):
    failed = scout([("M", path)], base_top_dirs=BASE | {path.split("/")[0]}, tests_passed=True, review_passed=True)
    assert failed == [f"protected paths: {path}"]


@pytest.mark.parametrize("path", ["src/oauth_helpers.py", "src/authors.py", "src/infra/x.py", "docs/billing.md"])
def test_lookalikes_are_not_protected(path):
    assert run([path]) == []


def test_new_top_level_dir_needs_codeowners():
    assert run(["newpkg/__init__.py", "src/a.py"]) == ["new top-level dirs (CODEOWNERS review): newpkg"]


def test_new_root_file_is_not_a_new_dir():
    assert run(["setup.cfg"]) == []


def test_other_rules_each_fail():
    assert run(["src/a.py"], tests_passed=False) == ["tests not green"]
    assert run(["src/a.py"], review_passed=False) == ["agentic review not passed"]
    assert run(["src/a.py"], breaking_contract=True) == ["breaking API/schema change"]
    assert run(["src/a.py"], active_p1=True) == ["active P1 incident on repo"]
