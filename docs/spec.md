# Technical & Design Specification: Autonomous Agentic SDLC Pipeline

**Derived From:** `intent.md` (2026-12-03)  
**System of Record:** Jira (with bidirectional Git commit SHA linkage)  
**Status:** approved-for-plan  

---

## 1. System Architecture

The pipeline is divided into two layers: a **Platform Orchestration Layer** (deterministic webhooks, state store, timers, and Gate A/B policy enforcement) and an **Agent Execution Layer** (Claude Code, optional GitHub Spec Kit templates, `CLAUDE.md`, `SKILL.md` policies, and MCP connectors).

### Core Components
1. **Ingress & Webhook Router:** Listens to Jira (`issue_created`, `issue_updated`, `comment_created`, label `ai-ready`), Slack (`app_mention` / thread replies), GitHub (`pull_request`, `issue_comment`, `check_suite`), and observability alerts.
2. **State & Timer Store:** Persists workflow state per Jira ticket (`ticket_id`, `correlation_id`, `state`, `artifact_commit_sha`, `channel_thread_ts`, `sla_deadline`). Terminates all agent compute whenever a ticket enters `WAITING_FOR_HUMAN`.
3. **MCP Context Hydrator:** Read-only service connecting Jira, GitHub, and observability tools (logs, traces, metrics, queue/DAG monitors) to assemble context before an agent runs.
4. **Agent Runner (Sandboxed):** Executes Claude Code in isolated containers or `git worktree` checkouts with scoped permissions, `CLAUDE.md`, org `SKILL.md` files, and deterministic hooks.
5. **Gate B In-Repo Scout:** Deterministic CI/hook evaluator that inspects the Git diff, test results, and agentic review output to route between Auto-Ship and Human Approval.
6. **Stage 6 Workload Monitor:** Watches post-release telemetry by workload type and triggers automated remediation + new `intent.md` creation on control-band breaches.

---

## 2. Ticket State Machine

| State | Entry Trigger | Exit Condition / Next State |
| --- | --- | --- |
| `INGESTED` | Jira ticket created or labeled `ai-ready` | Enters `HYDRATING` |
| `HYDRATING` | Orchestrator starts MCP context pull | Draft `intent.md` created → `GATE_A_EVAL` |
| `GATE_A_EVAL` | `intent.md` ready; agent runs scale check | Clear/Repro'd → `READY_FOR_PLAN`; Ambiguous → `WAITING_FOR_HUMAN` |
| `WAITING_FOR_HUMAN` | Agent posts 3–5 Qs to Slack/Jira/GitHub | Reply webhook → `HYDRATING`; 48h TTL expired → `NEEDS_CLARIFICATION` |
| `READY_FOR_PLAN` | Gate A passed; `spec.md` synced to Jira | Plan Mode generates `plan.md` → `BUILDING` |
| `BUILDING` | `plan.md` accepted (auto for bugs/low-risk; lead-approved for systems) | PR opened + local checks green → `GATE_B_EVAL` (Jira edit cancels & re-hydrates) |
| `GATE_B_EVAL` | PR opened; CI + agentic review + in-repo scout run | Passes auto-ship rules → `AUTO_SHIPPING`; Fails → `HUMAN_APPROVAL` |
| `HUMAN_APPROVAL` | Gate B flags protected path, `> 10` files, new top-level dir, or schema/API break | Owner approves PR → `AUTO_SHIPPING`; Rejected → `BUILDING` |
| `AUTO_SHIPPING` | Gate B or human approval granted | Release/deploy completes, Jira synced → `MONITORING` |
| `MONITORING` | Release live; Stage 6 watches control bands | Window healthy → `COMPLETED`; Breach → `REMEDIATING` |
| `REMEDIATING` | Control band breached | Auto-revert/pause/yank + new `intent.md` opened (max 2x/24h before on-call escalation) → `INGESTED` |

---

## 3. Artifact & Jira Sync Contract

Jira is the canonical system of record. Git artifacts (`intent.md`, `spec.md`, `plan.md`) act as versioned working copies stored under `.sdlc/<JIRA_KEY>/` (or a central intent directory) and carry structured metadata linking back to Jira:

```yaml
jira_key: ENG-1234
workload_type: api | worker | pipeline | package
scale: bug | feature | system
status: waiting_for_human | ready_for_plan | building | shipped
correlation_id: uuid-v4
clarification_channel: slack | jira | github
clarification_thread_id: "..."
```

Whenever an artifact is committed or a PR merges, the orchestrator posts the Git commit SHA, PR URL, and a concise summary back to the Jira ticket via MCP.

---

## 4. Gate A: Scale-Aware Enrichment & Async "Ask a Human"

### Scale-Specific Enrichment Rules
- **Bug Fixes:** The agent must first write a **failing regression test** in a sandboxed checkout using hydrated logs/traces. Application code edits are blocked by a pre-edit hook until a failing test exists. If logs are insufficient to reproduce, Gate A routes to `WAITING_FOR_HUMAN`.
- **Features:** The agent generates `spec.md` using org `SKILL.md` constraints (security, compliance, UX) and runs a structured ambiguity scan (e.g., `/speckit.clarify` style) to surface missing acceptance criteria or policy conflicts.
- **Entire Systems:** The agent produces an architecture spec covering service boundaries and data contracts, then splits delivery into **risk-ordered vertical slices** (testing the riskiest assumption first). System epics always require Tech Lead sign-off on `spec.md` and slice order before entering `BUILDING`.

