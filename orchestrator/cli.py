"""Run the pipeline for real: Jira and Slack through Claude Code's connectors, GitHub through gh.

Config (in the target repo, .sdlc/config.json):
  {"jira": {"cloud_id": "..."}, "slack": {"channel_id": "C..."}, "github": {"repo": "owner/name", "issue": 123},
   "test_cmd": "python3 -m pytest -q", "workload_type": "api"}
Slack and GitHub are optional; questions meant for them go to Jira when they are not set.

Usage (from the target repo; <aie> is the aie-plugin folder):
  python3 <aie>/orchestrator/cli.py ready KEY     # a ticket became ai-ready: hydrate, Gate A, then build what it can
  python3 <aie>/orchestrator/cli.py poll          # fetch answers, run timers, continue tickets that can move
  python3 <aie>/orchestrator/cli.py accept KEY    # an engineer or lead accepted a feature/system plan
  python3 <aie>/orchestrator/cli.py edited KEY    # the Jira ticket changed during a build
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # runnable from the target repo as a script
from orchestrator import build, pipeline  # noqa: E402
from orchestrator.adapters.connectors import ConnectorJira, ConnectorSlack, GhGitHub  # noqa: E402
from orchestrator.state.store import Store  # noqa: E402


def context(repo=".") -> pipeline.Ctx:
    repo = Path(repo).resolve()
    cfg = json.loads(Path(repo, ".sdlc", "config.json").read_text())
    adapters = {"jira": ConnectorJira(cfg["jira"]["cloud_id"])}
    if cfg.get("slack"):
        adapters["slack"] = ConnectorSlack(cfg["slack"]["channel_id"])
    if cfg.get("github"):
        adapters["github"] = GhGitHub(cfg["github"]["repo"], cfg["github"]["issue"])
    kw = {"test_cmd": cfg["test_cmd"]} if cfg.get("test_cmd") else {}
    return pipeline.Ctx(Store(repo / ".sdlc" / "pipeline.db"), adapters, repo, **kw)


def main(argv):
    if not argv or argv[0] not in ("ready", "poll", "accept", "edited") or (argv[0] != "poll" and len(argv) != 2):
        sys.exit(__doc__)
    c = context()
    cmd = argv[0]
    if cmd == "ready":
        pipeline.ticket_ready(c, argv[1])
        keys = [argv[1]]
    elif cmd == "accept":
        build.plan_accepted(c, argv[1])
        keys = [argv[1]]
    elif cmd == "edited":
        build.issue_updated(c, argv[1])
        keys = [argv[1]]
    else:
        answered = pipeline.poll(c)
        pipeline.tick(c)
        keys = sorted({c.store.thread(th)[0] for th in answered})
    for key in keys:
        t = build.drive(c, key)
        print(f"{key}: {t.state.value}")


if __name__ == "__main__":
    main(sys.argv[1:])
