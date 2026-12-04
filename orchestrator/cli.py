"""Run the pipeline for real: Jira and Slack through Claude Code's connectors, GitHub through gh.

Config (in the target repo, .sdlc/config.json):
  {"jira": {"cloud_id": "..."}, "slack": {"channel_id": "C..."}, "github": {"repo": "owner/name", "issue": 123},
   "test_cmd": "python3 -m pytest -q", "workload_type": "api"}
Slack and GitHub are optional; questions meant for them go to Jira when they are not set.

Usage (from the target repo):
  python3 -m orchestrator.cli ready KEY     # a ticket became ai-ready: hydrate, Gate A, then build what it can
  python3 -m orchestrator.cli poll          # fetch answers, run timers, continue tickets that can move
  python3 -m orchestrator.cli accept KEY    # an engineer or lead accepted a feature/system plan
  python3 -m orchestrator.cli edited KEY    # the Jira ticket changed during a build
"""
import json
import sys
from pathlib import Path

from orchestrator import build, pipeline
from orchestrator.adapters.connectors import ConnectorJira, ConnectorSlack, GhGitHub
from orchestrator.state.store import Store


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