### Async "Ask a Human" Protocol
- **Batching:** Maximum **3–5 questions** per message, formatted as multiple-choice or yes/no with a recommended default.
- **Channel Routing:**
  - **Slack DM / Thread:** Product or intent ambiguity (`@mention` Jira reporter/PM). Final resolved answers are mirrored to a Jira comment.
  - **Jira Comment:** Missing reproduction steps, environment details, or scope boundaries.
  - **GitHub Comment:** Technical or architectural trade-offs discovered during `plan.md` or PR review.
- **SLAs & Timers:**
  - **Standard priority:** Single reminder at **24 hours**; transition Jira to `Needs Clarification` and remove `ai-ready` at **48 hours**.
  - **P1 / Urgent bugs:** Single reminder at **1–2 hours** and escalate to the service's on-call Slack channel.

---

## 5. Build Harness & Gate B In-Repo Scout

### Build-Time Controls
- **`CLAUDE.md` (<1 page):** Repo build/test/lint commands, core architecture boundaries, and known agent pitfalls.
- **`.claude/skills/<name>/SKILL.md`:** Advisory institutional policies (API security, data classification, UX standards).
- **`.claude/agents/`:** Scoped subagents for codebase research, code simplification, and end-to-end verification, running inside isolated `git worktree` sessions.
- **Build Hooks:** Fast deterministic hooks that block edits to frozen paths, scrub credentials, and run formatters/linters on modified files.

### Gate B Deterministic Auto-Ship Rules (In-Repo Scout)
A PR is eligible for `AUTO_SHIPPING` **only if all conditions evaluate true**:
1. **File count:** `modified_files <= 10`.
2. **Protected paths:** Zero files match protected/Tier-1 globs (e.g., `**/auth/**`, `**/billing/**`, `**/migrations/**`, `infra/**`, `terraform/**`, `.github/workflows/**`, `.claude/hooks/**`).
3. **New top-level directories:** Zero new top-level modules or directories added (any new top-level directory requires `CODEOWNERS` review).
4. **Contract safety:** Zero breaking public API or database schema changes detected by static diff checks.
5. **Verification:** 100% pass on unit/integration tests (including a newly added failing-then-passing repro test for bugs), continuous CI evals, and layered agentic PR review (spec compliance + security).
6. **Incident freeze:** Zero active P1 incidents on the target repository.

If any condition fails, a Gate B hook blocks auto-merge, labels the PR `needs-human-approval`, and pings the `CODEOWNERS` / release manager with the diff summary and flagged rule.

---

## 6. Stage 6: Workload-Agnostic Monitoring & Remediation

| Workload Type | Telemetry / Signal Source | Control Band Breach Condition | Automated Remediation Action |
| --- | --- | --- | --- |
| **Web / API services** | APM, load balancer, synthetic probes | 5xx rate `> 2x` baseline (or `> 1%`), p95 latency `> +25%`, or 2 consecutive healthcheck fails | Revert canary deployment + open `intent.md` |
| **Workers / queues / streams** | Queue metrics, container runtime | DLQ depth spike, sustained consumer lag growth, or crash-loop / OOM spike | Pause consumer / revert worker + open `intent.md` |
| **Data pipelines / batch jobs** | Orchestrator (Airflow/Dagster), data quality checks | Schema drift, freshness SLA miss, or row-count anomaly outside band | Halt downstream DAG + quarantine batch + open `intent.md` |
| **SDKs / CLIs / packaged apps** | Downstream consumer CI, crash reporting, install smoke tests | Smoke-test failure, crash-rate spike, or downstream CI breakage | Yank/unpublish release (or halt rollout ring) + open hotfix `intent.md` |

All Stage 6 breaches automatically create a new Jira ticket + `intent.md` pre-hydrated with the failing release SHA and diagnostic traces, capped at **2 automated remediation attempts per root-cause fingerprint within 24 hours** before escalating to on-call.

---

## 7. Continuous Evals & Security

- **Continuous Harness Evals:** CI runs a curated suite of 20–50 historical tickets/scenarios against changes to `CLAUDE.md`, `SKILL.md`, and hooks to prevent silent regressions in agent behavior.
- **Least-Privilege Sandboxing:** Enrichment agents have read-only MCP scopes; build agents have write access strictly within their assigned `git worktree` and cannot approve or merge their own PRs.

---

## 8. Resolved Tech Lead Decisions

1. **Mid-Build Jira Edits:** An `issue_updated` webhook received while a ticket is in `BUILDING` immediately cancels the active build runner, re-runs `HYDRATING`, and notifies the engineer.
2. **Stage 6 Remediation Circuit Breaker:** Allow up to **2 automated remediation attempts** per root-cause fingerprint within 24 hours before halting auto-remediation and escalating to on-call.
3. **Protected-Path Drift:** Gate B requires `CODEOWNERS` review whenever any new top-level module or directory is added, preventing newly created sensitive folders from auto-shipping.
