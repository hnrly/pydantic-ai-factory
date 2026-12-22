# Testing & Debugging Factories

## Offline Testing with `TestModel` and `FunctionModel`

Never make live model calls in unit tests. Override each agent's model with Pydantic AI's `TestModel` or `FunctionModel` via `agent.override(model=...)` while running the real `Factory`, `Station`, `Gate`, `Rework`, `Checkpoint`, and `Store`:

```python
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai_factory import Factory, MemoryStore

@pytest.mark.anyio
async def test_rework_recovers_after_gate_failure() -> None:
    attempts = 0

    def scripted(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return ModelResponse(parts=[TextPart("Draft without headline")])
        return ModelResponse(parts=[TextPart("# Fixed headline\n\nBody text.")])

    store = MemoryStore()
    with writer.override(model=FunctionModel(scripted)):
        run = await factory.run("Announce v0.4.0.", store=store)

    assert run.outcome == "passed"
    assert [(s.attempt, s.outcome) for s in run.steps] == [(1, "failed"), (2, "passed")]
```

### Testing Checkpoints and Stale Answers

```python
store = MemoryStore()
with writer.override(model=TestModel(custom_output_text="# Ready")):
    waiting = factory.run_sync("Announce v0.4.0.", store=store)

assert waiting.outcome == "waiting"
assert waiting.waiting is not None and waiting.waiting.kind == "approval"

first = waiting.approve(by="reviewer")
stale = waiting.reject(by="maintainer", note="Too late.")

done = factory.resume_sync(first, store=store)
assert done.outcome == "passed"

problem = factory.check(store.get_run_sync(waiting.run_id), stale)
assert problem is not None and problem.stale is True
```

## Preflight Inspection Helpers

Inspect a factory statically before starting any run:

| Call | What it returns |
|---|---|
| `factory.shape()` | Frozen `FactoryShape` (stations, versions, types, gates, agents, methodologies, rework, routes, digest). Serialisable via `model_dump_json()`. |
| `factory.agents()` | `dict[str, tuple[Agent, ...]]` mapping station name to every Pydantic AI agent it runs. |
| `factory.methodologies()` | `dict[str, tuple[Methodology, ...]]` listing every methodology per station. |
| `factory.check(run, answer)` | Returns `None` if `answer` is valid for `run`, else `AnswerProblem(reason=..., stale=...)`. |
| `check_durable_capabilities(factory)` | Raises `DurableCapabilityError` if any capability declares `durable_unsupported_reason`. |

## Pydantic AI Gateway & Logfire Observability

- **Pydantic AI Gateway**: Set `PYDANTIC_AI_GATEWAY_API_KEY` and prefix any model string with `gateway/` (for example `"gateway/anthropic:claude-opus-5-5"` or `"gateway/openai:gpt-5"`).
- **Logfire tracing**: Every factory emits OpenTelemetry spans (`factory`, `station`, `agent`, `gate`, `answer`) tagged with `factory.run.id`. Configure Logfire once at start-up with `LOGFIRE_TOKEN`:

```python
import logfire

logfire.configure(service_name="my-factory")
logfire.instrument_pydantic_ai()  # traces model & tool calls inside each station span
```

## Debugging Run Outcomes

| `run.outcome` | `step.outcome` | Meaning & Where to Look |
|---|---|---|
| `"passed"` | `"passed"` / `"not_judged"` | All executed stations completed and passed their gates. |
| `"failed"` | `"failed"` | A plain-code gate (or human `Reject`) judged the work and rejected it. Inspect `run.steps[-1].decision.reasons`. |
| `"errored"` | `"did_not_run"` | A station raised an error, missed required gate evidence (`requires=[...]`), hit an undeclared `Route` target, or was abandoned. Inspect `run.steps[-1].reason` or `run.abandoned`. |
| `"waiting"` | `"passed"` / `"not_judged"` | Paused at `Checkpoint`, `escalate(...)`, or deferred tool call (`AskPerson` / `requires_approval=True`). Inspect `run.waiting.kind`, `run.questions`, `run.actions`. |
| `"running"` | — | In progress, or process died mid-station. Recover with `InProcessRuntime(step_store=...).recover(...)` or end cleanly with `factory.abandon(...)`. |
