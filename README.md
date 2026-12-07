# AIE plugin

An agentic software delivery pipeline, packaged as a Claude Code plugin. It takes a ticket, asks a human about what is unclear, reproduces the bug or plans the feature, and builds the change as small checked tasks, each on the cheapest model that can do it.

Status: research prototype. It runs end to end on benchmarks (SWE-bench Pro, Ambig-SWE) against mock Jira, Slack and GitHub. Live connector writes, real PRs and deployment are not built yet.

## How it works

<p align="center">
  <img src="docs/workflow.gif" width="840" alt="Animation that follows one Jira ticket through the pipeline: intake, Gate A with an ask-a-human loop, repro then plan, a routed build that climbs the model ladder after a failed review and a turn cap, and Gate B. It ends zoomed out on the whole pipeline.">
</p>

1. **Intake.** A ticket becomes `.sdlc/<KEY>/intent.md` (the hydrator).
2. **Gate A.** An LLM judge decides whether the ticket is clear enough to build. If not, the Ask-a-Human router sends at most 5 questions (Slack, mirrored to Jira), over at most 2 rounds.
3. **Repro, then plan.** Bugs get a failing test first (`orchestrator/repro.py`). Then a plan. Optionally (`plan_review`), the plan records the behaviour asked for, its assumptions with repo evidence, the existing behaviour to keep and the checks, and a fresh reviewer checks it before any code; one revision, then the build goes ahead.
4. **Build.** By default one Sonnet agent builds the whole plan; an Opus review checks the whole change, and a reject gets one repair that keeps the change. In a paired run on 24 tasks it resolved 17 vs the routed build's 14, for less cost and time.

   **Routed build** (`routed=True`, `orchestrator/routed.py`). The plan is split into at most 6 atomic tasks. Each task runs on the cheapest rung of the model ladder in `routing.json` and is kept only if:
   - its diff stays inside the files it named,
   - its check fails before and passes after,
   - an Opus review passes it (the reviewer also sees the ticket, the plan's keep list, and rejects tests that expect values the ticket contradicts).

   A failed task gets one retry, then moves up the ladder (haiku → sonnet → opus). A run that times out or hits the turn cap moves up straight away. A ticket gets at most 2 builds and $15 over its life.
5. **Gate B.** A scout decides whether the change can ship without a human (not wired yet).

## Safety

- `hooks/pre_edit_guard.py`: protected paths, a 10-file cap, and repro-first (no source edit on a bug before a recorded failing test).
- `hooks/sandbox_guard.py`: pipeline agent runs may use only `./.sdlc/run-tests` in Bash and may touch files only inside their worktree.
- `hooks/connector_guard.py`: one connector tool per call.
- Tasks tagged `security`, `production` or `money` never run on third-party gateway models.

Gateway models see repository content, which is sent to third-party providers. Tests the agents write run on the host unless the test command is a container.

## Layout

| Path | What |
|---|---|
| `orchestrator/` | state machine, pipeline driver, gates, hydrator, runner, routed build, model list |
| `hooks/` | the deterministic guards above |
| `agents/`, `skills/` | the verifier agent and the enrichment skill |
| `bench/` | benchmarks: synthetic, Ambig-SWE, SWE-bench (one instance), SWE-bench Pro |
| `docs/` | PRD, intent, spec and plan |
| `tests/` | pytest suite, no network |

## Use

Requires Python 3.11+, `pytest`, and the Claude Code CLI (`claude`). The SWE-bench benches need Docker.

```bash
python3 -m pytest -q                      # tests, no network
python3 -m orchestrator.models            # list models and prices
python3 -m bench.sandbox_smoke            # live check of the sandbox hook (~$0.03)
python3 -m bench.swe_pro run 5            # SWE-bench Pro, Docker, official grader (paid)
```

Run the pipeline from a target repo:

```bash
python3 <plugin root>/orchestrator/cli.py ready|poll|accept|edited ...
```

The ladder in `routing.json` is Claude-only (your Claude Code login). Gateway rungs (`gw:...`) still work through a local 9Router gateway at `routing.json`'s `gateway` URL if you add them; the token is read from the macOS keychain, using the service named in `~/.nadav-kit/models.json`.

## Results so far

SWE-bench Pro, Python instances, official grader:
- 50 instances not used for tuning, first try: 27 of 50 resolved (54%), on the earlier DeepSeek-first ladder.
- 20 instances used for tuning, after re-runs: 18 of 20.
- Paired run on 24 fresh instances (2026-12-07): single Sonnet build 17, routed build 14.

Most misses fail hidden-test details the ticket does not state, or change behaviour the ticket never asked to change. About a third of tasks flip outcome run to run, so small gaps are noise. Run log and root causes: [docs/results.md](docs/results.md); known limits: `CLAUDE.md`.
