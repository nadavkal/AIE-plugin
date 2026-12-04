# aie-plugin

Agentic SDLC pipeline from `docs/plan.md` (intent → spec → plan in `docs/`). Built in slices; this repo is a Claude Code plugin (`.claude-plugin/`, `hooks/`) plus the `orchestrator/` package the hooks import.

- Test: `python3 -m pytest -q` (stdlib + pytest only, no network).
- Benchmark (paid, ~$0.05/instance on Sonnet): `python3 -m bench.ambig_swe --n 8 [--check]`; control with `--useless` (every answer is "thanks, will check"). Results go to `bench/results/` (gitignored).
- Protected paths and the 10-file cap live in `orchestrator/policy.py`; a target repo overrides them in `.sdlc/config.json`.
- Repro-first: the edit hook trusts only `.sdlc/<KEY>/repro.json` written by `python3 <plugin root>/orchestrator/repro.py KEY -- <cmd>`.

## Built
- Slice 1: state machine + SQLite store, pre-edit guard hook, Gate A decision + LLM scan, Gate B scout (function), Ask-a-Human router (≤5 questions, Slack→Jira mirror), mock Jira/Slack/GitHub adapters.
- Slice 2: hydrator (`.sdlc/<KEY>/intent.md`, `clarifications.md`, `active.json`), event driver `orchestrator/pipeline.py` (ticket_ready / reply / tick, resumes from disk), 2-round question cap, `skills/sdlc-enrichment`.
- Slice 3: per-ticket worktree runner (`orchestrator/runner.py`), repro → plan → build phases (`orchestrator/build.py`), `agents/verifier.md`, Jira-edit cancel. Live: `python3 -m bench.synthetic` (~$0.15), `python3 -m bench.swe_one bench/data/swe_sympy-18698.json` (Docker, ~$0.30; `--single` for one Sonnet agent). Results 2026-12-04: single Sonnet reached Gate B 3/3 but failed the hidden test 3/3; routed failed 3 runs on split problems (since fixed), then RESOLVED 1/1 (one task on gw:glm5.3, Opus review PASS). n is tiny: plumbing evidence, not a resolve rate.

- SWE-bench Pro v1 (`python3 -m bench.swe_pro run N`, Docker, official grader; `baseline N` checks gold/empty). Run 2026-12-04, 5 Python instances: 2 resolved, 1 built but failed hidden tests, 2 build rejected (one: Opus blocked twice on a security task; one: a re-split ran out). 99 min, $3.95 agent + $0.08 judge (gateway models unpriced). Vacuous checks (check already passes) hit 3/5; the re-split handled them. n=5: plumbing evidence, not a rate. Each result now logs the pipeline's last Jira message (`last_jira`). Misses, root-caused: (1) 14 of 21 "blocked" results were agents that said done; a greedy JSON match broke on braces in their prose (fixed: `llm.last_json`). (2) A check on a test file the task edits was flagged vacuous (fixed: exempt). (3) openlibrary f8cc: the hidden test expects feed keys `ISBN13` and a scalar `isbn_13`; the spec never names them and Gate A passed it. Spec ambiguity, not fixed. Re-run after fixes (2026-12-05): ansible d9f1866 RESOLVED (17.9m, $0.45); qutebrowser 77c3557 built, fails 1 of 28 (`test_str`: the benchmark's requirements give a format its unchanged test contradicts; the agent edited the test to match the requirements); openlibrary f8cc11d still fails (as expected). Combined: 3/5 resolved. Guard added: an edit that removes or changes lines of an existing test is named to the Opus reviewer (FAIL unless the goal asks for that behaviour) and listed in the build's Jira message for a human. It would not have saved qutebrowser: there the requirements did ask for the new format.
- Model routing: `python3 -m orchestrator.models` lists every model (Claude, 9Router, OpenRouter via 9Router; prices where known). The build splits the plan into ≤6 atomic tasks (`orchestrator/routed.py`); each runs on the cheapest rung of `routing.json`'s ladder (gw:glm5.3 → gw:qwen3.8 → haiku → sonnet → opus) and is kept only if its diff stays in its files, its check fails before and passes after, and an Opus review says PASS; else one retry, then the next rung. Log: `.sdlc/<KEY>/routing.jsonl`. `security`/`production`/`money` tasks never use the gateway.
- Connectors: Jira and Slack go through Claude Code's claude.ai connectors (`orchestrator/adapters/connectors.py`, one Haiku call per operation, one tool per call enforced by `hooks/connector_guard.py`); GitHub through `gh`. `pipeline.poll` replaces webhooks. Real runs: `python3 <aie-plugin>/orchestrator/cli.py ready|poll|accept|edited` from the target repo. Read-only live check: `python3 -m bench.connector_smoke [KEY]`. Connector results are parsed from the raw tool output (stream-json), never from the model's words.

