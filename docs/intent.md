# Intent: Autonomous Agentic SDLC Pipeline

**Author:** [Originator Name / Role]  
**Date:** 2026-12-03  
**Status:** ready-for-design  

## Problem

While AI coding agents have made writing code fast, the surrounding software development lifecycle still runs at human speed. Engineering and product teams receive ill-defined Jira tickets (bugs, features, and system epics) that lack repository context, error traces, or clear acceptance criteria. Engineers spend significant time chasing clarifications, manually reviewing routine diffs, and managing handoffs between planning, testing, deployment, and production incident response.

## Proposed outcome

Build an end-to-end, closed-loop Agentic SDLC pipeline that ingests Jira tickets, enriches them automatically with codebase and observability context, resolves ambiguity asynchronously via Slack, Jira, or GitHub ("Ask a Human"), and autonomously executes planning, parallel implementation, testing, PR review, canary/ring deployment, and workload-aware production monitoring—gating human sign-off strictly on unresolved intent or high blast-radius changes.

## Affected users and systems

- **Users:** Product managers / ticket reporters, software engineers, tech leads / architects, platform engineers, and release managers.
- **Systems:** Jira (canonical system of record), Slack and GitHub (async clarification and PR/CI workflows), observability and pipeline tools (logs, queues, data DAGs, crash/smoke telemetry), and Claude Code / Spec Kit execution environments.

## Constraints & Finalized Decisions

- **Jira-first source of truth:** Jira holds the canonical record for status, approvals, and audit trails; Git markdown artifacts (`intent.md`, `spec.md`, `plan.md`) act as working copies synced via MCP with bidirectional commit SHA and ticket ID linkage.
- **No silent guessing on ambiguous work:** Agents must not implement application code on an ill-defined bug without first writing a failing reproduction test, nor on an unclear feature without resolving open questions via the async "Ask a Human" loop.
- **Async clarification SLAs:** Standard tickets receive one reminder at **24 hours** and transition to `Needs Clarification` at **48 hours** (exiting `waiting_for_human` with zero idle compute). P1/urgent bugs nudge at **1–2 hours** and escalate to the on-call channel.
- **Gate B in-repo blast-radius rules:** Initial blast-radius scoring uses **in-repo scout signals only**. Auto-ship is allowed when `<= 10` files are modified, zero protected/Tier-1 paths (`auth/`, `billing/`, `migrations/`, infra/Terraform) or breaking API/schema contracts are touched, and all tests and agentic reviews pass.
- **Workload-agnostic Stage 6 control bands:** Post-release monitoring and automated remediation adapt by workload type—Web/API (5xx, p95 latency, healthchecks → canary revert), Workers/Queues (DLQ spike, consumer lag, OOM → pause/revert), Data Pipelines (schema drift, SLA miss, row-count anomaly → halt DAG/quarantine), and SDKs/CLIs/Packaged Apps (downstream CI or smoke-test failures, crash telemetry → yank/halt rollout ring)—each opening a new `intent.md` with diagnostics on breach.
- **Deterministic safety gates:** Protected paths, credential checks, and Gate B approvals must be enforced by deterministic hooks and CI rules, not LLM prompt instructions alone.

## Open questions

- None remaining for initial design; exact protected-path globs per repository will be configured in each repo's `CLAUDE.md` and Gate B hook rules.
