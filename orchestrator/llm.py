"""One headless Claude call returning parsed JSON. Isolated: no tools, no settings, no MCP, no saved session."""
import json
import re
import subprocess

MODEL = "sonnet"


def ask_json(system: str, user: str, *, model=MODEL, budget_usd=0.5) -> tuple[dict, float]:
    try:
        r = _run(system, user, model, budget_usd)
    except subprocess.TimeoutExpired:
        raise RuntimeError("claude call timed out after 300 s") from None
    if not r.stdout.strip():
        raise RuntimeError(f"claude exited {r.returncode} with no output: {r.stderr[-500:]}")
    out = json.loads(r.stdout)
    if out.get("is_error"):
        raise RuntimeError(f"claude call failed: {out.get('result')}")
    text = out["result"].strip()
    found = last_json(text)
    if found is None:
        raise ValueError(f"no JSON in reply: {text[:300]}")
    return found, out.get("total_cost_usd", 0.0)


def _run(system, user, model, budget_usd):
    return subprocess.run(
        ["claude", "-p", "--model", model, "--output-format", "json", "--tools", "",
         "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence",
         "--system-prompt", system, "--max-budget-usd", str(budget_usd)],
        input=user,  # stdin, not argv: a prompt starting with "---" would parse as a flag
        capture_output=True, text=True, timeout=300,
    )


def last_json(text):
    """The last top-level JSON object in the reply, or None. Prose around it may hold braces of its own
    (code like `{'a': 1}`), so a greedy first-{-to-last-} match is not used."""
    dec, spans = json.JSONDecoder(), []
    for m in re.finditer(r"\{", text):
        if spans and m.start() < spans[-1][1]:
            continue  # inside an object already found
        try:
            obj, end = dec.raw_decode(text, m.start())
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            spans.append((m.start(), end, obj))
    return spans[-1][2] if spans else None
