# Product Requirements Document: Autonomous Agentic SDLC Pipeline

**Status:** Ready for Design  
**Last Updated:** 2026-12-03  
**Owner:** [Platform / Engineering Lead]

---

## 1. Executive Summary

AI coding agents have eliminated code writing as the primary software delivery bottleneck, shifting friction to the human-speed steps around it: vague Jira intake, manual context gathering, spec clarification, code review, and release governance.

This PRD defines an **end-to-end, closed-loop Agentic SDLC pipeline** built on Anthropic's AI-native SDLC principles (version-controlled artifacts, advisory `CLAUDE.md`/`SKILL.md` knowledge, deterministic hooks, and continuous evals), optionally paired with GitHub Spec Kit (`spec.md`, `plan.md`, `tasks.md`) for structured specification and task decomposition. The system treats **Jira as the canonical system of record**, ingests raw Jira tickets (bugs, features, and system epics), enriches them with live telemetry and codebase context, resolves ambiguity asynchronously via Slack/Jira/GitHub, and autonomously drives low-risk work from ticket to deployment and workload-aware production monitoring.

---

## 2. Goals & Non-Goals

### Goals
- **Automate ticket enrichment:** Hydrate raw Jira tickets with repository context, error logs, and company policies before any engineering time is spent.
- **Eliminate guesswork before coding:** Enforce a deterministic **Readiness Gate (Gate A)** and an async **"Ask a Human"** loop so agents never implement ambiguous requirements.
- **Autonomously resolve routine work:** Drive reproducible bugs and well-scoped, low-blast-radius features from Jira to canary/ring deployment with zero manual coding.
- **Enforce governance in code:** Replace ad-hoc manual review bottlenecks with layered agentic PR reviews, deterministic hooks, and in-repo blast-radius-gated approvals (**Gate B**).
- **Close the production loop across all workloads:** Monitor live web services, workers, data pipelines, and packaged SDKs/CLIs, automatically triggering remediation and opening new `intent.md` tickets when control bands breach.

### Non-Goals
- **Zero-human-in-the-loop for high-risk or ambiguous product decisions:** The system will not guess unstated business intent or auto-deploy changes to protected/Tier-1 paths (`auth/`, `billing/`, `migrations/`, infra/Terraform) without human sign-off.
- **Replacing Jira as the system of record:** Jira remains canonical for ticket status, approvals, and audit trails; Git markdown artifacts (`intent.md`, `spec.md`, `plan.md`) act as working copies linked bidirectionally via commit SHAs and Jira IDs.

---

## 3. Personas & Responsibilities

| Role | Primary Responsibilities in the Agentic SDLC |
| --- | --- |
| **Product Manager / Reporter** | Submits raw Jira tickets; answers 3–5 targeted clarification questions in Slack/Jira; signs off on `spec.md` for new features. |
| **Software Engineer** | Reviews `plan.md` for complex work; approves high-risk PRs at Gate B; encodes recurring lessons into `CLAUDE.md`, `SKILL.md`, and tests. |
| **Tech Lead / Architect** | Approves system-level architecture specs, data contracts, and risk-ordered vertical slices for multi-service epics. |
| **Platform Engineering** | Owns the orchestration layer, MCP connectors, Gate B in-repo scout rules, CI evals, and deployment/monitoring hooks. |
| **Autonomous Agents** | Enrich tickets, write failing repro tests, draft specs/plans, execute parallel builds in `git worktree` sandboxes, review PRs, and monitor post-release signals. |

---

## 4. End-to-End System Workflow

The pipeline operates as a 6-stage closed loop with two explicit classification gates:

1. **Trigger & Context Hydration:** A Jira webhook (ticket created or labeled `ai-ready`) triggers an enrichment agent via MCP connectors to pull the target repository, `CODEOWNERS`, error logs/traces, recent deploys, `CLAUDE.md`, and org `SKILL.md` files, drafting `intent.md`.
2. **Gate A — Triage, Ambiguity Check & Async "Ask a Human":**
   - **Bugs:** The agent spins up a read-only/sandbox environment and attempts to write a **failing regression test** reproducing the reported symptom.
   - **Features & Systems:** The agent drafts `spec.md` (using `/speckit.specify` and `/speckit.clarify` patterns) and flags missing acceptance criteria or policy conflicts.
   - **Routing:** If the ticket passes the Readiness Gate, `intent.md` and `spec.md` are synced to Jira and committed to Git. If ambiguous, the agent posts 3–5 bounded questions to the named owner (Slack/Jira/GitHub), saves state as `waiting_for_human`, and exits until a reply webhook resumes the loop.
