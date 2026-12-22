---
name: building-ai-factories
description: Build typed, durable AI factories with pydantic-ai-factory — stations, plain-code evidence gates, conditional human checkpoints, goals and signals, structured control flow (Route, Parallel, Rework, Budget, nested Factory.as_station()), custom Methodologies with bundled SKILL.md skills, durable execution (InProcessRuntime + StepPersistence, DBOSRuntime, TemporalRuntime), production stores, triggers, web board, Open Factory Spec YAML, and offline testing. Use when the user mentions pydantic-ai-factory, imports pydantic_ai_factory, or asks to build an AI factory, station, gate, checkpoint, methodology, or durable multi-station agent pipeline on Pydantic AI.
license: MIT
compatibility: Requires Python 3.11+
metadata:
  version: "0.4.0"
  author: hnrly
---

# Building AI Factories with Pydantic AI Factory

**Pydantic AI Factory** (`pydantic-ai-factory`) builds typed, durable AI factories on top of Pydantic AI and Pydantic AI Harness. Its core separation is strict: **did the station run?** and **did its output pass a plain-code gate over recorded evidence?** Your agents remain ordinary Pydantic AI `Agent` instances; the factory adds typed station boundaries, immutable content-addressed artifacts, plain-code gates, conditional human checkpoints, bounded rework, and durable execution.

This skill covers the domain-agnostic core (`pydantic-ai-factory`). For the experimental four-station software factory (`SoftwareFactory`, methodology packs, workspaces), load `building-software-factories`. For core Pydantic AI agents and harness capabilities, pair with Pydantic's official `building-pydantic-ai-agents` and `pydantic-ai-harness` skills from `pydantic/skills`.

## When to Use This Skill

Invoke this skill when:
- The user mentions `pydantic-ai-factory` or code imports `pydantic_ai_factory`
- The user wants a multi-station agent pipeline with typed handoffs, plain-code gates, recorded evidence, or human approval checkpoints
- The user wants to add `Rework`, `Route` branching, `Parallel` fan-out, `Budget`/`BudgetGuard`, or nested sub-factories (`Factory.as_station()`)
- The user wants to convert external webhooks, cron schedules, GitHub, or Slack events into `Signal`s and `Goal`s
- The user wants to write a custom `Methodology` capability with bundled `SKILL.md` skills and a plain-code gate
- The user wants durable factory execution on `InProcessRuntime` + `StepPersistence`, `DBOSRuntime`, or `TemporalRuntime`
- The user wants to serve a factory on the web board (`board_app`), load/export Open Factory Spec (`factory.yaml`), or test factories offline with `TestModel` / `FunctionModel`

Do **not** use this skill for:
- Single-agent Pydantic AI apps with no stations, gates, or checkpoints (use `building-pydantic-ai-agents`)
- `SoftwareFactory` stations, packs, and workspaces (use `building-software-factories`)
- Non-Pydantic-AI orchestration frameworks

## Quick-Start Patterns

### Minimal Factory with Station, Plain-Code Gate, and Checkpoint

```python
from pydantic_ai import Agent
from pydantic_ai_factory import (
    Artifact,
    Checkpoint,
    Evidence,
    Factory,
    MemoryStore,
    StationContext,
    Verdict,
    failed,
    gate,
    passed,
    station,
)

writer = Agent(
    "anthropic:claude-opus-5-5",
    name="writer",  # Every Agent MUST have an explicit, distinct name=
    instructions="Draft a short launch note.",
)


@gate(version="1")
def has_headline(output: Artifact[str], evidence: Evidence) -> Verdict:
    if output.payload.lstrip().startswith("# "):
        return passed("has a headline")
    return failed("missing '# ' headline")


@station(gate=has_headline, approval=Checkpoint(reason="Sign off before publishing"))
async def draft(ctx: StationContext, goal: str) -> str:
    return (await ctx.run_agent(writer, goal)).output


factory = Factory(name="notes", stations=(draft,))
store = MemoryStore()

waiting = factory.run_sync("Announce v0.4.0.", store=store)
assert waiting.outcome == "waiting" and waiting.waiting is not None

done = factory.resume_sync(waiting.approve(by="reviewer"), store=store)
assert done.outcome == "passed"
```

