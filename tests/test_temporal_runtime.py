"""Tests for TemporalRuntime composing natively with Pydantic AI's TemporalDurability."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.durable_exec.temporal import (
    AgentPlugin,
    PydanticAIPlugin,
    TemporalDurability,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from temporalio.testing import WorkflowEnvironment

from pydantic_ai_factory import (
    ApprovalRefused,
    Dispatcher,
    DurableCapabilityError,
    Factory,
    FactoryRuntime,
    MemoryStore,
    StationContext,
    station,
)
from pydantic_ai_factory.runtime import TemporalRuntime


@dataclass
class _UnsupportedCap(AbstractCapability[Any]):
    def durable_unsupported_reason(self, spec: Any) -> str | None:
        return "uses live local handle"


@pytest.mark.anyio
async def test_temporal_runtime_executes_factory_workflow_end_to_end() -> None:
    async def write_model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("v1 draft")])

    async def review_model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("approved: v1 draft")])

    writer: Agent[None, str] = Agent(FunctionModel(write_model), name="writer")
    reviewer: Agent[None, str] = Agent(FunctionModel(review_model), name="reviewer")

    @station
    async def draft(ctx: StationContext, prompt: str) -> str:
        return (await ctx.run_agent(writer, prompt)).output

    @station
    async def review(ctx: StationContext, text: str) -> str:
        return (await ctx.run_agent(reviewer, f"review: {text}")).output

    factory = Factory("editorial", [draft, review])
    store = MemoryStore()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        runtime = TemporalRuntime(client=env.client)
        assert isinstance(runtime, FactoryRuntime)
        assert isinstance(runtime.as_dispatcher(factory, store=store), Dispatcher)

        async with runtime.worker():
            run = await factory.run("launch post", store=store, run_id="t-1", runtime=runtime)

    assert run.outcome == "passed"
    assert run.output == "approved: v1 draft"
    assert (await runtime.status("t-1", store=store)).output == "approved: v1 draft"


@pytest.mark.anyio
async def test_temporal_runtime_suspends_for_human_approval_and_resumes_via_update_and_query() -> (
    None
):
    async def write_model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("hello temporal")])

    writer: Agent[None, str] = Agent(FunctionModel(write_model), name="writer")

    @station(approval=True)
    async def draft(ctx: StationContext, prompt: str) -> str:
        return (await ctx.run_agent(writer, prompt)).output

    @station
    async def publish(ctx: StationContext, text: str) -> str:
        return f"published:{text}"

    factory = Factory("publish-flow", [draft, publish])
    store = MemoryStore()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        runtime = TemporalRuntime(client=env.client)
        async with runtime.worker():
            run_id, handle = await runtime.start_durable(
                factory, "go", store=store, run_id="t-wait"
            )
            assert run_id == "t-wait"

            # Wait until the activity saves the waiting run and the workflow suspends.
            waiting = None
            for _ in range(100):
                try:
                    candidate = await store.get_run("t-wait")
                    if candidate.outcome == "waiting":
                        waiting = candidate
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.05)
            assert waiting is not None

            # Live Temporal query reflects the waiting station.
            queried = await handle.query("status")
            assert queried["outcome"] == "waiting"
            assert queried["station"] == "draft"

            # Invalid answer is refused before hitting Temporal.
            bad = waiting.approve(by="luke").model_copy(update={"work": None})
            with pytest.raises(ApprovalRefused):
                await runtime.resume(factory, bad, store=store)

            # Valid answer resumes via Temporal Update and completes the workflow.
            done = await runtime.resume(factory, waiting.approve(by="luke"), store=store)

    assert done.outcome == "passed"
    assert done.output == "published:hello temporal"


@pytest.mark.anyio
async def test_temporal_runtime_supports_signals_cancel_and_native_durability_plugins() -> None:
    durable_agent: Agent[None, str] = Agent(
        "test",
        name="durable_worker",
        capabilities=[TemporalDurability(name="durable_worker")],
    )
    plugins = TemporalRuntime.worker_plugins(durable_agent)
    assert any(isinstance(p, PydanticAIPlugin) for p in plugins)
    assert any(isinstance(p, AgentPlugin) for p in plugins)

    @station(approval=True)
    async def gate(ctx: StationContext, prompt: str) -> str:
        return f"work:{prompt}"

    factory = Factory("signal-flow", [gate])
    store = MemoryStore()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        runtime = TemporalRuntime(client=env.client)
        async with runtime.worker(agents=[durable_agent]):
            _, handle = await runtime.start_durable(
                factory, "hello", store=store, run_id="t-signal"
            )
            waiting = None
            for _ in range(100):
                try:
                    candidate = await store.get_run("t-signal")
                    if candidate.outcome == "waiting":
                        waiting = candidate
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.05)
            assert waiting is not None

            # Deliver answer via Temporal signal (fire-and-forget).
            await runtime.signal_answer(factory, waiting.approve(by="luke"))
            result = await handle.result()
            assert result["outcome"] == "passed"

            # Cancellation abandons a waiting run and cancels the workflow.
            await runtime.start_durable(factory, "cancel-me", store=store, run_id="t-cancel")
            for _ in range(100):
                try:
                    if (await store.get_run("t-cancel")).outcome == "waiting":
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.05)
            cancelled = await runtime.cancel(
                factory, "t-cancel", store=store, by="luke", reason="no longer needed"
            )
            assert cancelled.outcome == "failed"


@pytest.mark.anyio
async def test_temporal_runtime_rejects_non_durable_capabilities() -> None:
    bad_agent: Agent[None, str] = Agent("test", name="bad", capabilities=[_UnsupportedCap()])

    @station
    async def work(ctx: StationContext, text: str) -> str:
        return (await ctx.run_agent(bad_agent, text)).output

    factory = Factory("bad-temporal", [work])
    store = MemoryStore()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        runtime = TemporalRuntime(client=env.client)
        with pytest.raises(DurableCapabilityError, match="live local handle"):
            await runtime.start(factory, "go", store=store)


class _TemporalOnlyUnsupportedCap(AbstractCapability[Any]):
    """Synthetic capability that is incompatible only with Temporal's engine spec."""

    id = "temporal-only-bad"

    def durable_unsupported_reason(self, spec: Any) -> str | None:
        if spec.engine_name == "Temporal":
            return "not supported on Temporal without explicit model"
        return None