3. **Plan & Vertical Slicing:** Claude Code runs in read-only Plan Mode to produce `plan.md` (files touched, execution order, risks, verification proof). Multi-service system epics are decomposed into risk-ordered vertical slices and `tasks.md` items.
4. **Autonomous Parallel Build & Self-Verification:** Independent tasks execute in isolated `git worktree` sessions using auto mode and scoped subagents (`.claude/agents/`). Fast build-time hooks enforce formatting, linting, and protected-path rules. Agents iterate against tests until all checks pass.
5. **Gate B — Layered Agentic Review & In-Repo Blast-Radius Gating:** Multi-layer agentic PR review audits the diff against `plan.md` and security/compliance skills. Deterministic **in-repo scout rules** score diff risk and blast radius:
   - **Auto-Ship path:** `<= 10` files modified, zero protected/Tier-1 paths (`auth/`, `billing/`, `migrations/`, infra/Terraform), zero breaking API/schema changes, and 100% passing tests + agentic reviews.
   - **Human Gate path:** Any violation of the above causes a hook to block merge and ping the named owner or release manager for approval.
6. **Deliver, Monitor & Close the Loop:** MCP updates the Jira ticket with the PR link, commit SHA, and test proof. Post-release monitoring agents watch workload-specific control bands; on breach, they execute automated remediation and commit a new `intent.md` back into Stage 1.

---

## 5. Functional Requirements

### FR-1: Jira Intake, Sync & MCP Context Hydration
- **FR-1.1:** Support webhook triggers on Jira issue creation, status transitions, or specific labels (e.g., `ai-ready`).
- **FR-1.2:** Treat **Jira as the canonical source of truth**; every Git artifact (`intent.md`, `spec.md`, `plan.md`) must include the Jira ticket ID, and MCP must write commit SHAs, PR URLs, and spec summaries back to Jira.
- **FR-1.3:** Automatically attach recent deployments, matching error stack traces, and `CLAUDE.md` / `SKILL.md` context into a draft `intent.md`.

### FR-2: Scale-Aware Enrichment
- **FR-2.1 (Bug Fixes):** Prohibit application code edits until a failing regression test reproduces the bug. If logs are insufficient to reproduce, route to the "Ask a Human" flow.
- **FR-2.2 (Features):** Generate `spec.md` constrained by org `SKILL.md` policies (security, UX, compliance) and explicitly list `Open questions` and policy conflicts.
- **FR-2.3 (Entire Systems):** Produce a system architecture spec, identify cross-service data contracts, and decompose delivery into risk-ordered vertical slices (validating the highest-risk assumption first) requiring Tech Lead sign-off before build.

### FR-3: Gate A Readiness & Async "Ask a Human" Loop
- **FR-3.1:** Enforce a deterministic Readiness Gate checklist per work type (failing repro for bugs; resolved acceptance criteria and policy conflicts for features; approved architecture and slice order for systems).
- **FR-3.2:** When ambiguous, send a single batched message containing **at most 3–5 specific questions** (preferring multiple-choice or yes/no with a recommended default) to the appropriate channel:
  - **Slack:** Fast product/intent questions (`@mention` reporter/PM), mirroring final answers to Jira.
  - **Jira Comment:** Missing repro steps, scope, or acceptance criteria.
  - **GitHub Comment:** Technical or architectural choices during `plan.md` or PR review.
- **FR-3.3:** Persist partial `intent.md`/`spec.md` with `status: waiting_for_human` and terminate compute until a reply webhook resumes the session.
- **FR-3.4:** Enforce SLA timeouts:
  - **Standard tickets:** Send one automated reminder at **24 hours**; at **48 hours**, transition Jira status to `Needs Clarification` and close `waiting_for_human`.
  - **Urgent / P1 bugs:** Send reminder at **1–2 hours** and escalate directly to the service on-call channel.

