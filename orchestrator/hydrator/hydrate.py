"""Build .sdlc/<KEY>/intent.md from Jira, logs and the local checkout (spec section 3 frontmatter).

Sources come in through adapters (mock today, MCP-backed later). Answers live in clarifications.md,
which this never rewrites, so they survive every re-hydration.
"""
import json
import subprocess
from pathlib import Path

SCALES = {"bug": "bug", "epic": "system"}  # Jira issue type -> scale; anything else is a feature


def sdlc_dir(repo, key) -> Path:
    d = Path(repo, ".sdlc", key)
    d.mkdir(parents=True, exist_ok=True)
    return d


def repo_context(repo: Path) -> str:
    parts = []
    claude_md = repo / "CLAUDE.md"
    if claude_md.exists():
        parts.append("CLAUDE.md:\n" + "\n".join(claude_md.read_text().splitlines()[:60]))
    for owners in ("CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS"):
        if (repo / owners).exists():
            parts.append(f"{owners}:\n" + (repo / owners).read_text().strip())
            break
    skills = sorted(p.parent.name for p in repo.glob(".claude/skills/*/SKILL.md"))
    if skills:
        parts.append("Skills: " + ", ".join(skills))
    log = subprocess.run(["git", "log", "-10", "--oneline"], cwd=repo, capture_output=True, text=True)
    if log.returncode == 0 and log.stdout.strip():
        parts.append("Recent commits:\n" + log.stdout.strip())
    return "\n\n".join(parts) or "none found"


def add_questions(repo, key, rnd, rendered):
    with open(sdlc_dir(repo, key) / "clarifications.md", "a") as f:
        f.write(f"### Round {rnd} questions\n{rendered}\n\n")


def add_answer(repo, key, rnd, channel, text):
    with open(sdlc_dir(repo, key) / "clarifications.md", "a") as f:
        f.write(f"### Round {rnd} answer ({channel})\n{text}\n\n")


def hydrate(t, adapters, repo) -> tuple[str, str]:
    """Write intent.md and active.json for ticket t. Returns (intent text, scale)."""
    repo = Path(repo)
    issue = adapters["jira"].get_issue(t.key)
    scale = SCALES.get(issue.get("type", "").lower(), "feature")
    cfg_path = repo / ".sdlc" / "config.json"
    workload = json.loads(cfg_path.read_text()).get("workload_type", "unknown") if cfg_path.exists() else "unknown"
    d = sdlc_dir(repo, t.key)
    clar = d / "clarifications.md"
    channel, thread = next(iter(t.threads.items()), ("", ""))
    front = {
        "jira_key": t.key, "workload_type": workload, "scale": scale, "status": t.state.value.lower(),
        "correlation_id": t.correlation_id, "clarification_channel": channel, "clarification_thread_id": thread,
    }
    signals = adapters["logs"].search(t.key) if "logs" in adapters else []
    text = "\n".join([
        "---", *(f"{k}: {json.dumps(v)}" for k, v in front.items()), "---", "",
        f"# {t.key}: {issue.get('summary', '')}", "",
        f"Priority: {issue.get('priority', t.priority)} | Reporter: {issue.get('reporter', 'unknown')}", "",
        "## Ticket", issue.get("description", "").strip(), "",
        "## Signals", "\n".join(signals) or "none found", "",
        "## Repo context", repo_context(repo), "",
        "## Clarifications", clar.read_text().strip() if clar.exists() else "none yet", "",
    ])
    (d / "intent.md").write_text(text)
    (repo / ".sdlc" / "active.json").write_text(json.dumps({"jira_key": t.key, "scale": scale}))
    return text, scale
