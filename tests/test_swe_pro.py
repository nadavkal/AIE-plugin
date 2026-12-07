from bench import swe_pro


def row(spec):
    return {"problem_statement": "Title line\nBody", "requirements": "Must X", "interface": "def f()",
            "issue_specificity": spec, "fail_to_pass": "['a', 'b']", "pass_to_pass": "[]"}


def test_ticket_has_statement_requirements_interface_and_maps_bugs():
    t = swe_pro.ticket(row("['edge_case_bug', 'minor_bug']"))
    assert t["type"] == "Bug" and t["summary"] == "Title line"
    assert "## Requirements\nMust X" in t["description"] and "## Interface\ndef f()" in t["description"]
    assert swe_pro.ticket(row("['core_feat', 'code_quality_enh']"))["type"] == "Story"


def test_list_fields_parse_without_eval():
    assert swe_pro.lst("['x | y', \"z\"]") == ["x | y", "z"] and swe_pro.lst("") == []


def test_wrapper_runs_tests_in_the_image_with_network_off():
    sh = swe_pro.RUN_SH.format(root="r00t", image="img:tag", base="b4se", verdict=swe_pro.VERDICT, usage="")
    assert "--network none" in sh and "git diff --cached --binary r00t" in sh and "git reset -q --hard b4se" in sh
    assert "rm -rf .git" in sh and 'bash /workspace/run_script.sh "$@"' in sh and "judge.sh" in sh


def test_verdict_reads_the_pytest_summary_not_the_exit_code(tmp_path):
    import subprocess

    def verdict(out, rc):
        (tmp_path / "o").write_text(out)
        return subprocess.run(["sh", "-c", f"o={tmp_path / 'o'}; rc={rc}\n" + swe_pro.VERDICT]).returncode
    assert verdict("==== 5 passed in 1.2s ====\nXIO: fatal IO error\n", 1) == 0
    assert verdict("==== 1 failed, 4 passed in 1s ====\n", 0) == 1
    assert verdict("==== 4 passed, 1 error in 1s ====\n", 0) == 1
    assert verdict("==== 4 passed, 1 xfailed in 1s ====\n", 1) == 0
    assert verdict("==== 88 deselected in 0.1s ====\n", 5) == 5
    assert verdict("error: patch failed\n", 1) == 1
    assert verdict("\x1b[31m==== \x1b[1m1 failed\x1b[0m, 2 passed in 1s ====\x1b[0m\n", 0) == 1
    assert verdict("==== 1 failed in 1s ====\n==== 3 passed in 1s ====\n", 0) == 1
    assert verdict("--- FAIL: TestX\nAIE-VERDICT pass 3 tests parsed, 0 failed\n", 0) == 0
    assert verdict("ok\nAIE-VERDICT fail 3 tests parsed, 1 failed\n", 0) == 1  # flipt: `go test || true` exits 0
    assert verdict("AIE-VERDICT fail 0 tests parsed\n", 0) == 1


def test_judge_uses_the_instance_parser_not_the_exit_code(tmp_path):
    import shutil
    import subprocess
    if not shutil.which("python"):
        import pytest
        pytest.skip("images have `python`; this host does not")
    (tmp_path / "judge.sh").write_text(swe_pro.JUDGE_SH)
    (tmp_path / "parser.py").write_text(
        "import json, sys\nst = open(sys.argv[1]).read().split()\n"
        "json.dump({'tests': [{'name': str(i), 'status': s} for i, s in enumerate(st)]}, open(sys.argv[3], 'w'))\n")

    def judge(statuses, rc):
        (tmp_path / "run_script.sh").write_text(f"echo {statuses}\nexit {rc}\n")
        r = subprocess.run(["bash", str(tmp_path / "judge.sh")], capture_output=True, text=True)
        return r.returncode, r.stdout.strip().splitlines()[-1]
    assert judge("PASSED PASSED", 0) == (0, "AIE-VERDICT pass 2 tests parsed, 0 failed")
    assert judge("PASSED FAILED", 0)[1].startswith("AIE-VERDICT fail")
    assert judge("", 0)[1].startswith("AIE-VERDICT fail 0")
    assert judge("SKIPPED", 2) == (2, "AIE-VERDICT fail 1 tests parsed, 0 failed")
