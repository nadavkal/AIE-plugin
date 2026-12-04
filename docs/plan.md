# Plan: Autonomous Agentic SDLC Pipeline

**Derived From:** `intent.md` & `spec.md` (2026-12-03)  
**Status:** ready-for-build  

---

## 1. Files & Modules That Change

### Platform Orchestration Service (`orchestrator/`)
- `orchestrator/ingress/webhooks.py` — HTTP handlers verifying signatures for Jira (`issue_created`, `issue_updated`, `comment_created`), Slack (thread replies), GitHub (`pull_request`, `issue_comment`, `check_suite`), and observability alerts.
- `orchestrator/state/machine.py` — 11-state ticket machine (`INGESTED` through `REMEDIATING`), transition guards, mid-build cancellation on `issue_updated`, and 24h/48h (1–2h P1) SLA timers.
- `orchestrator/state/store.py` — Persistent store for `jira_key`, `correlation_id`, `state`, `artifact_commit_sha`, `clarification_thread_id`, and Stage 6 root-cause attempt counters.
- `orchestrator/hydrator/hydrate.py` (was `mcp_client.py`; sources come through adapters, mock today, MCP-backed later) — Read-only aggregator pulling repo metadata, `CODEOWNERS`, error traces, recent deploys, `CLAUDE.md`, and `SKILL.md` into `.sdlc/<JIRA_KEY>/intent.md`.
- `orchestrator/pipeline.py` — Event driver (`ticket_ready`, `reply`, `tick`): load from the store, act, save, return. Webhook handlers call it. Caps clarification at **2 question rounds**, then `NEEDS_CLARIFICATION` (not in spec; added to bound paid judge calls). A batch split across channels resumes only when every thread has an answer; replies to earlier rounds are recorded, not acted on. Re-adding `ai-ready` reopens a `NEEDS_CLARIFICATION` ticket. Priority (P1 SLA) comes from the Jira issue.
- `orchestrator/adapters/connectors.py` — Jira and Slack through Claude Code's claude.ai connectors (one Haiku call per operation, one tool per call via `hooks/connector_guard.py`); GitHub through `gh`. Replaces direct API clients. `pipeline.poll` replaces inbound webhooks: one fetch per channel per tick; the pipeline's own posts are tracked so they are never read as answers.
- `orchestrator/cli.py` — Real runs from `.sdlc/config.json` (`ready`, `poll`, `accept`, `edited`).
- `orchestrator/clarify/router.py` — Batched "Ask a Human" dispatcher (max 3–5 questions) for Slack, Jira comments, and GitHub comments, plus Jira mirror sync.
- `orchestrator/policy.py` — Protected globs and the 10-file cap, shared by the edit hook and Gate B; per-repo override in `.sdlc/config.json`.
- `orchestrator/gates/gate_a.py` + `gates/judge.py` — Gate A rules over a scale-aware LLM ambiguity scan (`orchestrator/llm.py`, headless Claude Sonnet).
- `orchestrator/gates/gate_b.py` — Gate B scout as a function; `gate-b-scout.yml` wraps it.
- `orchestrator/repro.py` — Records a failing regression-test run to `.sdlc/<KEY>/repro.json`; the only proof the edit hook accepts.
- `orchestrator/adapters/mock.py` — Offline Jira/Slack/GitHub adapters for benchmark and tests.
- `bench/ambig_swe.py` — Paired Gate A run on Ambig-SWE (underspecified vs SWE-bench Verified full text).
- `orchestrator/monitor/control_bands.py` — Stage 6 workload-agnostic evaluator (Web/API, Workers/Queues, Data Pipelines, SDKs/CLIs) with 2x/24h remediation circuit breaker.