### Multi-Station Factory with Typed Handoffs and Bounded Rework

```python
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai_factory import (
    Artifact,
    Evidence,
    Factory,
    MemoryStore,
    Rework,
    StationContext,
    Verdict,
    failed,
    gate,
    passed,
    station,
)


class Brief(BaseModel):
    title: str
    bullet_points: list[str]


researcher = Agent("anthropic:claude-opus-5-5", name="researcher", output_type=Brief)
editor = Agent("anthropic:claude-opus-5-5", name="editor", instructions="Polish into a memo.")


@gate(version="1")
def has_three_points(output: Artifact[Brief], evidence: Evidence) -> Verdict:
    if len(output.payload.bullet_points) >= 3:
        return passed("at least three bullet points")
    return failed(f"only {len(output.payload.bullet_points)} bullet points; need at least 3")


research = station(researcher, name="research", gate=has_three_points)


@station
async def edit(ctx: StationContext, brief: Brief) -> str:
    return (await ctx.run_agent(editor, brief.model_dump_json())).output


factory = Factory(
    name="memos",
    stations=(research, edit),
    rework=(Rework(research, limit=2, identical_failure_limit=2),),
)
run = factory.run_sync("Summarise Q4 retention.", store=MemoryStore())
```

### Attach Built-in Methodologies (Zero Config)

Every built-in methodology is a Pydantic AI `AbstractCapability` with bundled `SKILL.md` + `references/` loaded via `importlib.resources` (`read_files=True`, no `skills_dir` required):

```python
from pydantic_ai import Agent
from pydantic_ai_factory import Factory, MemoryStore, station
from pydantic_ai_factory.methodologies import (
    CompartmentalizedReview,
    VerificationBeforeCompletion,
)

analyst = Agent(
    "anthropic:claude-opus-5-5",
    name="analyst",
    capabilities=[
        VerificationBeforeCompletion(),
        CompartmentalizedReview(),
    ],
)

factory = Factory("diligence", [station(analyst)])
```

## Task Routing Table

Load only the reference file(s) needed for the current task; each is self-contained.

| I want to... | Reference |
|---|---|
| Write `@station` / `station(agent)`, use `StationContext` (`run_agent`, `record`), write `@gate` functions, set `Budget`/`BudgetGuard`, add `Checkpoint(when=...)`, handle `AskPerson` / deferred tools | [Stations, Gates & Checkpoints](./references/STATIONS-AND-GATES.md) |
| Wire `Factory`, `Rework`, `Route` branching, `Parallel` fan-out, `Factory.as_station()`, `VersionedFactory`, `Goal` / `Criterion` / `goal.as_capability()`, or `Signal` + `accept` intake | [Control Flow, Goals & Signals](./references/CONTROL-FLOW-AND-GOALS.md) |
| Use built-in core methodologies (`ElephantGoldfish`, `CompartmentalizedReview`, `HoldoutVerification`, `AdversarialRefinement`, `VerificationBeforeCompletion`, `CompoundLearning`, `FreshContextLoop`), write a custom `Methodology`, or bundle `SKILL.md` + `references/` | [Methodologies & Skills](./references/METHODOLOGIES-AND-SKILLS.md) |
| Choose a `Store` (`MemoryStore`, `LocalStore`, `SQLiteStore`, `PostgresStore`, `ObjectArtifactStore`), use `InProcessRuntime` + `StepPersistence`, or deploy on `DBOSRuntime` / `TemporalRuntime` | [Runtimes & Stores](./references/RUNTIMES-AND-STORES.md) |
| Wire `WebhookTrigger`, `CronTrigger`, `GitHubTrigger`, `SlackTrigger`, `SignalSink`, `board_app` with SSE & RBAC, `SecretRedactor`, or load/export OFS `factory.yaml` | [Triggers, Board & OFS](./references/TRIGGERS-BOARD-AND-OFS.md) |
| Test factories offline with `TestModel` / `FunctionModel`, inspect `factory.shape()`, validate answers with `factory.check()`, or debug `did_not_run` / `failed` / `errored` | [Testing & Debugging](./references/TESTING-AND-DEBUGGING.md) |

