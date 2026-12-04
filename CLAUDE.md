# aie-plugin

Agentic SDLC pipeline from `docs/plan.md` (intent → spec → plan in `docs/`). Built in slices; this repo is a Claude Code plugin (`.claude-plugin/`, `hooks/`) plus the `orchestrator/` package the hooks import.

- Test: `python3 -m pytest -q` (stdlib + pytest only, no network).
- Benchmark (paid, ~$0.02/instance on Sonnet): `python3 -m bench.ambig_swe --n 8`. Results go to `bench/results/` (gitignored).
- Protected paths and the 10-file cap live in `orchestrator/policy.py`; a target repo overrides them in `.sdlc/config.json`.
- Repro-first: the edit hook trusts only `.sdlc/<KEY>/repro.json` written by `python -m orchestrator.repro KEY -- <cmd>`.

## Built (slice 1)
State machine + SQLite store, pre-edit guard hook, Gate A decision + LLM scan, Gate B scout (function), Ask-a-Human router (≤5 questions, Slack→Jira mirror), mock Jira/Slack/GitHub adapters.

## Deferred
Webhook ingress and signatures, real MCP hydrator, Stage 6 monitor, agentic PR review and evals workflows, Gate B CI wrapper, repro runs inside SWE-bench Docker, building and grading fixes.

## Known limits
- The edit hook covers Write/Edit tools only. A Bash command can still write files, including `repro.json`.
- Gate B takes `breaking_contract` as an input. No static API/schema diff check yet.
- The repro rule is inert until something writes `.sdlc/active.json`. Nothing does yet; the orchestrator runner will.
- `repro.py KEY -- false` records "failing". It checks the exit code, not that the test targets the bug.
