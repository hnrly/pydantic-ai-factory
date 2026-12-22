# Stations, Gates, Budgets & Checkpoints

## Defining Stations

### Wrap a Single Agent

```python
from pydantic_ai import Agent
from pydantic_ai_factory import station

designer = Agent("anthropic:claude-opus-5-5", name="designer", instructions="Write a short design.")
design = station(designer, name="design", gate=my_gate, approval=True)
```

### Custom Async Station Function

Use `@station` when a station coordinates multiple agents, records extra evidence, runs deterministic tools, or transforms typed inputs/outputs:

```python
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai_factory import Budget, Checkpoint, StationContext, station


class Draft(BaseModel):
    title: str
    body: str


drafter = Agent("anthropic:claude-opus-5-5", name="drafter", output_type=Draft)
reviewer = Agent("anthropic:claude-opus-5-5", name="reviewer", instructions="List gaps.")


@station(
    name="draft",
    version="1",
    gate=my_gate,
    approval=Checkpoint(reason="Review draft before publishing"),
    budget=Budget(max_tokens=40_000, max_requests=10, max_cost_usd=0.50),
)
async def draft_station(ctx: StationContext, goal: str) -> Draft:
    draft = (await ctx.run_agent(drafter, goal)).output
    notes = (await ctx.run_agent(reviewer, draft.body)).output
    await ctx.record(notes)  # stored as an Evidence artifact for gates
    return draft
```

### Dynamic Agent Dispatch

`@station` inspects names referenced in the function body to populate `station.agents`. If an agent is looked up dynamically (e.g. from a dict), declare all candidates explicitly:

```python
BY_KIND = {"bug": bug_agent, "feature": feature_agent}


@station(agents=[bug_agent, feature_agent])
async def triage(ctx: StationContext, kind: str) -> str:
    return (await ctx.run_agent(BY_KIND[kind], "Triage this item.")).output
```

### `StationContext` Reference

Write `StationContext[MyDeps]` to type `ctx.deps` (passed via `factory.run(..., deps=...)`).

| Member | Purpose |
|---|---|
| `await ctx.run_agent(agent, prompt, **kwargs)` | Runs an ordinary Pydantic AI agent, persists its `Conversation`, collects `Methodology` evidence, handles deferred tool pauses, and returns `AgentRunResult`. |
| `await ctx.record(payload)` | Records any Pydantic-serialisable value as an `Artifact` in the station's `Evidence`. |
| `ctx.deps` | Caller-supplied dependencies (clients, config, settings). |
| `ctx.attempt` | 1-based attempt counter for this station. |
| `ctx.feedback` | Structured reasons why work returned (failed gate or human `Changes` note). |
| `ctx.run_id` | Current run identifier. |

## Writing Plain-Code Gates

A gate is a pure function `(output: Artifact[T], evidence: Evidence) -> Verdict`. It never performs I/O or calls a model.

```python
from pydantic import BaseModel
from pydantic_ai_factory import Artifact, Evidence, Verdict, escalate, failed, gate, passed


class CheckSummary(BaseModel):
    passed: int
    failed: int


@gate(version="1", requires=[CheckSummary])
def checks_green(output: Artifact[str], evidence: Evidence) -> Verdict:
    summary = evidence.one(CheckSummary).payload
    if summary.failed == 0 and summary.passed > 0:
        return passed(f"all {summary.passed} checks passed")
    if summary.passed == 0:
        return escalate("no checks executed; requires human judgement")
    return failed(f"{summary.failed} checks failed")
```

- **Verdicts**: `passed(*reasons)`, `failed(*reasons)`, `escalate(*reasons)` — each requires at least one non-empty reason.
- **Evidence queries**: `evidence.one(ModelType)` (exactly one record), `evidence.of(ModelType)` (all records of that type in order).
- **Missing required evidence**: If a type listed in `requires=[...]` was never recorded, the gate is `NotEvaluated` and the station ends `"did_not_run"` (not `"failed"`).
- **Versioning**: Bump `version="2"` whenever gate rules change so stored verdicts remain auditable.

## Budgets and `BudgetGuard`

Attach `Budget(...)` to a `Station` (or pass `BudgetGuard(budget)` as a Pydantic AI capability) to enforce token, request, tool-call, wall-time, or USD cost limits across Explore → Wrap-up → Submit-only phases:

```python
from pydantic_ai_factory import Budget, BudgetGuard, station

budget = Budget(
    max_requests=15,
    max_tokens=80_000,
    max_tool_calls=40,
    max_cost_usd=1.00,
    max_wall_seconds=120.0,
)
```

`Run.usage` and `StationResult.usage` record `UsageSummary` (tokens, requests, tool calls, USD cost, wall time).

## Human Checkpoints & Deferred Tool Calls

### Conditional Checkpoints

`approval=True` is shorthand for `Checkpoint()`, which always pauses after every gate passes. Pass `Checkpoint(when=..., approvers=..., reason=...)` for conditional plain-code sign-off:

```python
from pydantic_ai_factory import Checkpoint, StationContext, station


@station(
    approval=Checkpoint(
        when=lambda output, evidence: "migration" in output.payload.lower(),
        approvers=("staff-eng", "dba"),
        reason="Database migrations require explicit sign-off.",
    )
)
async def plan_change(ctx: StationContext, request: str) -> str:
    return request
```

Answer a waiting run with:
- `run.approve(by="reviewer")` -> `Approve`
- `run.request_changes(by="reviewer", note="Add rollback step.")` -> `Changes` (triggers one rework attempt with the note in the agent's conversation)
- `run.reject(by="reviewer", note="Out of scope.")` -> `Reject` (ends run as `"failed"`)

Every checkpoint answer is also recorded as a structured `FeedbackUnit` on `run.feedback_units`.

### Asking a Person Mid-Run (`AskPerson`)

`AskPerson` wraps Pydantic AI Harness `AskUser` without an in-process answerer so the run pauses cleanly (`waiting.kind == "tool-calls"`):

```python
from pydantic_ai import Agent
from pydantic_ai_factory import AskPerson, Factory, MemoryStore, station

designer = Agent(
    "anthropic:claude-opus-5-5",
    name="designer",
    capabilities=[AskPerson(max_rounds=2)],
)
factory = Factory("design", [station(designer)])
store = MemoryStore()

waiting = factory.run_sync("Build an invoice exporter.", store=store)
if waiting.outcome == "waiting" and waiting.questions:
    answers = {q: q.options[0].label for q in waiting.questions}
    done = factory.resume_sync(waiting.reply(answers, by="reviewer"), store=store)
```

For tools decorated with `@agent.tool_plain(requires_approval=True)`, answer with `run.allow(by="reviewer")` or `run.deny(by="reviewer", note="...")`.
