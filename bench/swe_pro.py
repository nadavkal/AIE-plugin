"""SWE-bench Pro (v1, public set) through the pipeline, graded with the official recipe.

Data: ScaleAI/SWE-bench_Pro, config v1, test split (731). Images: jefzda/sweap-images:<dockerhub_tag>.
Grader: scaleapi/SWE-bench_Pro-os swe_bench_pro_eval.py. Per instance its run_scripts/<id>/run_script.sh
and parser.py, and the ENV lines of its two Dockerfiles. In a fresh container (network off): reset /app to
base, apply the patch, run the last line of before_repo_set_cmd (checks out the official test files), run
the run script on selected_test_files_to_run, parse. Resolved = every FAIL_TO_PASS and PASS_TO_PASS passed.

Usage:
  python -m bench.swe_pro baseline <n>      # no model: gold must resolve, empty patch must not
  python -m bench.swe_pro run <n> [id ...]  # the pipeline on the first n baseline-clean candidates (paid);
                                            # id substrings pick specific ones
  python -m bench.swe_pro fresh <n> [pool]  # baseline + run n never-run candidates, image removed after each (paid);
                                            # pool: candidate list size to draw from (default 60)
Candidates: a seeded pick written to bench/data/swe_pro_candidates.json by `select`.
"""
import ast
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
CACHE = Path.home() / ".cache" / "aie-swe-pro"
HARNESS = "https://raw.githubusercontent.com/scaleapi/SWE-bench_Pro-os/main"
CANDIDATES = Path(os.environ.get("AIE_CANDIDATES") or HERE / "data" / "swe_pro_candidates.json")  # AIE_CANDIDATES: a fixed list, e.g. the held-out set
TEST_TIMEOUT = 1800


def lst(s):
    return ast.literal_eval(s) if s else []  # fields are Python list literals; never eval()


def image(row):
    return f"jefzda/sweap-images:{row['dockerhub_tag']}"


def fetch(path) -> str:
    dst = CACHE / "harness" / path
    if not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(f"{HARNESS}/{path}", timeout=60) as r:
            dst.write_bytes(r.read())
    return dst.read_text()


def workspace(row, patch: str, root: Path) -> Path:
    """Official workspace: patch.diff, run_script.sh, parser.py, entryscript.sh."""
    iid = row["instance_id"]
    ws = root / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    envs = [line.strip().replace("ENV", "export", 1)
            for kind in ("base_dockerfile", "instance_dockerfile")
            for line in fetch(f"dockerfiles/{kind}/{iid}/Dockerfile").splitlines() if line.strip().startswith("ENV")]
    (ws / "patch.diff").write_text(patch)
    (ws / "run_script.sh").write_text(fetch(f"run_scripts/{iid}/run_script.sh"))
    (ws / "parser.py").write_text(fetch(f"run_scripts/{iid}/parser.py"))
    (ws / "entryscript.sh").write_text("\n".join([
        *envs, "cd /app", f"git reset --hard {row['base_commit']}", f"git checkout {row['base_commit']}",
        "git apply -v /workspace/patch.diff", row["before_repo_set_cmd"].strip().split("\n")[-1],
        f"bash /workspace/run_script.sh {','.join(lst(row['selected_test_files_to_run']))} "
        "> /workspace/stdout.log 2> /workspace/stderr.log",
        "python /workspace/parser.py /workspace/stdout.log /workspace/stderr.log /workspace/output.json", ""]))
    return ws


