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
    sh = swe_pro.RUN_SH.format(root="r00t", image="img:tag", base="b4se", verdict=swe_pro.VERDICT)
    assert "--network none" in sh and "git diff --cached --binary r00t" in sh and "git reset -q --hard b4se" in sh
    assert "rm -rf .git" in sh and 'bash /workspace/run_script.sh "$@"' in sh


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