@pytest.mark.anyio
async def test_temporal_runtime_passes_temporal_engine_spec_to_capability_preflight() -> None:
    bad_agent: Agent[None, str] = Agent(
        "test", name="temporal_bad", capabilities=[_TemporalOnlyUnsupportedCap()]
    )

    @station
    async def work(ctx: StationContext, text: str) -> str:
        return (await ctx.run_agent(bad_agent, text)).output

    factory = Factory("temporal-spec-check", [work])
    store = MemoryStore()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        runtime = TemporalRuntime(client=env.client)
        with pytest.raises(DurableCapabilityError, match="not supported on Temporal"):
            await runtime.start(factory, "go", store=store)


@pytest.mark.anyio
async def test_temporal_runtime_offloads_large_artifact_payloads_out_of_workflow_history(
    tmp_path: Any,
) -> None:
    from temporalio.worker import Replayer, UnsandboxedWorkflowRunner

    from pydantic_ai_factory import SQLiteStore
    from pydantic_ai_factory.runtime import FactoryRunWorkflow
    from pydantic_ai_factory.runtime import _temporal as temporal_mod  # pyright: ignore[reportPrivateUsage]

    large_marker = "PAYLOAD_OFFLOAD_" + ("X" * 200_000)

    @station
    async def produce(_ctx: StationContext, prompt: str) -> str:
        return f"{prompt}:{large_marker}"

    @station
    async def summarize(_ctx: StationContext, body: str) -> str:
        return f"len={len(body)}"

    factory = Factory("temporal-offload", [produce, summarize])
    store = SQLiteStore(tmp_path / "offload.db")

    async with await WorkflowEnvironment.start_time_skipping() as env:
        runtime = TemporalRuntime(client=env.client)
        async with runtime.worker():
            run_id, handle = await runtime.start_durable(
                factory, "go", store=store, run_id="t-offload"
            )
            await handle.result()
            history = await handle.fetch_history()

    saved = await store.get_run(run_id)
    assert saved.outcome == "passed"
    assert saved.output == f"len={len('go:' + large_marker)}"

    history_json = history.to_json()
    assert large_marker not in history_json
    assert len(history_json) < len(large_marker)

    # Cold replay in a fresh cache still reconstructs the workflow deterministically.
    temporal_mod._LOADED_ARTIFACTS.clear()  # pyright: ignore[reportPrivateUsage]
    replayer = Replayer(
        workflows=[FactoryRunWorkflow],
        workflow_runner=UnsandboxedWorkflowRunner(),
    )
    await replayer.replay_workflow(history)


