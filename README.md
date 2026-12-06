# AIE plugin

An agentic software delivery pipeline, packaged as a Claude Code plugin. It takes a ticket, asks a human about what is unclear, reproduces the bug or plans the feature, and builds the change as small checked tasks, each on the cheapest model that can do it.

Status: research prototype. It runs end to end on benchmarks (SWE-bench Pro, Ambig-SWE) against mock Jira, Slack and GitHub. Live connector writes, real PRs and deployment are not built yet.

## How it works

<p align="center">
  <img src="docs/workflow.gif" width="840" alt="Animation that follows one Jira ticket through the pipeline: intake, Gate A with an ask-a-human loop, repro then plan, a routed build that climbs the model ladder after a failed review and a turn cap, and Gate B. It ends zoomed out on the whole pipeline.">
</p>

1. **Intake.** A ticket becomes `.sdlc/<KEY>/intent.md` (the hydrator).
2. **Gate A.** An LLM judge decides whether the ticket is clear enough to build. If not, the Ask-a-Human router sends at most 5 questions (Slack, mirrored to Jira), over at most 2 rounds.
3. **Repro or plan.** Bugs get a failing test first (`orchestrator/repro.py`); features get a plan.
4. **Routed build** (`orchestrator/routed.py`). The plan is split into at most 6 atomic tasks. Each task runs on the cheapest rung of the model ladder in `routing.json` and is kept only if:
   - its diff stays inside the files it named,
   - its check fails before and passes after,
   - an Opus review passes it (the reviewer also sees the ticket and rejects tests that expect values the ticket contradicts).

   A failed task gets one retry, then moves up the ladder. A gateway run that times out or hits the turn cap moves up straight away.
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

Gateway rungs (`gw:...`) go through a local 9Router gateway at `routing.json`'s `gateway` URL. The token is read from the macOS keychain, using the service named in `~/.nadav-kit/models.json`. Without a gateway, set the ladder in `routing.json` to Claude models only.

## Results so far

SWE-bench Pro, 20 fresh Python instances, after re-runs: 17 of 20 resolved. The remaining misses fail hidden-test details the spec does not state. The sample is small: this is evidence that the plumbing works, not a resolve rate. Details, root causes and known limits are in `CLAUDE.md`.
