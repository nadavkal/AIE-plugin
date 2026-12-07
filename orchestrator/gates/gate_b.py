"""Gate B in-repo scout (spec section 5): auto-ship only if every rule passes."""
import re

from orchestrator.policy import DEFAULT_PROTECTED, MAX_FILES, is_protected, is_test

DEF = re.compile(r"([-+])\s*(?:async\s+)?(?:def|class)\s+([A-Za-z]\w*)")
ASSIGN = re.compile(r"\+([A-Za-z]\w*)\s*=")


def removed_names(diff: str) -> list[str]:
    """Public functions and classes a unified diff deletes from non-test Python files and does not define again
    in the same file ("path: name"). A static stand-in for a breaking-API check: callers outside the diff may use them.
    ponytail: text match on def/class lines; a name moved to another file counts as removed (a human looks)."""
    out, f, gone, added = [], None, set(), set()
    for line in diff.splitlines() + ["diff --git a/ b/"]:
        if line.startswith("diff --git"):
            out += [f"{f}: {n}" for n in sorted(gone - added)] if f else []
            path = line.split(" b/")[-1]
            f, gone, added = (path if path.endswith(".py") and not is_test(path) else None), set(), set()
        elif f and not line.startswith(("---", "+++")):
            if m := DEF.match(line):
                (gone if m[1] == "-" else added).add(m[2])
            elif m := ASSIGN.match(line):  # an alias (old = new) keeps the name
                added.add(m[1])
    return out


def scout(changes, *, base_top_dirs, tests_passed, review_passed, breaking_contract=False,
          active_p1=False, protected=DEFAULT_PROTECTED, max_files=MAX_FILES) -> list[str]:
    """changes: [(status, path)] as from `git diff --name-status` (new path for renames).
    Returns the failed rules; an empty list means auto-ship."""
    paths = [p.replace("\\", "/") for _, p in changes]
    failed = []
    if len(paths) > max_files:
        failed.append(f"files: {len(paths)} > {max_files}")
    hit = [p for p in paths if is_protected(p, protected)]
    if hit:
        failed.append("protected paths: " + ", ".join(hit))
    new_top = sorted({p.split("/")[0] for p in paths if "/" in p and p.split("/")[0] not in base_top_dirs})
    if new_top:
        failed.append("new top-level dirs (CODEOWNERS review): " + ", ".join(new_top))
    if breaking_contract:
        failed.append("breaking API/schema change")
    if not tests_passed:
        failed.append("tests not green")
    if not review_passed:
        failed.append("agentic review not passed")
    if active_p1:
        failed.append("active P1 incident on repo")
    return failed