def grade(row, patch: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        ws = workspace(row, patch, Path(tmp))
        try:
            r = subprocess.run(["docker", "run", "--rm", "--platform", "linux/amd64", "--network", "none",
                                "-v", f"{ws}:/workspace", "--entrypoint", "/bin/bash", image(row), "-c", "bash /workspace/entryscript.sh"],
                               capture_output=True, text=True, timeout=TEST_TIMEOUT)
        except subprocess.TimeoutExpired:  # a hung test run: not resolved (a baseline check then skips the task)
            return {"resolved": False, "error": f"grade timed out after {TEST_TIMEOUT}s"}
        out = ws / "output.json"
        if not out.exists():
            return {"resolved": False, "error": (r.stdout + r.stderr)[-500:]}
        passed = {t["name"] for t in json.loads(out.read_text())["tests"] if t["status"] == "PASSED"}
    need = set(lst(row["fail_to_pass"])) | set(lst(row["pass_to_pass"]))
    return {"resolved": need <= passed, "missing": sorted(need - passed)[:5], "need": len(need)}


def select(rows, n=12, seed=7):
    """Seeded round-robin over the Python repos, gold patches clear of protected paths."""
    sys.path.insert(0, str(HERE.parent))
    from orchestrator.policy import DEFAULT_PROTECTED, is_protected
    files = lambda p: re.findall(r"^diff --git a/(\S+)", p, re.M)
    py = [r for r in rows if r["repo_language"] == "python"]
    ok = [r for r in py if not any(is_protected(f, DEFAULT_PROTECTED) for f in files(r["patch"]))]
    rng, by = random.Random(seed), {}
    for r in sorted(ok, key=lambda r: r["instance_id"]):
        by.setdefault(r["repo"], []).append(r)
    for repo in sorted(by):
        rng.shuffle(by[repo])
    top = max(map(len, by.values()))  # a repo that runs out drops out; earlier picks keep their order
    order = [by[repo][i] for i in range(top) for repo in sorted(by) if i < len(by[repo])][:n]
    print(f"python {len(py)}, dropped for protected paths {len(py) - len(ok)}, candidates {len(order)}")
    return order


def load_rows():
    dst = CACHE / "v1.json"
    if not dst.exists():
        rows = []
        for off in range(0, 800, 100):
            url = (f"https://datasets-server.huggingface.co/rows?dataset=ScaleAI/SWE-bench_Pro&config=v1"
                   f"&split=test&offset={off}&length=100")
            with urllib.request.urlopen(url, timeout=60) as r:
                rows += [x["row"] for x in json.load(r)["rows"]]
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(json.dumps(rows))
    return json.loads(dst.read_text())


def candidates():
    if not CANDIDATES.exists():
        rows = select(load_rows())
        CANDIDATES.write_text(json.dumps([r["instance_id"] for r in rows], indent=1))
    ids = json.loads(CANDIDATES.read_text())
    by_id = {r["instance_id"]: r for r in load_rows()}
    return [by_id[i] for i in ids]


def baseline(n):
    clean = []
    for row in candidates():
        if len(clean) == n:
            break
        subprocess.run(["docker", "pull", "-q", "--platform", "linux/amd64", image(row)], capture_output=True)
        if check_clean(row):
            clean.append(row["instance_id"])
    f = CACHE / "clean.json"  # merge: a smaller later baseline must not drop earlier clean ids
    old = json.loads(f.read_text()) if f.exists() else []
    f.write_text(json.dumps(old + [i for i in clean if i not in old]))
    print(f"{len(clean)} clean of {n} wanted")
    return clean


def check_clean(row) -> bool:
    """Gold must resolve and the empty patch must not; logged to baseline.jsonl. The image must be pulled."""
    log = CACHE / "baseline.jsonl"
    gold, empty = grade(row, row["patch"]), grade(row, "")
    ok = gold["resolved"] and not empty["resolved"]
    rec = {"instance_id": row["instance_id"], "gold": gold, "empty": empty, "clean": ok}
    with open(log, "a") as f:
        f.write(json.dumps(rec) + "\n")
    print(("CLEAN  " if ok else "REPLACE") + f" {row['instance_id'][:80]} gold={gold['resolved']} empty={empty['resolved']}"
          + ("" if ok else f" {gold.get('missing') or gold.get('error', '')[:200]}"))
    return ok


RUN_SH = """#!/bin/sh
# ./.sdlc/run-tests <pytest args>, from the ticket worktree. Applies the worktree's changes to the image's own
# /app (so everything the image built stays in place), drops /app/.git, runs the official run_script.sh.
# ansible-test takes test files, not pytest ids: `file.py::test` ends in "Target pattern not matched" before any
# test runs, so run the whole file. shortcut: assumes no spaces in args, true for ansible-test targets.
grep -q ansible-test .sdlc/run_script.sh 2>/dev/null && set -- $(printf '%s\\n' "$@" | sed 's/::.*//' | awk '!s[$0]++')
git add -A -- . >/dev/null 2>&1
git diff --cached --binary {root} > .sdlc/agent.diff
o=.sdlc/test-out
docker run --rm --platform linux/amd64 --network none -v "$PWD/.sdlc:/workspace:ro" --entrypoint /bin/bash {image} \\
  -c '. /workspace/env.sh; cd /app && git reset -q --hard {base} && git clean -qfd && {{ [ ! -s /workspace/agent.diff ] || git apply /workspace/agent.diff; }} \\
      && rm -rf .git && if [ -f /workspace/judge.sh ]; then bash /workspace/judge.sh "$@"; else bash /workspace/run_script.sh "$@"; fi' _ "$@" > $o 2>&1
rc=$?
{usage}cat $o
""" + "{verdict}\n"
# Non-Python images: the instance's own parser.py judges the run, as the grader does. Their scripts often lose the exit
# code (flipt `go test || true`, navidrome pipes into awk), so the exit code says nothing. No test parsed = fail: a
# check that ran nothing (a compile error, a name that matched no test) never counts as passing.
JUDGE_SH = r"""d=$(dirname "$0")
bash "$d/run_script.sh" "$@" > /tmp/aie.so 2> /tmp/aie.se
rc=$?
cat /tmp/aie.so /tmp/aie.se
python "$d/parser.py" /tmp/aie.so /tmp/aie.se /tmp/aie.json > /dev/null 2>&1
python - <<'PY' 2>/dev/null || echo "AIE-VERDICT fail 0 tests parsed"
import json
s = [t["status"] for t in json.load(open("/tmp/aie.json"))["tests"]]
bad = [t for t in s if t in ("FAILED", "ERROR")]
print("AIE-VERDICT", "fail" if bad or "PASSED" not in s else "pass", len(s), "tests parsed,", len(bad), "failed")
PY
exit $rc
"""
USAGE = {  # what the repo's run_script.sh takes, printed at the top of every run-tests output
    "go": "run-tests args: Go test function names (TestFoo TestBar), not files; they join into a -run regex.",
    "js": "run-tests args: test file paths. A pass/fail line from the repo's own result parser ends the output.",
    "ts": "run-tests args: test file paths (this repo may run its whole suite). A pass/fail line ends the output.",
}
# Pass/fail from pytest's last summary line, as the official grader reads results, not the exit code: some
# images exit 1 after all tests pass (qutebrowser's Xvfb prints "XIO: fatal IO error" on teardown).
# No summary line (no tests ran, a crash, git apply failed): keep the exit code. Reads $o and $rc.
# Every summary line counts (some scripts loop one pytest run per file); colour codes (ansible-test --color) are stripped.
# ansible's scripts end each run with `|| true`, so without this every ansible check "passes".
VERDICT = r"""case "$(grep -a '^AIE-VERDICT ' $o | tail -1)" in *" pass "*) exit 0;; *" fail "*) exit 1;; esac
s=$(perl -pe 's/\e\[[0-9;]*m//g' $o | grep -E "^=+ .*[0-9]+ (passed|failed|errors?)")
if echo "$s" | grep -qE "[0-9]+ (failed|errors?)"; then exit 1; elif echo "$s" | grep -qE "[0-9]+ passed"; then exit 0; fi
exit $rc"""


def extract(row, root: Path) -> Path:
    """The repo at base_commit from the image, as a fresh one-commit git repo (no history to leak)."""
    repo = root / "repo"
    repo.mkdir(parents=True)
    tar = subprocess.Popen(["docker", "run", "--rm", "--platform", "linux/amd64", "--entrypoint", "/bin/bash", image(row), "-c",
                            f"cd /app && git reset -q --hard {row['base_commit']} && git clean -qfd && tar --exclude=./.git -cf - ."],
                           stdout=subprocess.PIPE)
    subprocess.run(["tar", "-x", "-C", str(repo)], stdin=tar.stdout, check=True)
    tar.wait()
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"],
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"]):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    return repo


def ticket(row) -> dict:
    """The ticket the pipeline sees: problem statement, requirements, interface (the standard Pro agent input)."""
    text = (row["problem_statement"].strip() + "\n\n## Requirements\n" + (row.get("requirements") or "").strip()
            + "\n\n## Interface\n" + (row.get("interface") or "").strip())
    kind = "Bug" if any(x.endswith("_bug") for x in lst(row["issue_specificity"])) else "Story"
    return {"summary": row["problem_statement"].strip().splitlines()[0][:120], "description": text, "type": kind}


ARMS = {  # pipeline variants for paired runs on the same tasks (AIE_ARMS=routed,routed+plan,...)
    "routed": {"routed": True},
    "routed+plan": {"plan_review": True},
    "single+plan": {"plan_review": True, "routed": False, "coder": "haiku", "single_review": True},
    "single-sonnet": {"routed": False, "coder": "sonnet", "single_review": True},  # pair3: no plan review (off by default)
    "single-trace": {"routed": False, "coder": "sonnet", "single_review": True, "trace_rules": True},  # held50
}


def run_one(row, cap_s=3600, arm="routed") -> dict:
    import signal
    import time
    sys.path.insert(0, str(HERE.parent))
    from bench.ambig_swe import answer
    from orchestrator import build, pipeline, runner
    from orchestrator.adapters.mock import mock_adapters
    from orchestrator.gates import judge
    from orchestrator.state.machine import S
    from orchestrator.state.store import Store

    key, t0, judge_cost = "PRO-1", time.time(), [0.0]

    def scan(text, scale):
        out, c = judge.scan(text, scale)
        judge_cost[0] += c
        return out, c

    def timeout(*a):
        raise TimeoutError

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        repo = extract(row, tmp)
        rootc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
        tools = tmp / "tools"
        tools.mkdir()
        lang = row["repo_language"]
        usage = f"echo '{USAGE[lang]}'\n" if lang in USAGE else ""
        (tools / "run.sh").write_text(RUN_SH.format(root=rootc, image=image(row), base=row["base_commit"], verdict=VERDICT, usage=usage))
        iid = row["instance_id"]
        envs = [line.strip().replace("ENV", "export", 1) for kind in ("base_dockerfile", "instance_dockerfile")
                for line in fetch(f"dockerfiles/{kind}/{iid}/Dockerfile").splitlines() if line.strip().startswith("ENV")]
        tk = ticket(row)
        c = pipeline.Ctx(Store(), mock_adapters({key: tk}), repo, scan, test_cmd=f"sh {tools / 'run.sh'}", budget_usd=2.0, **ARMS[arm])
        signal.signal(signal.SIGALRM, timeout)
        signal.alarm(cap_s)
        state, err = None, ""
        try:
            t = pipeline.ticket_ready(c, key)
            for _ in range(6):
                if t.state == S.WAITING_FOR_HUMAN:
                    # AIE_ORACLE=1: the mock reporter also knows the reference fix (what they wanted), as a real
                    # reporter would; it answers only what is asked. Off: it knows only the ticket text.
                    known = tk["description"] + (("\n\nWHAT YOU ACTUALLY WANT (the fix you would accept; answer from it, "
                                                  "in plain words, never quote code):\n" + row["patch"][:20000])
                                                 if os.environ.get("AIE_ORACLE") else "")
                    t, hc = answer(c, t, known)
                    judge_cost[0] += hc
                wt = runner.create_worktree(repo, key, c.test_cmd)
                (wt / ".sdlc" / "env.sh").write_text("\n".join(envs) + "\n")
                shutil.copy(CACHE / "harness" / "run_scripts" / iid / "run_script.sh", wt / ".sdlc" / "run_script.sh")
                if lang != "python":  # Python keeps the pytest-summary verdict, so earlier runs stay comparable
                    shutil.copy(CACHE / "harness" / "run_scripts" / iid / "parser.py", wt / ".sdlc" / "parser.py")
                    (wt / ".sdlc" / "judge.sh").write_text(JUDGE_SH)
                if t.state == S.READY_FOR_PLAN and (repo / ".sdlc" / key / "plan.md").exists():
                    t = build.plan_accepted(c, key)  # bench stands in for the engineer who accepts feature plans
                t = build.drive(c, key)
                if t.state in (S.GATE_B_EVAL, S.NEEDS_CLARIFICATION) or (t.state == S.BUILDING and c.adapters["jira"].posts[-1][2].startswith(("Build rejected", "Build stopped"))):
                    break
            state = t.state.value
        except TimeoutError:
            state, err = "TIMEOUT", f"cap {cap_s}s"
        finally:
            signal.alarm(0)
        res = {"instance_id": iid, "arm": arm, "commit": subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=HERE,
               capture_output=True, text=True).stdout.strip(), "type": tk["type"], "state": state, "err": err, "minutes": round((time.time() - t0) / 60, 1),
               "agent_usd": round(sum(c.costs), 3), "judge_usd": round(judge_cost[0], 3)}
        pr = repo / ".sdlc" / key / "plan_review.jsonl"
        res["plan_review"] = [json.loads(l) for l in pr.read_text().splitlines()] if pr.exists() else []
        posts = c.adapters["jira"].posts
        res["last_jira"] = posts[-1][2][:2000] if posts else ""  # why a build was rejected or stopped
        for name in ("gate_b", "plan_questions"):
            p = repo / ".sdlc" / key / f"{name}.json"
            res[name] = json.loads(p.read_text()) if p.exists() else None
        cl = repo / ".sdlc" / key / "clarifications.md"
        res["clarifications"] = cl.read_text()[:4000] if cl.exists() else ""
        log = repo / ".sdlc" / key / "routing.jsonl"
        res["routing"] = [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []
        rv = repo / ".sdlc" / key / "reviews.jsonl"
        res["reviews"] = [json.loads(l) for l in rv.read_text().splitlines()] if rv.exists() else []
        at = repo / ".sdlc" / key / "attempts.jsonl"
        res["attempts"] = [json.loads(l) for l in at.read_text().splitlines()] if at.exists() else []
        if state == "GATE_B_EVAL":
            patch = subprocess.run(["git", "diff", "--binary", rootc, runner.branch(key)], cwd=repo,
                                   capture_output=True, text=True).stdout
            res["grade"] = grade(row, patch)
            (CACHE / "patches").mkdir(exist_ok=True)  # kept so a hidden-test miss can be diagnosed
            res["patch"] = str(CACHE / "patches" / f"{iid}-{int(t0)}.diff")
            Path(res["patch"]).write_text(patch)
        rej = repo / ".sdlc" / key / "rejected.json"
        if state == "BUILDING" and rej.exists():  # grade the rejected change too: a too-strict reject would have resolved
            patch = subprocess.run(["git", "diff", "--binary", rootc, json.loads(rej.read_text())["sha"]], cwd=repo,
                                   capture_output=True, text=True).stdout
            (CACHE / "patches").mkdir(exist_ok=True)
            res["rejected_patch"] = str(CACHE / "patches" / f"{iid}-{int(t0)}-rejected.diff")
            Path(res["rejected_patch"]).write_text(patch)
            res["rejected_grade"] = grade(row, patch)
        runner.remove_worktree(repo, key)
    res["bucket"] = (("resolved" if res["grade"]["resolved"] else "built, not resolved") if "grade" in res else
                     {"WAITING_FOR_HUMAN": "gate-stopped", "NEEDS_CLARIFICATION": "gate-stopped",
                      "GATE_A_EVAL": "no repro", "BUILDING": "build rejected", "TIMEOUT": "timeout"}.get(state, state))
    return res


def fresh(n, pool=60, shard="0/1", tag=""):
    """Baseline then run n candidates never run before, one at a time, removing each image after
    (each is ~4 GB). The candidate list grows to `pool`; the seeded order keeps earlier picks first.
    shard "k/N" takes every Nth candidate from k, so N workers split one sample; a tag writes to
    runs-<tag>-s<k>.jsonl, so a re-run of the same sample on a new pipeline skips nothing run before
    except the ids in <tag>-skip.json."""
    k, N = map(int, shard.split("/"))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("stopped"))  # so a kill still runs the cleanup below
    if not os.environ.get("AIE_CANDIDATES") and len(json.loads(CANDIDATES.read_text())) < pool:  # a fixed list never grows
        CANDIDATES.write_text(json.dumps([r["instance_id"] for r in select(load_rows(), pool)], indent=1))
    out = CACHE / (f"runs-{tag}-s{k}.jsonl" if tag else "runs.jsonl")
    arms = os.environ.get("AIE_ARMS", "routed").split(",")  # each task runs every arm, so the arms are paired
    rows_done = [json.loads(l) for l in out.read_text().splitlines()] if out.exists() else []
    pairs = {(r["instance_id"], r.get("arm", "routed")) for r in rows_done}
    done = {i for i, _ in pairs if all((i, a) in pairs for a in arms)}
    skip = CACHE / f"{tag}-skip.json"  # ids to leave out of a tagged sample, e.g. ones the pipeline was tuned on
    done |= set(json.loads(skip.read_text())) if tag and skip.exists() else set()
    ran = 0
    for i, row in enumerate(candidates()):
        if ran == n:
            break
        if i % N != k or row["instance_id"] in done:
            continue
        if subprocess.run(["docker", "volume", "create", "aie-probe"], capture_output=True).returncode:
            sys.exit("docker down or read-only; stopping so candidates are not skipped")  # a skip would mis-count them as failing baseline
        subprocess.run(["docker", "pull", "-q", "--platform", "linux/amd64", image(row)], capture_output=True)
        try:
            if not check_clean(row):
                continue
            for arm in arms:
                if (row["instance_id"], arm) in pairs:
                    continue
                res = run_one(row, arm=arm)
                with open(out, "a") as f:
                    f.write(json.dumps(res) + "\n")
                print(f"{arm:12} {res['bucket']:22} {res['instance_id'][9:70]} {res['minutes']}m agent ${res['agent_usd']} "
                      f"judge ${res['judge_usd']}", flush=True)
            ran += 1
        finally:  # containers left by a killed grade or run-tests, then the image
            ids = subprocess.run(["docker", "ps", "-aq", "--filter", f"ancestor={image(row)}"], capture_output=True, text=True).stdout.split()
            if ids:
                subprocess.run(["docker", "rm", "-f", *ids], capture_output=True)
            subprocess.run(["docker", "rmi", "-f", image(row)], capture_output=True)
    print(f"ran {ran}; details: {out}")


def run(n, ids=()):
    clean = set(json.loads((CACHE / "clean.json").read_text()))
    rows = [r for r in candidates() if r["instance_id"] in clean and (not ids or any(i in r["instance_id"] for i in ids))][:n]
    out = CACHE / "runs.jsonl"
    for row in rows:
        res = run_one(row)
        with open(out, "a") as f:
            f.write(json.dumps(res) + "\n")
        print(f"{res['bucket']:22} {res['instance_id'][9:70]} {res['minutes']}m agent ${res['agent_usd']} judge ${res['judge_usd']}",
              flush=True)
    print(f"details: {out}")


if __name__ == "__main__":
    if len(sys.argv) < 3 or sys.argv[1] not in ("baseline", "run", "fresh"):
        sys.exit(__doc__)
    if sys.argv[1] == "run":
        run(int(sys.argv[2]), sys.argv[3:])  # optional id substrings pick instances
    elif sys.argv[1] == "fresh":
        fresh(int(sys.argv[2]), *map(int, sys.argv[3:4]), *sys.argv[4:6])  # fresh N [POOL [k/N [TAG]]]
    else:
        baseline(int(sys.argv[2]))