### Agent Harness & Repo Configuration (`.claude/` & Root)
- `CLAUDE.md` — Concise (<1 page) repo commands (`build`, `test`, `lint`), architecture map, and known pitfalls.
- `.claude/skills/api-security/SKILL.md` — Institutional security and data-classification rules loaded during Design and Build.
- `skills/sdlc-enrichment/SKILL.md` (plugin layout; was `.claude/skills/sdlc-enrichment/SKILL.md`) — Scale-aware rules for Bug repro-first, Feature `spec.md` + `/speckit.clarify`, and System vertical slicing.
- `agents/verifier.md` (plugin layout; was `.claude/agents/verifier.md`) — Scoped read/run subagent verifying behavior against `plan.md` without editing code. The build phase calls it.
- `.claude/agents/code-simplifier.md` — Post-build subagent stripping unnecessary complexity before PR creation. (Deferred.)
- `orchestrator/runner.py` — Per-ticket `git worktree` on `aie/<KEY>`, `.sdlc/` git-excluded, headless Claude run with a budget cap and timeout. The agent's only shell command is `./.sdlc/run-tests` (host pytest for our repos, a network-off Docker container for third-party repos).
- `orchestrator/build.py` — Repro → plan → build phases. The runner, not the agent, records the repro, commits it, checks each phase's diff (repro: tests only; build: no protected paths, repro test untouched), re-runs the repro (must pass, saved as `verify.json`), commits the fix and fires `pr_opened`. A repro test that passes or errors at base gets one agent retry with the reason; only `cannot_reproduce` (or a second miss) asks the reporter. A bug fix must change at least one non-test file. Bugs auto-accept the plan; features and systems wait for `plan_accepted`. `issue_updated` kills the run and drops the worktree and branch.
- `hooks/sandbox_guard.py` — PreToolUse sandbox for runner sessions only (`AIE_SANDBOX=1`): Bash limited to `./.sdlc/run-tests <args>` with no shell operators; file tools limited to the worktree. Added because `--allowedTools` limits did not hold in headless runs (live check: `bench/sandbox_smoke.py`). The edit guard also locks all of `.sdlc/` except `spec.md`, and the runner rewrites the test wrapper before its own test runs.
- `orchestrator/models.py`, `routing.json`, `orchestrator/routed.py` — Implementation is subagent-driven and routed: the plan is split into ≤6 atomic tasks (goal, files, test check); each task runs in a fresh agent on the cheapest ladder rung (9Router gateway models, then Haiku, Sonnet, Opus) and is accepted only if its diff stays in its files, its check fails before and passes after, and an Opus review passes. One retry per rung, then escalate; gateway errors skip the rung. A check that already passes, or a task a strong model (Sonnet/Opus) reports blocked twice, forces one re-split; a check on a test file the task creates counts as failing first, and add-test tasks are exempt (runners like sympy's exit 0 on no tests). Sensitive tags never leave Claude.
- `bench/synthetic.py`, `bench/swe_one.py` — Live runs: a generated bug repo, and one SWE-bench Verified instance graded with its hidden tests.
- `hooks/pre_edit_guard.py` (plugin layout, wired in `hooks/hooks.json`; was `.claude/hooks/`) — Deterministic hook blocking edits to protected paths (`auth/`, `billing/`, `migrations/`, `infra/`, `terraform/`, `.github/workflows/`, `.claude/hooks/`) and requiring a failing test before bug-fix edits.

### CI/CD, Gate B Scout & Evals (`.github/` & `evals/`)
- `.github/workflows/gate-b-scout.yml` — Deterministic Gate B evaluator checking `modified_files <= 10`, protected-path globs, new top-level directories (`CODEOWNERS` check), breaking schema/API diffs, incident freeze, and CI status.
- `.github/workflows/agentic-pr-review.yml` — Layered AI PR review validating diffs against `.sdlc/<JIRA_KEY>/plan.md` and `SKILL.md` policies.
- `.github/workflows/continuous-evals.yml` — Runs `evals/harness_eval.py` whenever `CLAUDE.md`, `.claude/skills/`, or `.claude/hooks/` change.
- `evals/scenarios/` — 20–50 historical ticket fixtures (bugs, features, systems) verifying gate routing and skill compliance.

### Tests (`tests/`)
- `tests/test_state_machine.py` — State transitions, mid-build `issue_updated` cancellation, and SLA timeout transitions.
- `tests/test_gate_b_scout.py` — Unit tests for `<= 10` file cap, protected globs, and new top-level directory detection.
- `tests/test_clarify_router.py` — Question cap enforcement (`<= 5`), channel routing, and Slack-to-Jira answer mirroring.
- `tests/test_stage6_circuit_breaker.py` — Workload breach detection and 2-attempt/24h cap before on-call escalation.

---

## 2. Order of Work (Risk-Ordered Vertical Slices)

1. **Slice 1 — State Machine, Webhook Ingress & Jira Sync:**
   Implement `store.py`, `machine.py`, and `webhooks.py` with signature verification, idempotent event handling, and bidirectional Jira MCP sync. Validate mid-build cancellation when `issue_updated` fires during `BUILDING`.
2. **Slice 2 — MCP Context Hydrator & Gate A / Async "Ask a Human":**
   Implement `mcp_client.py`, `sdlc-enrichment/SKILL.md`, and `clarify/router.py` with 24h/48h (and 1–2h P1) SLA timers. Verify zero idle compute when transitioning to `WAITING_FOR_HUMAN` and clean resume on reply webhooks. A clear bug with no recorded failing test waits in `GATE_A_EVAL` for the agent's repro (Slice 3); the reporter is only asked when the intent itself is unclear.
3. **Slice 3 — Sandboxed Build Harness & Deterministic Hooks:**
   Add `CLAUDE.md`, `.claude/agents/`, `pre_edit_guard.py`, and `git worktree` runner isolation. Enforce the repro-first rule (bugs cannot edit app code until a failing test exists). Because the agent needs a shell to run tests, it gets exactly one command (`./.sdlc/run-tests`) and the runner checks every phase's diff itself.
4. **Slice 4 — Gate B In-Repo Scout, Agentic PR Review & Continuous Evals:**
   Wire `gate-b-scout.yml`, `agentic-pr-review.yml`, and `continuous-evals.yml`. Run in **shadow mode** first (logging Auto-Ship vs. Human-Gate decisions without auto-merging) to calibrate false positives.
5. **Slice 5 — Stage 6 Workload Monitor & Remediation Loop:**
   Implement `control_bands.py` across Web/API, Workers, Data Pipelines, and SDKs/CLIs with automated rollback/pause/yank actions and the 2x/24h circuit breaker.

---

## 3. Risks & Mitigations

| Risk | Mitigation |
| --- | --- |
| **Mid-build Jira edit race condition** | `webhooks.py` checks `state == BUILDING` on `issue_updated`, sends a cancel signal to the active `git worktree` runner, deletes the stale branch, and re-enters `HYDRATING`. |
| **Stage 6 auto-fix storm on external outage** | `control_bands.py` hashes the error fingerprint and enforces a hard cap of 2 automated remediation runs per 24h before paging on-call. |
| **New sensitive directory bypassing Gate B** | `gate-b-scout.yml` diffs top-level directory additions; any new top-level module/folder automatically fails Auto-Ship and requires `CODEOWNERS` approval. |
| **Noisy or slow build hooks** | `pre_edit_guard.py` runs only fast path/regex checks on edit; full test suites and evals run in CI / pre-PR verification. |

---

## 4. Proof & Verification

- **Unit & State Tests:** `pytest tests/` passes 100%, covering all 11 state transitions, mid-build cancellation, Gate B 10-file/protected-path/new-dir rules, and the 2x/24h Stage 6 circuit breaker.
- **Shadow-Mode Dry Run:** Replay 20 historical Jira tickets (10 bugs, 7 features, 3 system epics) through Slices 1–4 in shadow mode; verify Gate A accurately catches ambiguous tickets and Gate B blocks any PR touching protected paths or `> 10` files.
- **Continuous Evals:** `evals/harness_eval.py` passes against `CLAUDE.md` and `.claude/skills/` with zero policy regressions.
- **End-to-End Canary Test:** Trigger a synthetic low-risk bug ticket in staging Jira, confirm `intent.md` → failing repro test → fix → Gate B pass → canary deploy → Jira SHA sync, then inject a synthetic breach to verify Stage 6 rollback and circuit breaker.
