"""Zero-engine local crash recovery with Pydantic AI Harness StepPersistence and runtime hooks."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai_harness.step_persistence import (
    FileStepStore,
    InMemoryStepStore,
    SqliteStepStore,
    StepStore,
    ToolEffectRecord,
)

from pydantic_ai_factory import (
    CannotRecover,
    DurableCapabilityError,
    Factory,
    InProcessRuntime,
    MemoryStore,
    StationContext,
    UnresolvedToolEffectsError,
    check_durable_capabilities,
    recover_run,
    station,
)
from pydantic_ai_factory.runtime import (
    agent_capabilities,
    has_durability_capability,
    step_run_id,
)


@dataclass
class _NonDurableCapability(AbstractCapability[Any]):
    """Synthetic capability declaring itself incompatible with durable replay."""

    id: str | None = field(default="non_durable_test", kw_only=True)

    def durable_unsupported_reason(self, spec: Any) -> str | None:
        return "holds an unserialisable local file handle"


@pytest.mark.anyio
async def test_in_process_runtime_persists_steps_to_harness_step_store() -> None:
    writer: Agent[None, str] = Agent("test", name="writer")

    @station
    async def draft(ctx: StationContext, prompt: str) -> str:
        result = await ctx.run_agent(writer, prompt)
        return result.output

    factory = Factory("docs", [draft])
    store = MemoryStore()
    step_store = InMemoryStepStore()
    runtime = InProcessRuntime(step_store=step_store)

    def reply(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("finished draft")])

    with writer.override(model=FunctionModel(reply)):
        run = await factory.run("write a note", store=store, run_id="run-1", runtime=runtime)

    assert run.outcome == "passed"
    assert run.output == "finished draft"
    sid = step_run_id("run-1", "draft", 1, 0, "writer")
    persisted = await step_store.get_run(run_id=sid)
    assert persisted is not None
    assert persisted.agent_name == "writer"
    assert persisted.parent_run_id == "run-1"
    assert await step_store.latest_snapshot(run_id=sid) is not None


@pytest.mark.anyio
@pytest.mark.parametrize("backend", ["file", "sqlite"])
async def test_recover_resumes_crashed_station_from_settled_step_persistence_turns(
    tmp_path: Path, backend: str
) -> None:
    first_agent: Agent[None, str] = Agent("test", name="first_agent")
    second_agent: Agent[None, str] = Agent("test", name="second_agent")
    first_calls = 0
    seen_history_lengths: list[int] = []

    @station
    async def step_one(ctx: StationContext, prompt: str) -> str:
        nonlocal first_calls
        first_calls += 1
        result = await ctx.run_agent(first_agent, prompt)
        return result.output

    @station
    async def step_two(ctx: StationContext, draft: str) -> str:
        result = await ctx.run_agent(second_agent, f"polish: {draft}")
        return result.output

    factory = Factory("two-step", [step_one, step_two])
    store = MemoryStore()
    step_store: StepStore = (
        FileStepStore(tmp_path / "steps")
        if backend == "file"
        else SqliteStepStore(database=tmp_path / "steps.db")
    )
    runtime = InProcessRuntime(step_store=step_store)

    class _SimulatedCrash(BaseException):
        """BaseException bypasses Station's except Exception handler like SIGKILL."""

    crashed = False

    def first_model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("step-one-done")])

    def second_model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal crashed
        seen_history_lengths.append(len(messages))
        if not crashed:
            crashed = True
            raise _SimulatedCrash("process killed mid-station")
        return ModelResponse(parts=[TextPart("step-two-done")])

    with (
        first_agent.override(model=FunctionModel(first_model)),
        second_agent.override(model=FunctionModel(second_model)),
        pytest.raises(_SimulatedCrash),
    ):
        await runtime.start(factory, "hello", store=store, run_id="crash-1")

    # Store recorded step_one as passed and run as still running at step_two.
    mid = await store.get_run("crash-1")
    assert mid.outcome == "running"
    assert mid.station == "step_two"
    assert len(mid.steps) == 1
    assert first_calls == 1

    # Recovering skips step_one completely and runs step_two to completion.
    with (
        first_agent.override(model=FunctionModel(first_model)),
        second_agent.override(model=FunctionModel(second_model)),
    ):
        recovered = await runtime.recover(factory, "crash-1", store=store)

    assert recovered.outcome == "passed"
    assert recovered.output == "step-two-done"
    assert first_calls == 1
    assert len(recovered.steps) == 2


