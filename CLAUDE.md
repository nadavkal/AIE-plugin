# aie-plugin

Agentic SDLC pipeline from `docs/plan.md` (intent → spec → plan in `docs/`). Built in slices; this repo is a Claude Code plugin (`.claude-plugin/`, `hooks/`) plus the `orchestrator/` package the hooks import.

- Test: `python3 -m pytest -q` (stdlib + pytest only, no network).
- Benchmark (paid, ~$0.05/instance on Sonnet): `python3 -m bench.ambig_swe --n 8 [--check]`; control with `--useless` (every answer is "thanks, will check"). Results go to `bench/results/` (gitignored).
- Protected paths and the 10-file cap live in `orchestrator/policy.py`; a target repo overrides them in `.sdlc/config.json`.
- Repro-first: the edit hook trusts only `.sdlc/<KEY>/repro.json` written by `python3 <plugin root>/orchestrator/repro.py KEY -- <cmd>`.

## Built
- Slice 1: state machine + SQLite store, pre-edit guard hook, Gate A decision + LLM scan, Gate B scout (function), Ask-a-Human router (≤5 questions, Slack→Jira mirror), mock Jira/Slack/GitHub adapters.
- Slice 2: hydrator (`.sdlc/<KEY>/intent.md`, `clarifications.md`, `active.json`), event driver `orchestrator/pipeline.py` (ticket_ready / reply / tick, resumes from disk), 2-round question cap, `skills/sdlc-enrichment`.
- Plan review (`Ctx.plan_review`, off: pair2 resolved +1 of 22 at +39% cost, bar was +3): the planner records behaviour, assumptions with file:line, behaviour to keep, and checks (`.sdlc/<KEY>/plan.json`); a fresh Sonnet reviewer with read-only repo access checks it (`plan_review.jsonl`); one revision, then build anyway (aie-oss's hard stop lost 21 of 136 Pro tasks). The KEEP list goes to every code reviewer. An open product decision found here is not sent back to the human yet. Single-coder build (`routed=False`, `coder`, `single_review`; the default since pair3): one Sonnet agent builds the whole plan, an Opus review of the whole change, one repair that keeps the rejected change. haiku as the one coder resolved 6/22 in pair2.
- Slice 3: per-ticket worktree runner (`orchestrator/runner.py`), repro → plan → build phases (`orchestrator/build.py`), `agents/verifier.md`, Jira-edit cancel. Live: `python3 -m bench.synthetic` (~$0.15), `python3 -m bench.swe_one bench/data/swe_sympy-18698.json` (Docker, ~$0.30; `--single` for one Sonnet agent). Results 2026-12-04: single Sonnet reached Gate B 3/3 but failed the hidden test 3/3; routed failed 3 runs on split problems (since fixed), then RESOLVED 1/1 (one task on gw:glm5.3, Opus review PASS). n is tiny: plumbing evidence, not a resolve rate.

- SWE-bench Pro v1 (`python3 -m bench.swe_pro run N` / `fresh N POOL k/K TAG`, Docker, official grader; `baseline N` checks gold/empty; `AIE_ARMS=a,b` runs each task on every arm, paired). Results so far: fresh-20 18/20 after re-runs (tuned on); n50v2 27/50 first try (DeepSeek-first ladder); misses are mostly spec gaps and edits to behaviour the ticket never asked to change. Each graded diff is kept in `~/.cache/aie-swe-pro/patches/`. Full run log, root causes and every fix: `docs/results.md`. ~1/3 of tasks flip run to run, so a 1-2 task gap at n≈20-50 is noise.
- Model routing: `python3 -m orchestrator.models` lists every model (Claude, 9Router, OpenRouter via 9Router; prices where known). The build splits the plan into ≤6 atomic tasks (`orchestrator/routed.py`); each runs on the cheapest rung of `routing.json`'s ladder (haiku → sonnet → opus, all on the Claude account since 2026-12-07; DeepSeek and glm5.3 via 9Router are gone, the gateway code stays) and is kept only if its diff stays in its files, its check fails before and passes after, and an Opus review says PASS; else one retry, then the next rung. Log: `.sdlc/<KEY>/routing.jsonl`. `security`/`production`/`money` tasks never use the gateway.
- Connectors: Jira and Slack go through Claude Code's claude.ai connectors (`orchestrator/adapters/connectors.py`, one Haiku call per operation, one tool per call enforced by `hooks/connector_guard.py`); GitHub through `gh`. `pipeline.poll` replaces webhooks. Real runs: `python3 <aie-plugin>/orchestrator/cli.py ready|poll|accept|edited` from the target repo. Read-only live check: `python3 -m bench.connector_smoke [KEY]`. Connector results are parsed from the raw tool output (stream-json), never from the model's words.

## Deferred
Live connector writes (waiting on a test issue/channel and approval), real PR on a remote, Gate B wiring after `GATE_B_EVAL`, parallel task worktrees, the agent itself in a container, code-simplifier agent, observability connectors, `spec.md` drafting, artifact commits + SHA sync to Jira, Stage 6 monitor, agentic PR review and evals workflows, Gate B CI wrapper, a resolve-rate run on SWE-bench Pro (n≥50).

## Known limits
- No live writes (Jira, Slack, GitHub) until the company approves production use (Nadav, 2026-12-07). A working rule, not a code check (Nadav): do not run anything that writes live; reads are fine.
- Pipeline agent runs are sandboxed by `hooks/sandbox_guard.py` (Bash = `./.sdlc/run-tests` only, file tools = worktree only); `claude --allowedTools` alone did NOT hold in headless runs. Check live with `python3 -m bench.sandbox_smoke` (~$0.03). Interactive sessions get only the edit guard; Bash there can still write files.
- Gateway (9Router) model cost is unknown for subscription/combo ids; the routing log records None. OpenRouter ids are priced from OpenRouter's public list.
- Gateway agents see repo content (sent to third-party providers). Secret-like files are blocked by the sandbox hook; tagged sensitive tasks stay on Claude.
- glm5.3 sometimes returns an empty reply: it loops until the 40-turn cap (confirmed 2026-12-05: 5 of 5 logged `error_max_turns after 41 turns`). These log as `no_reply` and do not count as refusals.
- The ladder order is a seed (from nadav-kit), not measured. Read `routing.jsonl` pass rates before adding or reordering rungs.
- Connector calls need Claude Code's normal user settings (claude.ai connectors don't load with `--setting-sources ""`), so the user's own plugins and hooks run too; calls run from an empty temp folder.
- Live-verified connector paths (2026-12-04, reads only): Atlassian site lookup, Jira issue read (type, description word for word), Jira comments, one-tool guard. NOT run live: every write (Jira comment/transition/labels, Slack send), Slack thread read (parser built from slack_read_channel's markdown). Write parameter names were checked against the loaded tool schemas.
- A connector failure part-way through sending a question batch saves nothing, so a retry can post the questions twice.
- Ticket caps (`build.MAX_BUILDS` = 2 builds, `build.SPEND_CAP` = $15 over every drive call, kept in `.sdlc/<KEY>/spend.json`): after either, the ticket stays in BUILDING and the Jira message says a human decides. Within one build a routed task can still use up to 6 agent runs (3 rungs × 2) before the cap stops it.
- Tests the agents write run on the host as the user (only env vars are hidden by `env -i`) unless `test_cmd` is a container, as in `bench/swe_one.py`.
- The build prompt asks the agent to use the verifier subagent; nothing confirms it did.
- Gate B takes `breaking_contract` as an input. No static API/schema diff check yet.
- A non-answer ("thanks, will check") does not accept the recommended defaults; the judge keeps the question open (Nadav, 2026-12-04). This is a prompt rule, not a code check: `--useless` control 0/12 reached READY.
- The agent runs on the host (its tools are limited, not containerised). Third-party test code runs only in Docker.
- sympy's runner exits 1 on an import error too, so `repro.py` can read a broken test as "failing". The verify step (must pass after the fix) catches most of these.
- `repro.py KEY -- false` records "failing". It checks the exit code, not that the test targets the bug.

## Paired run pair1 (pre-registered 2026-12-07, before any result)
Ladder is Claude-only now (haiku → sonnet → opus; DeepSeek via 9Router dropped, Nadav 2026-12-07). Arms (`AIE_ARMS`, `bench/swe_pro.py` ARMS), each run on the same 21 SWE-bench Pro Python tasks never run before (`pair1-skip.json` = every id in any earlier run): `routed` (today's pipeline), `routed+plan` (structured plan + fresh Sonnet plan reviewer, one revision, KEEP list to every code reviewer), `single+plan` (same plan, one haiku coder, Opus review of the whole change, one repair). Bars: plan review goes on by default only if `routed+plan` resolves at least 3 more than `routed`; otherwise it stays off (it costs more). `single+plan` becomes the default build only if it resolves at least as many as `routed+plan` minus 1 at lower cost or time. n=21: a 1-2 task gap is noise.

Result (pair2, 22 tasks, 2026-12-07): routed 14, routed+plan 15 (+39% cost), single+plan 6. Neither bar met; defaults unchanged. Details: `docs/results.md`.

## Paired run pair3 (pre-registered 2026-12-07, before any result)
Two harness faults found after pair2 (both hit feature tickets, which have no repro commit): the bench's `run-tests` failed with exit 128 on an unchanged worktree (`git apply` of an empty diff), so no test could run before the agent's first edit; and the build prompt told feature builds to keep a "committed repro test" that does not exist. Fixed, plus single build changes: a "blocked" reply with a change goes on to the checks and the review; a repair keeps the rejected change. Arms on the same 22 pair2 tasks (`pair3-skip.json` = every other candidate): `routed` (default) and `single-sonnet` (one Sonnet coder, no plan review, Opus review of the whole change, one repair). Bar: `single-sonnet` becomes the default build only if it resolves at least `routed` − 1 and costs less or takes less build time. Otherwise routed stays. n=22: a 1-2 task gap is noise.

Result (pair3, 24 tasks, 2026-12-07): routed 14, single-sonnet 17 at 10% less cost and 27% less build time. Bar met: single Sonnet is the default build; routed stays as `routed=True`. Details: `docs/results.md`.

## Run fresh50 + combined run (pre-registered 2026-12-07, before any result)
Few full runs: the 50-task run is the bottleneck, so changes are measured offline where they can be and together where they cannot.
- Baseline `fresh50`: 50 never-run tasks, single Sonnet build at b7528dd (original-tests note on), standard ticket-only answers.
- Offline, no build: Gate B shadow over every kept graded diff (188 before fresh50, 2026-12-07): would-auto-ship share of resolved vs not-resolved diffs.
- One combined run `fresh50c` on the same 50 tasks, every change on at once: Gate B shadow; plan-time questions (≤3, one batch, only while under 2 batches); rename-without-alias hard check; reviewer must quote the ticket for a broken original test. Answers stay ticket-only, so the score is comparable.
- Then a small oracle re-run only on the tasks that asked (`AIE_ORACLE=1`: the mock reporter knows the gold fix) to measure what answers would buy.
Bars:
- Keep the build changes if `fresh50c` resolves at least `fresh50` − 1 (n=50: ±2 is noise) and every reject caused by the hard check or the quote rule is read and is right (no correct fix lost).
- Plan questions stay on only if at most 20% of tickets get any (and ≤3 each), and the oracle re-run resolves at least 1/3 more of the asked tickets than `fresh50c` did. Otherwise off by default.
- Gate B shadow is a log, no bar; it moves toward acting only after real tickets.

Result (2026-12-07): fresh50 26/50, fresh50c 24/50. Build bar (≥25) missed: the rename hard reject and the quote rule are off (`Ctx.old_test_rules`); openlibrary 8a5a63a likely lost a correct fix to them, and how often the hard reject fired is not recorded. Plan questions asked on 4 tickets (8%, ≤2 each); the oracle re-run resolved 1 of 4, the same as fresh50c, so plan questions are off (`Ctx.plan_questions`). Three fixes from the miss trace (534d8c5, 33b01bb, 7ad3f6e) are in, not yet measured. Details: `docs/results.md`.

## Run fresh50f (pre-registered 2026-12-07, before any result)
Same 50 tasks as fresh50, single Sonnet build at today's defaults (plan questions off, `old_test_rules` off), plus the three fixes from the fresh50 miss trace: `git rm -f` (534d8c5), a reviewed build may correct a wrong repro check that still fails on the unfixed code (33b01bb), and the reviewer is strict on behaviour, not polish (7ad3f6e). Rejected builds are now graded (`rejected_grade`).
- `git rm -f` is a plain bug fix: kept whatever the score.
- The repro correction and the review rule stay if `fresh50f` resolves at least `fresh50` − 1 = 25. n=50: ±2 is noise.
- Read, not a bar: how many rejects would have resolved (`rejected_grade`), and whether built-not-resolved grows (the looser review letting wrong changes through).

Result (2026-12-07): fresh50f 30/50 (fresh50 26), cost $36 vs $38, 316 vs 410 min. Bar met: the repro correction and the review rule stay. Rejects 10 -> 3 (2 right, 1 wrong: ansible d6d2251); built-not-resolved 11 -> 15. One task lost to a review-call timeout that crashed the worker. Details: `docs/results.md`.


## Run held50 (pre-registered 2026-12-08, before any result)
50 SWE-bench Pro Python tasks never run before (79 were left; `held50-skip.json` = every id in any earlier run). New tasks, but the three repos (ansible, openlibrary, qutebrowser) were tuned on, so this is not the held-out set (`heldout.json`, other languages, untouched). Two arms, paired on the same tasks (`AIE_ARMS=single-sonnet,single-trace`), 3 workers × 17/17/16, from a detached worktree at the commit that adds this section. If fewer than 50 pass the gold/empty check, every passing one runs and n is reported.
- `single-sonnet` = today's default. Its resolve count is the number to quote for the default on new tasks.
- `single-trace` = the same plus `Ctx.trace_rules` (from the fresh50f miss trace: keep a moved public name importable, do every requirement, observed-output ticket lines and the reviewer's own minor findings are not FAILs on their own).
- Bar: `trace_rules` goes on by default only if `single-trace` resolves at least as many as `single-sonnet`. Otherwise it stays off. n=50: ±2 is noise; expected gain is small (about 3 of 15 traced misses were addressable).
- Read, not a bar: rejects per arm and how many would have resolved (`rejected_grade`); first-review verdicts (`reviews` in the row).

Result (2026-12-08): single-sonnet 34/50, single-trace 36/50 at the same cost ($33) and less time. Bar met: `trace_rules` is on by default. 6 up, 4 down: noise-sized. Both of the trace arm's wrong rejects came from the "existing tests the agent ran now fail" check, not the reviewer. Details: `docs/results.md`.