@pytest.mark.anyio
async def test_temporal_runtime_worker_accepts_custom_workflow_runner() -> None:
    from temporalio.worker import UnsandboxedWorkflowRunner

    async with await WorkflowEnvironment.start_time_skipping() as env:
        runtime = TemporalRuntime(client=env.client)
        default_worker = runtime.worker()
        default_cfg: dict[str, Any] = dict(default_worker.config())
        assert isinstance(default_cfg["workflow_runner"], UnsandboxedWorkflowRunner)

        custom_runner = UnsandboxedWorkflowRunner()
        custom_worker = runtime.worker(
            task_queue="pydantic-ai-factory-custom",
            workflow_runner=custom_runner,
        )
        custom_cfg: dict[str, Any] = dict(custom_worker.config())
        assert custom_cfg["workflow_runner"] is custom_runner


@pytest.mark.anyio
async def test_temporal_workflow_propagates_transient_resume_errors_instead_of_swallowing() -> None:
    from pydantic_ai_factory.runtime import (
        FactoryRunWorkflow,
        register_temporal_factory,
        unregister_temporal_factory,
    )

    @station(approval=True)
    async def draft(_ctx: StationContext, prompt: str) -> str:
        return f"draft:{prompt}"

    factory = Factory("temporal-transient-err", [draft])
    store = MemoryStore()
    register_temporal_factory(factory, store)

    try:
        wf = FactoryRunWorkflow()

        async def _fake_initial(*_args: Any, **_kwargs: Any) -> Any:
            return await factory.run("hi", store=store, run_id="t-err")

        async def _transient_resume(*_args: Any, **_kwargs: Any) -> Any:
            raise ConnectionError("transient Temporal activity outage")

        wf._run_initial = _fake_initial  # type: ignore[method-assign]
        wf._run_resume = _transient_resume  # type: ignore[method-assign]
        wf.deliver_answer("{}")

        from temporalio import workflow as temporal_workflow

        original_wait = temporal_workflow.wait_condition

        async def _immediate_wait(*_args: Any, **_kwargs: Any) -> None:
            return None

        temporal_workflow.wait_condition = _immediate_wait  # type: ignore[assignment]
        try:
            with pytest.raises(ConnectionError, match="transient Temporal activity outage"):
                await wf.run(
                    factory.name,
                    "t-err",
                    {"kind": "json", "value": "hi"},
                    True,
                    10.0,
                    10.0,
                )
        finally:
            temporal_workflow.wait_condition = original_wait  # type: ignore[assignment]

        assert wf._completed_errors == {}  # pyright: ignore[reportPrivateUsage]
    finally:
        unregister_temporal_factory(factory.name)
