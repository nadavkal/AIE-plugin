# aie-plugin

Agentic SDLC pipeline from `docs/plan.md` (intent → spec → plan in `docs/`). Built in slices; this repo is a Claude Code plugin (`.claude-plugin/`, `hooks/`) plus the `orchestrator/` package the hooks import.

- Test: `python3 -m pytest -q` (stdlib + pytest only, no network).
- Benchmark (paid, ~$0.05/instance on Sonnet): `python3 -m bench.ambig_swe --n 8 [--check]`; control with `--useless` (every answer is "thanks, will check"). Results go to `bench/results/` (gitignored).
- Protected paths and the 10-file cap live in `orchestrator/policy.py`; a target repo overrides them in `.sdlc/config.json`.
- Repro-first: the edit hook trusts only `.sdlc/<KEY>/repro.json` written by `python3 <plugin root>/orchestrator/repro.py KEY -- <cmd>`.

## Built
- Slice 1: state machine + SQLite store, pre-edit guard hook, Gate A decision + LLM scan, Gate B scout (function), Ask-a-Human router (≤5 questions, Slack→Jira mirror), mock Jira/Slack/GitHub adapters.
- Slice 2: hydrator (`.sdlc/<KEY>/intent.md`, `clarifications.md`, `active.json`), event driver `orchestrator/pipeline.py` (ticket_ready / reply / tick, resumes from disk), 2-round question cap, `skills/sdlc-enrichment`.
- Slice 3: per-ticket worktree runner (`orchestrator/runner.py`), repro → plan → build phases (`orchestrator/build.py`), `agents/verifier.md`, Jira-edit cancel. Live: `python3 -m bench.synthetic` (~$0.15), `python3 -m bench.swe_one bench/data/swe_sympy-18698.json` (Docker, ~$0.35; reaches Gate B, NOT resolved by the hidden test).

## Deferred
Webhook ingress and signatures, real PR on a remote, Gate B wiring after `GATE_B_EVAL`, parallel task worktrees, the agent itself in a container, code-simplifier agent, real Jira/Slack/observability connectors, `spec.md` drafting, artifact commits + SHA sync to Jira, Stage 6 monitor, agentic PR review and evals workflows, Gate B CI wrapper, a multi-instance resolve-rate benchmark.

## Known limits
- Pipeline agent runs are sandboxed by `hooks/sandbox_guard.py` (Bash = `./.sdlc/run-tests` only, file tools = worktree only); `claude --allowedTools` alone did NOT hold in headless runs. Check live with `python3 -m bench.sandbox_smoke` (~$0.03). Interactive sessions get only the edit guard; Bash there can still write files.
- A rejected build leaves the ticket in BUILDING with no retry cap; each `drive` call pays for one more build.
- The build prompt asks the agent to use the verifier subagent; nothing confirms it did.
- Gate B takes `breaking_contract` as an input. No static API/schema diff check yet.
- A non-answer ("thanks, will check") does not accept the recommended defaults; the judge keeps the question open (Nadav, 2026-12-04). This is a prompt rule, not a code check: `--useless` control 0/12 reached READY.
- The agent runs on the host (its tools are limited, not containerised). Third-party test code runs only in Docker.
- sympy's runner exits 1 on an import error too, so `repro.py` can read a broken test as "failing". The verify step (must pass after the fix) catches most of these.
- `repro.py KEY -- false` records "failing". It checks the exit code, not that the test targets the bug.
