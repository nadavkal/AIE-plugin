import subprocess

from orchestrator import runner


def test_rm_deletes_tracked_files_inside_the_worktree_only(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n")
    (tmp_path / "outside.txt").write_text("keep\n")
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"],
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"]):
        subprocess.run(cmd, cwd=repo, check=True)
    wt = runner.create_worktree(repo, "RM-1", "true")
    rm = lambda *a: subprocess.run([runner.RM, *a], cwd=wt, capture_output=True).returncode
    assert rm("a.py") == 0 and not (wt / "a.py").exists()
    assert rm("../../outside.txt") != 0 and (tmp_path / "outside.txt").exists()
    assert rm(".sdlc/run-tests") != 0 and (wt / ".sdlc" / "run-tests").exists()
    (wt / "dbg.py").write_text("1\n")  # a file the agent made, staged by run-tests' `git add -A`, then edited
    subprocess.run(["git", "add", "-A"], cwd=wt, check=True)
    (wt / "dbg.py").write_text("")
    assert rm("dbg.py") == 0 and not (wt / "dbg.py").exists()
    assert runner.changed(wt) == ["a.py"]
    runner.remove_worktree(repo, "RM-1")


def test_ansible_test_ids_become_files(tmp_path):
    import pytest
    swe_pro = pytest.importorskip("bench.swe_pro")
    line = next(l for l in swe_pro.RUN_SH.splitlines() if l.startswith("grep -q ansible-test"))
    (tmp_path / ".sdlc").mkdir()
    show = lambda *a: subprocess.run(["sh", "-c", line + '; printf "[%s]" "$@"', "_", *a], cwd=tmp_path,
                                     capture_output=True, text=True).stdout
    (tmp_path / ".sdlc" / "run_script.sh").write_text("ansible-test units")
    assert show("t/a.py::x", "t/a.py::y", "t/b.py") == "[t/a.py][t/b.py]"
    (tmp_path / ".sdlc" / "run_script.sh").write_text("pytest")
    assert show("t/a.py::x", "-k", "x y") == "[t/a.py::x][-k][x y]"
