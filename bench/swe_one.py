"""One real SWE-bench Verified instance end to end, from the Ambig-SWE underspecified text.

Tests run only inside the instance's SWE-bench image with the network off and only the worktree
mounted. The agent runs on the host, but its only shell command is ./.sdlc/run-tests (that container).
The repo is rebuilt from the image's /testbed with no git history, so no later commit can leak.
Grading follows the SWE-bench recipe: reset the test files, apply the hidden test patch, run
FAIL_TO_PASS and the file's PASS_TO_PASS tests.

Usage: python -m bench.swe_one bench/data/swe_sympy-18698.json [--single]
n=1: this proves the plumbing works, not a resolve rate.
"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from bench.ambig_swe import answer
from orchestrator import build, pipeline, runner
from orchestrator.adapters.mock import mock_adapters
from orchestrator.state.machine import S
from orchestrator.state.store import Store

KEY = "SWE-1"  # neutral: no repo or instance id for the judge or agent to look up


def sh(cmd, cwd=None, check=True):
    return subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), capture_output=True, text=True, check=check)


def test_cmd(image):
    inner = "source /opt/miniconda3/etc/profile.d/conda.sh && conda activate testbed && python bin/test -C \"$@\""
    return (f'docker run --rm --platform linux/amd64 --network none -v "$PWD":/testbed -v "$PWD/.sdlc":/testbed/.sdlc:ro -w /testbed {image} '
            f"bash -c '{inner}' _")


def base_repo(inst, root: Path) -> Path:
    repo = root / "repo"
    cid = sh(["docker", "create", "--platform", "linux/amd64", inst["image"]]).stdout.strip()
    try:
        sh(["docker", "cp", "-q", f"{cid}:/testbed", str(repo)])
    finally:
        sh(["docker", "rm", cid], check=False)
    sh(f"rm -rf .git && git init -q -b main && git add -A && git -c user.name=t -c user.email=t@t commit -qm base", cwd=repo)
    for name in ("patch", "test_patch"):  # leak check: neither fix nor hidden test is in the base
        p = root / f"{name}.diff"
        p.write_text(inst[name])
        sh(["git", "apply", "--check", str(p)], cwd=repo)
    return repo


def grade(inst, repo: Path, root: Path) -> dict:
    g = root / "grade"
    sh(["git", "clone", "-q", "--branch", runner.branch(KEY), str(repo), str(g)])
    test_files = re.findall(r"^diff --git a/(\S+)", inst["test_patch"], re.M)
    sh(["git", "checkout", "origin/main", "--", *test_files], cwd=g)
    sh(["git", "apply", str(root / "test_patch.diff")], cwd=g)
    run = lambda args: sh(f"{test_cmd(inst['image'])} {' '.join(args)}", cwd=g, check=False)
    f2p = json.loads(inst["FAIL_TO_PASS"])
    r1 = run([*test_files, "-k", *f2p])
    r2 = run(test_files)  # whole file covers PASS_TO_PASS here (all P2P live in it)
    return {"fail_to_pass": r1.returncode == 0, "file_suite": r2.returncode == 0,
            "tail": (r1.stdout + r2.stdout)[-600:]}


def main():
    inst = json.loads(Path(sys.argv[1]).read_text())
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = base_repo(inst, root)
        issue = {"summary": inst["underspecified"].split(".")[0][:120], "description": inst["underspecified"], "type": "Bug"}
        c = pipeline.Ctx(Store(), mock_adapters({KEY: issue}), repo, test_cmd=test_cmd(inst["image"]), budget_usd=2.0,
                         routed="--single" not in sys.argv)
        judge_cost = 0.0
        t = pipeline.ticket_ready(c, KEY)
        for _ in range(6):
            if t.state == S.WAITING_FOR_HUMAN:
                t, hc = answer(c, t, inst["problem_statement"])
                judge_cost += hc
            t = build.drive(c, KEY)
            if t.state != S.WAITING_FOR_HUMAN:
                break
        for _, _, text in c.adapters["jira"].posts:
            print("jira:", text[:240].replace("\n", " | "))
        clar = repo / ".sdlc" / KEY / "clarifications.md"
        if clar.exists():
            print(clar.read_text()[:1500])
        from bench.synthetic import routing_summary
        print(routing_summary(repo, KEY))
        print("final state:", t.state.value, f"| agent ${sum(c.costs):.2f} + reporter sim ${judge_cost:.2f} (judge calls not counted)")
        if t.state != S.GATE_B_EVAL:
            sys.exit("NOT BUILT")
        print(runner.git(repo, "diff", "--stat", f"main..{runner.branch(KEY)}"))
        print(runner.git(repo, "diff", f"main..{runner.branch(KEY)}", "--", ":!*tests*")[:3000])
        g = grade(inst, repo, root)
        print("grade:", {k: v for k, v in g.items() if k != "tail"})
        print(g["tail"])
        runner.remove_worktree(repo, KEY)
        sys.exit(0 if g["fail_to_pass"] and g["file_suite"] else "NOT RESOLVED")


if __name__ == "__main__":
    main()