## Deferred
Live connector writes (waiting on a test issue/channel and approval), real PR on a remote, Gate B wiring after `GATE_B_EVAL`, parallel task worktrees, the agent itself in a container, code-simplifier agent, observability connectors, `spec.md` drafting, artifact commits + SHA sync to Jira, Stage 6 monitor, agentic PR review and evals workflows, Gate B CI wrapper, a resolve-rate run on SWE-bench Pro (n≥50).

## Known limits
- Pipeline agent runs are sandboxed by `hooks/sandbox_guard.py` (Bash = `./.sdlc/run-tests` only, file tools = worktree only); `claude --allowedTools` alone did NOT hold in headless runs. Check live with `python3 -m bench.sandbox_smoke` (~$0.03). Interactive sessions get only the edit guard; Bash there can still write files.
- Gateway (9Router) model cost is unknown for subscription/combo ids; the routing log records None. OpenRouter ids are priced from OpenRouter's public list.
- Gateway agents see repo content (sent to third-party providers). Secret-like files are blocked by the sandbox hook; tagged sensitive tasks stay on Claude.
- The ladder order is a seed (from nadav-kit), not measured. Read `routing.jsonl` pass rates before adding or reordering rungs.
- Connector calls need Claude Code's normal user settings (claude.ai connectors don't load with `--setting-sources ""`), so the user's own plugins and hooks run too; calls run from an empty temp folder.
- Live-verified connector paths (2026-12-04, reads only): Atlassian site lookup, Jira issue read (type, description word for word), Jira comments, one-tool guard. NOT run live: every write (Jira comment/transition/labels, Slack send), Slack thread read (parser built from slack_read_channel's markdown). Write parameter names were checked against the loaded tool schemas.
- A connector failure part-way through sending a question batch saves nothing, so a retry can post the questions twice.
- Routed builds have no total cap: up to 10 paid agent runs per task (5 rungs × 2), and the split can run twice. Each `drive` call can pay that again for a rejected build.
- Tests the agents write run on the host as the user (only env vars are hidden by `env -i`) unless `test_cmd` is a container, as in `bench/swe_one.py`.
- A rejected build leaves the ticket in BUILDING with no retry cap; each `drive` call pays for one more build.
- The build prompt asks the agent to use the verifier subagent; nothing confirms it did.
- Gate B takes `breaking_contract` as an input. No static API/schema diff check yet.
- A non-answer ("thanks, will check") does not accept the recommended defaults; the judge keeps the question open (Nadav, 2026-12-04). This is a prompt rule, not a code check: `--useless` control 0/12 reached READY.
- The agent runs on the host (its tools are limited, not containerised). Third-party test code runs only in Docker.
- sympy's runner exits 1 on an import error too, so `repro.py` can read a broken test as "failing". The verify step (must pass after the fix) catches most of these.
- `repro.py KEY -- false` records "failing". It checks the exit code, not that the test targets the bug.
