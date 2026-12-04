"""Gate B in-repo scout (spec section 5): auto-ship only if every rule passes."""
from orchestrator.policy import DEFAULT_PROTECTED, MAX_FILES, is_protected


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
