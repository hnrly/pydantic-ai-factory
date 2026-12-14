"""End-to-end integration tests for TemporalRuntime using Pydantic AI TestModel."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import (
    ApprovalRefused,
    Artifact,
    Checkpoint,
    Criterion,
    Evidence,
    Factory,
    Goal,
    Rework,
    RunConflict,
    Signal,
    SQLiteStore,
    StationContext,
    failed,
    gate,
    passed,
    station,
)
from pydantic_ai_factory.runtime import TemporalRuntime

temporalio_testing = pytest.importorskip("temporalio.testing")
temporalio_worker = pytest.importorskip("temporalio.worker")
pydantic_temporal = pytest.importorskip("pydantic_ai.durable_exec.temporal")

pytestmark = pytest.mark.anyio


class DraftSummary(BaseModel):
    headline: str
    score: int


async def _wait_for_outcome(store: SQLiteStore, run_id: str, outcome: str) -> Any:
    for _ in range(250):
        try:
            saved = await store.get_run(run_id)
            if saved.outcome == outcome:
                return saved
        except Exception:
            pass
        await asyncio.sleep(0.02)
    raise AssertionError(f"run {run_id!r} did not reach outcome {outcome!r} in time")


async def test_temporal_runs_multi_station_factory_with_test_model_tools_and_durability(
    tmp_path: Path,
) -> None:
    from pydantic_ai.durable_exec.temporal import TemporalDurability
    from temporalio.testing import WorkflowEnvironment

    store = SQLiteStore(tmp_path / "runs.db")
    tool_calls: list[str] = []

    drafter = Agent(
        TestModel(custom_output_args={"headline": "Ship 0.4", "score": 8}),
        name="drafter",
        output_type=DraftSummary,
        capabilities=[TemporalDurability(name="drafter")],
    )
    reviewer = Agent(
        TestModel(custom_output_text="approved by reviewer"),
        name="reviewer",
    )

    @drafter.tool_plain
    def fetch_fact(topic: str) -> str:
        tool_calls.append(topic)
        return f"fact:{topic}"

    @station
    async def draft(ctx: StationContext, prompt: str) -> DraftSummary:
        return (await ctx.run_agent(drafter, prompt)).output

    @station
    async def review(ctx: StationContext, summary: DraftSummary) -> str:
        return (await ctx.run_agent(reviewer, summary.headline)).output

    factory = Factory("temporal-testmodel-pipeline", [draft, review])

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=TemporalRuntime.data_converter()
    ) as env:
        runtime = TemporalRuntime(client=env.client)
        async with runtime.worker(agents=[drafter]):
            run = await runtime.start(factory, "release notes", store=store, run_id="tm-pipe-1")

    assert run.outcome == "passed"
    assert run.output == "approved by reviewer"
    assert tool_calls != []


async def test_temporal_rework_checkpoint_pause_resume_and_history_replay_with_test_model(
    tmp_path: Path,
) -> None:
    from pydantic_ai.durable_exec.temporal import (
        AgentPlugin,
        PydanticAIPlugin,
        TemporalDurability,
    )
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, UnsandboxedWorkflowRunner

    from pydantic_ai_factory.runtime import FactoryRunWorkflow

    store = SQLiteStore(tmp_path / "runs.db")
    gate_attempts: list[str] = []

    drafter = Agent(
        TestModel(custom_output_args={"headline": "Launch", "score": 9}),
        name="drafter",
        output_type=DraftSummary,
        capabilities=[TemporalDurability(name="drafter")],
    )
    reviewer = Agent(
        TestModel(custom_output_text="reviewed ok"),
        name="reviewer",
    )

    @gate(version="1")
    def require_second_pass(out: Artifact[DraftSummary], _evidence: Evidence):
        gate_attempts.append(out.payload.headline)
        if len(gate_attempts) < 2:
            return failed("needs a second pass")
        return passed("second pass ok")

    @station(
        gate=require_second_pass,
        approval=Checkpoint(
            when=lambda out, _ev: out.payload.score >= 5,
            approvers=("luke",),
            reason="high score requires sign-off",
        ),
    )
    async def draft(ctx: StationContext, prompt: str) -> DraftSummary:
        return (await ctx.run_agent(drafter, prompt)).output

    @station
    async def review(ctx: StationContext, summary: DraftSummary) -> str:
        return (await ctx.run_agent(reviewer, summary.headline)).output

    factory = Factory(
        "temporal-testmodel-checkpoint",
        [draft, review],
        rework=[Rework(draft, limit=2)],
    )

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=TemporalRuntime.data_converter()
    ) as env:
        runtime = TemporalRuntime(client=env.client)
        async with runtime.worker(agents=[drafter]):
            run_id, handle = await runtime.start_durable(
                factory,
                "ship 0.4",
                store=store,
                run_id="tm-ckpt-1",
            )
            waiting = await _wait_for_outcome(store, run_id, "waiting")
            assert waiting.waiting is not None
            assert "high score requires sign-off" in waiting.waiting.reasons
            assert len(gate_attempts) == 2

            status = await handle.query("status")
            assert status["outcome"] == "waiting"

            done = await runtime.resume(factory, waiting.approve(by="luke"), store=store)
            await handle.result()

            history = await handle.fetch_history()

    assert done.outcome == "passed"
    assert done.output == "reviewed ok"

    # Replay the recorded Temporal workflow history to verify determinism.
    gate_attempts.clear()
    replayer = Replayer(
        workflows=[FactoryRunWorkflow],
        workflow_runner=UnsandboxedWorkflowRunner(),
        plugins=[PydanticAIPlugin(), AgentPlugin(drafter)],
    )
    await replayer.replay_workflow(history)


async def test_temporal_signal_checkpoint_rejection_and_answer_validation_with_test_model(
    tmp_path: Path,
) -> None:
    from temporalio.testing import WorkflowEnvironment

    store = SQLiteStore(tmp_path / "runs.db")
    drafter = Agent(
        TestModel(custom_output_args={"headline": "Risky", "score": 10}),
        name="drafter",
        output_type=DraftSummary,
    )

    @station(
        approval=Checkpoint(
            when=lambda out, _ev: out.payload.score >= 5,
            approvers=("luke",),
            reason="needs luke",
        ),
    )
    async def draft(ctx: StationContext, prompt: str) -> DraftSummary:
        return (await ctx.run_agent(drafter, prompt)).output

    factory = Factory("temporal-testmodel-signal", [draft])

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=TemporalRuntime.data_converter()
    ) as env:
        runtime = TemporalRuntime(client=env.client)
        async with runtime.worker():
            run_id, handle = await runtime.start_durable(
                factory,
                "risky change",
                store=store,
                run_id="tm-sig-1",
            )
            waiting = await _wait_for_outcome(store, run_id, "waiting")

            stale = waiting.approve(by="luke").model_copy(update={"revision": waiting.revision - 1})
            with pytest.raises(RunConflict):
                await runtime.resume(factory, stale, store=store)

            wrong_station = waiting.approve(by="luke").model_copy(update={"station": "other"})
            with pytest.raises(ApprovalRefused):
                await runtime.resume(factory, wrong_station, store=store)

            await runtime.signal_answer(
                factory,
                waiting.reject(by="luke", note="not ready"),
            )
            await handle.result()

    final = await store.get_run("tm-sig-1")
    assert final.outcome == "failed"


async def test_temporal_recovers_in_flight_run_without_re_running_finished_station(
    tmp_path: Path,
) -> None:
    from temporalio.testing import WorkflowEnvironment

    store = SQLiteStore(tmp_path / "runs.db")
    draft_calls: list[str] = []
    review_calls: list[str] = []

    drafter = Agent(
        TestModel(custom_output_args={"headline": "Drafted", "score": 7}),
        name="drafter",
        output_type=DraftSummary,
    )
    reviewer = Agent(
        TestModel(custom_output_text="recovered review"),
        name="reviewer",
    )

    should_crash = True

    @station
    async def draft(ctx: StationContext, prompt: str) -> DraftSummary:
        draft_calls.append(prompt)
        return (await ctx.run_agent(drafter, prompt)).output

    @station
    async def review(ctx: StationContext, summary: DraftSummary) -> str:
        review_calls.append(summary.headline)
        if should_crash:
            raise KeyboardInterrupt("simulated worker crash")
        return (await ctx.run_agent(reviewer, summary.headline)).output

    factory = Factory("temporal-testmodel-recovery", [draft, review])

    with pytest.raises(KeyboardInterrupt):
        await factory.run("seed", store=store, run_id="tm-recover-1")

    in_flight = await store.get_run("tm-recover-1")
    assert in_flight.outcome == "running"
    assert len(draft_calls) == 1

    should_crash = False
    draft_calls.clear()
    review_calls.clear()

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=TemporalRuntime.data_converter()
    ) as env:
        runtime = TemporalRuntime(client=env.client)
        async with runtime.worker():
            recovered = await runtime.start(
                factory,
                "seed",
                store=store,
                run_id="tm-recover-1",
            )

    assert recovered.outcome == "passed"
    assert recovered.output == "recovered review"
    assert draft_calls == []
    assert review_calls == ["Drafted"]


async def test_temporal_goal_verification_with_harness_goal_capability_and_replay(
    tmp_path: Path,
) -> None:
    from pydantic_ai.durable_exec.temporal import (
        AgentPlugin,
        PydanticAIPlugin,
        TemporalDurability,
    )
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, UnsandboxedWorkflowRunner

    from pydantic_ai_factory.runtime import FactoryRunWorkflow

    store = SQLiteStore(tmp_path / "runs.db")
    verify_calls: list[str] = []

    async def check_goal(_ctx: Any, output: Any) -> str | None:
        verify_calls.append(str(output))
        return None if len(verify_calls) >= 2 else "missing audit stamp"

    goal = Goal(
        objective="Produce an audited release summary",
        criteria=[Criterion(id="audit-stamp", description="Contains audit stamp")],
        scope_key="repo:pydantic-ai-factory",
    )

    auditor = Agent(
        TestModel(custom_output_text="audited summary"),
        name="auditor",
        capabilities=[
            goal.as_capability(verify=check_goal),
            TemporalDurability(name="auditor"),
        ],
    )

    @station
    async def audit(ctx: StationContext, incoming: Goal) -> str:
        return (await ctx.run_agent(auditor, incoming.objective)).output

    factory = Factory("temporal-testmodel-goal-verify", [audit])

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=TemporalRuntime.data_converter()
    ) as env:
        runtime = TemporalRuntime(client=env.client)
        async with runtime.worker(agents=[auditor]):
            run_id, handle = await runtime.start_durable(
                factory,
                goal,
                store=store,
                run_id="tm-goal-1",
            )
            await handle.result()
            history = await handle.fetch_history()

    saved = await store.get_run(run_id)
    assert saved.outcome == "passed"
    assert saved.output == "audited summary"
    assert len(verify_calls) == 2

    verify_calls.clear()
    replayer = Replayer(
        workflows=[FactoryRunWorkflow],
        workflow_runner=UnsandboxedWorkflowRunner(),
        plugins=[PydanticAIPlugin(), AgentPlugin(auditor)],
    )
    await replayer.replay_workflow(history)


async def test_temporal_signal_with_start_intake_drives_workflow_level_factory_run(
    tmp_path: Path,
) -> None:
    from pydantic_ai.durable_exec.temporal import TemporalDurability
    from temporalio.testing import WorkflowEnvironment

    from pydantic_ai_factory.runtime import (
        TemporalSignalSink,
        register_temporal_factory,
        register_temporal_intake,
        unregister_temporal_factory,
        unregister_temporal_intake,
    )

    store = SQLiteStore(tmp_path / "runs.db")
    responder = Agent(
        TestModel(custom_output_text="triaged issue"),
        name="responder",
        capabilities=[TemporalDurability(name="responder")],
    )

    @station
    async def respond(ctx: StationContext, goal: Goal) -> str:
        return (await ctx.run_agent(responder, goal.objective)).output

    def accept(signals: Any) -> Goal:
        return Goal(
            objective=f"handle {len(signals)} signal(s)",
            scope_key="repo:acme/app",
        )

    factory = Factory("temporal-testmodel-intake-run", [respond], accept=accept)

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=TemporalRuntime.data_converter()
    ) as env:
        runtime = TemporalRuntime(client=env.client)
        register_temporal_factory(factory, store)
        register_temporal_intake(factory, store, runtime=runtime, start_run=True)
        try:
            sink = TemporalSignalSink(env.client, factory_name=factory.name)
            async with runtime.worker(agents=[responder]):
                receipt = await sink.deliver(
                    Signal({"issue": 42}, source="github"),
                    scope_key="repo:acme/app",
                    idempotency_key="gh-42",
                )
                assert receipt.transport == "temporal_signal"
                intake_handle = env.client.get_workflow_handle(receipt.target_id)
                for _ in range(100):
                    if await intake_handle.query("processed_count") >= 1:
                        break
                    await asyncio.sleep(0.05)
                last = await intake_handle.query("last_decision")
                assert last is not None
                assert last["kind"] == "goal"
                run_handle = env.client.get_workflow_handle(
                    runtime.workflow_id_for(factory.name, last["run_id"])
                )
                await run_handle.result()
                await intake_handle.signal("shutdown")
                await intake_handle.result()
        finally:
            unregister_temporal_intake(factory.name)
            unregister_temporal_factory(factory.name)

    runs = await store.list_runs(factory=factory.name)
    assert len(runs) == 1
    assert runs[0].outcome == "passed"
    assert runs[0].output == "triaged issue"


async def test_temporal_cooperative_cancel_signal_stops_waiting_workflow(
    tmp_path: Path,
) -> None:
    from temporalio.testing import WorkflowEnvironment

    from pydantic_ai_factory.runtime import (
        register_temporal_factory,
        unregister_temporal_factory,
    )

    store = SQLiteStore(tmp_path / "runs.db")
    drafter = Agent(
        TestModel(custom_output_args={"headline": "Hold", "score": 9}),
        name="drafter",
        output_type=DraftSummary,
    )

    @station(approval=Checkpoint(approvers=("luke",), reason="manual gate"))
    async def draft(ctx: StationContext, prompt: str) -> DraftSummary:
        return (await ctx.run_agent(drafter, prompt)).output

    factory = Factory("temporal-testmodel-cancel", [draft])

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=TemporalRuntime.data_converter()
    ) as env:
        runtime = TemporalRuntime(client=env.client)
        register_temporal_factory(factory, store)
        try:
            async with runtime.worker():
                run_id, handle = await runtime.start_durable(
                    factory,
                    "cancel me",
                    store=store,
                    run_id="tm-cancel-1",
                )
                await _wait_for_outcome(store, run_id, "waiting")
                await handle.signal("cancel")
                result = await handle.result()
                assert result["outcome"] == "errored"
        finally:
            unregister_temporal_factory(factory.name)

    saved = await store.get_run("tm-cancel-1")
    assert saved.outcome == "errored"