### FR-4: Plan Mode, Harness Controls & Parallel Build
- **FR-4.1:** Require an accepted `plan.md` (and `tasks.md` for multi-step work) before entering auto mode. Keep `plan.md` synchronized in the same commit if implementation diverges.
- **FR-4.2:** Maintain repository-level `CLAUDE.md` (<1 page) and versioned `.claude/skills/<name>/SKILL.md` files for institutional knowledge.
- **FR-4.3:** Isolate parallel agent streams in separate `git worktree` checkouts and delegate recurring subtasks (research, code simplification, verification) to scoped subagents in `.claude/agents/`.
- **FR-4.4:** Enforce deterministic build-time hooks to block edits to frozen/sensitive paths, prevent credential leaks, and run formatters/linters.

### FR-5: Gate B Review, CI Evals & In-Repo Blast-Radius Gating
- **FR-5.1:** Run continuous evals in CI to regression-test `CLAUDE.md`, skills, and hooks against known scenarios.
- **FR-5.2:** Run layered agentic PR reviews checking adherence to `plan.md` and security/compliance skills.
- **FR-5.3:** Evaluate Gate B deterministically using **in-repo scout signals** (auto-ship requires `<= 10` modified files, zero protected/Tier-1 paths such as `auth/`, `billing/`, `migrations/`, or infra/Terraform, zero breaking schema/API diffs, and 100% passing tests and reviews).

### FR-6: Delivery Sync & Workload-Agnostic Production Monitoring
- **FR-6.1:** Update the originating Jira ticket via MCP with the PR URL, commit SHA, deployment status, and verification summary.
- **FR-6.2:** Monitor post-release health using workload-specific control bands and automated remediation:

| Workload Type | Control Band Breach Signal | Automated Stage 6 Action |
| --- | --- | --- |
| **Web / API services** | 5xx spike, p95 latency regression, failed healthchecks | Auto-revert canary + open `intent.md` |
| **Workers / queues / streams** | Dead-letter queue (DLQ) spike, consumer lag growth, OOM/crash rate | Pause/revert worker + open `intent.md` |
| **Data pipelines / batch jobs** | Schema drift, freshness SLA miss, row-count anomaly | Halt downstream DAG + quarantine batch + open `intent.md` |
| **SDKs / CLIs / packaged apps** | Downstream consumer CI failures, crash telemetry, smoke-test failure | Yank/unpublish release (or halt rollout ring) + open hotfix `intent.md` |

---

## 6. Non-Functional Requirements

- **Security & Least Privilege:** Agents run in sandboxed containers with scoped MCP tokens; secrets and production credentials are never exposed in prompts or diffs.
- **Auditability:** Every stage commits a versioned artifact (`intent.md`, `spec.md`, `plan.md`, PR review, deployment approval) linked bidirectionally to the canonical Jira ticket ID.
- **Cost & Compute Efficiency:** Waiting states (`waiting_for_human`) must persist state and terminate active agent sessions with zero idle compute.
- **Deterministic Enforcement:** Hard safety rules (protected files, Gate B `<= 10`-file cap, release approvals) must be enforced by hooks and CI rules, never by LLM prompt instructions alone.

---

## 7. Success Metrics

| Metric | Target / Direction |
| --- | --- |
| **Autonomous Resolution Rate (Low-Risk Bugs)** | [Target % e.g., ≥ 70%] resolved from Jira to release with zero human code |
| **Ticket-to-Spec Cycle Time** | Reduced from days/weeks to hours (measured via Jira/Git timestamps) |
| **First-Pass Merge Rate** | Increase share of PRs merging without human rework cycles |
| **Escaped Defect / Rollback Rate** | Equal to or lower than human-authored baseline |
| **Human Clarification Turnaround** | Median time to resolve `waiting_for_human` questions within 24h/48h SLAs |

---

## 8. Phased Rollout Plan

1. **Phase 1 — Foundation & Shadow Mode:** Stand up `CLAUDE.md`, core `SKILL.md` policies, Jira-first MCP enrichment, and read-only Gate A/B in-repo scout scoring in shadow mode (humans still review and merge all PRs).
2. **Phase 2 — Autonomous Bug Loop:** Enable repro-first testing, async "Ask a Human" in Jira/Slack (24h/48h SLA), and auto-ship strictly for low-blast-radius, log-backed bugs (`<= 10` files, no protected paths).
3. **Phase 3 — Features, Systems & Continuous Evals:** Roll out `/speckit.clarify` + vertical slicing for features and system epics, continuous CI evals for skills/hooks, and workload-agnostic Stage 6 automated remediation-to-`intent.md` loops.