@pytest.mark.anyio
async def test_recover_raises_on_unresolved_tool_effects_unless_allowed() -> None:
    worker: Agent[None, str] = Agent("test", name="worker")

    @station
    async def work(ctx: StationContext, prompt: str) -> str:
        result = await ctx.run_agent(worker, prompt)
        return result.output

    factory = Factory("tool-crash", [work])
    store = MemoryStore()
    step_store = InMemoryStepStore()
    runtime = InProcessRuntime(step_store=step_store)

    class _Crash(BaseException):
        pass

    def crash_once(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        raise _Crash("killed during tool")

    with worker.override(model=FunctionModel(crash_once)), pytest.raises(_Crash):
        await runtime.start(factory, "do it", store=store, run_id="tool-run")

    sid = step_run_id("tool-run", "work", 1, 0, "worker")
    await step_store.record_tool_effect(
        ToolEffectRecord(
            run_id=sid,
            tool_call_id="call-1",
            tool_name="charge_card",
            status="started",
        )
    )

    def ok_model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("recovered")])

    with (
        worker.override(model=FunctionModel(ok_model)),
        pytest.raises(UnresolvedToolEffectsError, match="charge_card") as exc_info,
    ):
        await runtime.recover(factory, "tool-run", store=store)

    assert len(exc_info.value.effects) == 1
    assert exc_info.value.effects[0].tool_name == "charge_card"

    with worker.override(model=FunctionModel(ok_model)):
        res = await recover_run(
            factory,
            "tool-run",
            store=store,
            step_store=step_store,
            allow_interrupted=True,
        )
    assert res.outcome == "passed"
    assert res.output == "recovered"


@pytest.mark.anyio
async def test_recover_refuses_completed_or_mismatched_runs() -> None:
    @station
    async def echo(_ctx: StationContext, text: str) -> str:
        return text

    factory = Factory("echo", [echo])
    other = Factory("other", [echo])
    store = MemoryStore()
    run = await factory.run("hi", store=store, run_id="done-1")
    assert run.outcome == "passed"

    with pytest.raises(CannotRecover, match="not running"):
        await recover_run(factory, "done-1", store=store)

    with pytest.raises(CannotRecover, match="not running"):
        await recover_run(other, "done-1", store=store)


def test_check_durable_capabilities_rejects_unsupported_capability() -> None:
    safe: Agent[None, str] = Agent("test", name="safe")
    unsafe: Agent[None, str] = Agent(
        "test",
        name="unsafe",
        capabilities=[_NonDurableCapability()],
    )

    @station
    async def good(ctx: StationContext, text: str) -> str:
        return (await ctx.run_agent(safe, text)).output

    @station
    async def bad(ctx: StationContext, text: str) -> str:
        return (await ctx.run_agent(unsafe, text)).output

    check_durable_capabilities(Factory("good-factory", [good]))
    assert not has_durability_capability(safe)
    assert len(agent_capabilities(unsafe)) >= 1

    with pytest.raises(DurableCapabilityError, match="unserialisable local file handle"):
        check_durable_capabilities(Factory("bad-factory", [bad]))


def test_unresolved_tool_effects_error_carries_effects() -> None:
    effect = ToolEffectRecord(
        run_id="r:s:1:0:a",
        tool_call_id="tc-1",
        tool_name="send_email",
        status="started",
    )
    err = UnresolvedToolEffectsError("r", "r:s:1:0:a", [effect])
    assert err.run_id == "r"
    assert err.step_run_id == "r:s:1:0:a"
    assert err.effects == (effect,)
    assert "send_email" in str(err)