## Install Matrix

```bash
pip install pydantic-ai-factory "pydantic-ai-slim[anthropic]"
```

| Extra | Adds |
|---|---|
| `pydantic-ai-factory[coder]` | Pydantic AI Harness `Coder` file-editing and shell tools |
| `pydantic-ai-factory[dbos]` | `DBOSRuntime` & `DBOSSignalSink` on Pydantic AI `DBOSDurability` |
| `pydantic-ai-factory[temporal]` | `TemporalRuntime` (`FactoryRunWorkflow`) & `TemporalSignalSink` |
| `pydantic-ai-factory[postgres]` | `PostgresStore` (JSONB runs, CAS writes, `v1` migrations, pruning) |
| `pydantic-ai-factory[s3]` | `ObjectArtifactStore` backed by Harness `S3MediaStore` (S3/R2/GCS) |
| `pydantic-ai-factory[web]` | FastAPI `board_app` (SSE, RBAC, redaction) and `trigger_router` |
| `pydantic-ai-factory[ofs]` | Open Factory Spec `v0.1` YAML loader/exporter (`load_ofs`, `export_ofs`) |
| `pydantic-ai-factory[software]` | Experimental `pydantic-ai-factory-software` (`SoftwareFactory`, CLI) |
| `pydantic-ai-factory[evals]` | `pydantic-ai-factory-evals` (benchmarks, Pareto frontiers, scorers) |

## Core Design Principles

1. **Definitions are frozen data; state lives in the `Store`.** A `Factory`, `Station`, `Gate`, `Checkpoint`, and `Goal` hold no mutable run state. Running returns an immutable `Run` saved in the store after every step, so any process can resume it.
2. **A model never decides a gate.** Models produce work and evidence; plain Python `@gate` functions judge recorded `Evidence` and return `passed(...)`, `failed(...)`, or `escalate(...)`. Keep gates pure (no I/O, no model calls).
3. **Separate "did not run" from "failed".** On a `StationResult`, `"did_not_run"` means an error or missing required evidence prevented judgement; on a `Run`, `"errored"` means a station could not run or the run was abandoned, whereas `"failed"` means a gate judged the output and rejected it.
4. **Stay close to Pydantic AI and Pydantic AI Harness.** `"Capability"` always means Pydantic AI's `AbstractCapability`. Give every `Agent` an explicit `name=`, give every custom capability a stable `id`, and return a fresh copy from `for_run()` if it keeps per-run state.
5. **Keep station glue deterministic across resumes.** When a station pauses for a deferred tool call (`AskPerson` or `requires_approval=True`) and resumes, the station function replays from the top while completed `ctx.run_agent(...)` calls return cached results immediately. Put non-deterministic I/O inside agent tools or separate stations.

## Common Gotchas

- **Missing `Agent(name=...)`**: `ctx.run_agent` keys stored `Conversation` history by `agent.name`. Always pass an explicit, unique `name=` on every `Agent`.
- **Dynamic agent lookup not declared**: `@station` discovers agents referenced by name in the function body. If a station picks an agent from a dict/list at runtime, declare it with `@station(agents=[a, b])` or `ctx.run_agent` raises `StationDefinitionError`.
- **Missing gate evidence causes `did_not_run` / `errored` (not `failed`)**: If a gate declares `requires=[MyEvidence]` and the station never calls `await ctx.record(MyEvidence(...))`, the gate is not evaluated and `Rework` will NOT trigger.
- **Agents with output validators and deferred tools**: `ctx.run_agent` adds `DeferredToolRequests` to an agent's output type so it can pause for `AskPerson` / approval tools; if your agent has `@agent.output_validator`, include `DeferredToolRequests` in `output_type` yourself.
- **Stale answers raise `RunConflict`**: Answers (`Approve`, `Changes`, `Reject`, `Reply`) bind to the run's `revision` and `work` artifact digest. Use `factory.check(run, answer)` to inspect problems before resuming.
- **Do not use `Mission` (renamed to `Goal` in `0.4.0`)**: `Mission` -> `Goal`, `mission_ref` -> `goal_ref`, `success_criteria` -> `criteria`, `to_mission` -> `to_goal`.
