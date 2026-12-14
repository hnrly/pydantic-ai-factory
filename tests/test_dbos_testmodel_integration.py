"""End-to-end integration tests for DBOSRuntime using Pydantic AI TestModel."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import (
    Artifact,
    Checkpoint,
    Evidence,
    Factory,
    Rework,
    SQLiteStore,
    StationContext,
    failed,
    gate,
    passed,
    station,
)
from pydantic_ai_factory.runtime import DBOSRuntime

dbos_pkg = pytest.importorskip("dbos")
pydantic_dbos = pytest.importorskip("pydantic_ai.durable_exec.dbos")

pytestmark = pytest.mark.anyio


class DraftSummary(BaseModel):
    headline: str
    score: int


@pytest.fixture
def dbos_instance(tmp_path: Path):
    """Launch a fresh DBOS instance backed by a per-test SQLite system DB."""
    from dbos import DBOS, DBOSConfig

    import pydantic_ai_factory.runtime._dbos as dbos_mod

    DBOS.destroy(destroy_registry=True)
    dbos_mod._workflows_registered = None  # pyright: ignore[reportPrivateUsage]
    dbos_mod._ensure_workflows()  # pyright: ignore[reportPrivateUsage]

    config: DBOSConfig = {
        "name": "test-factory-dbos-testmodel",
        "system_database_url": f"sqlite:///{tmp_path / 'dbos_system.sqlite'}",
    }
    DBOS(config=config)
    DBOS.launch()
    try:
        yield DBOS
    finally:
        DBOS.destroy(destroy_registry=True)
        dbos_mod._workflows_registered = None  # pyright: ignore[reportPrivateUsage]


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


async def test_dbos_runs_multi_station_factory_with_test_model_tools_and_structured_output(
    dbos_instance: Any,
    tmp_path: Path,
) -> None:
    store = SQLiteStore(tmp_path / "runs.db")
    tool_calls: list[str] = []

    drafter = Agent("test", name="drafter", output_type=DraftSummary)
    reviewer = Agent("test", name="reviewer")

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

    factory = Factory("dbos-testmodel-pipeline", [draft, review])
    runtime = DBOSRuntime()

    with (
        drafter.override(model=TestModel(custom_output_args={"headline": "Ship 0.4", "score": 8})),
        reviewer.override(model=TestModel(custom_output_text="approved by reviewer")),
    ):
        run = await runtime.start(factory, "release notes", store=store, run_id="db-tm-1")

    assert run.outcome == "passed"
    assert run.output == "approved by reviewer"
    assert tool_calls != []

    wf_id = runtime.workflow_id_for("dbos-testmodel-pipeline", "db-tm-1")
    status = await dbos_instance.get_workflow_status_async(wf_id)
    assert status is not None
    assert status.status == "SUCCESS"

    steps = await dbos_instance.list_workflow_steps_async(wf_id)
    step_names = [step["function_name"] for step in steps]
    assert "draft.drafter__model.request" in step_names
    assert "review.reviewer__model.request" in step_names


async def test_dbos_rework_and_checkpoint_pause_resume_with_test_model(
    dbos_instance: Any,
    tmp_path: Path,
) -> None:
    store = SQLiteStore(tmp_path / "runs.db")
    gate_attempts: list[str] = []

    drafter = Agent("test", name="drafter", output_type=DraftSummary)
    reviewer = Agent("test", name="reviewer")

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
        "dbos-testmodel-checkpoint",
        [draft, review],
        rework=[Rework(draft, limit=2)],
    )
    runtime = DBOSRuntime(answer_timeout_seconds=10.0)

    with (
        drafter.override(model=TestModel(custom_output_args={"headline": "Launch", "score": 9})),
        reviewer.override(model=TestModel(custom_output_text="finalised")),
    ):
        run_id, handle = await runtime.start_durable(
            factory,
            "ship 0.4",
            store=store,
            run_id="db-tm-ckpt",
        )
        waiting = await _wait_for_outcome(store, run_id, "waiting")
        assert waiting.waiting is not None
        assert "high score requires sign-off" in waiting.waiting.reasons
        assert len(gate_attempts) == 2

        done = await runtime.resume(factory, waiting.approve(by="luke"), store=store)
        await handle.get_result()

    assert done.outcome == "passed"
    assert done.output == "finalised"

    wf_id = runtime.workflow_id_for("dbos-testmodel-checkpoint", "db-tm-ckpt")
    steps = await dbos_instance.list_workflow_steps_async(wf_id)
    step_names = [step["function_name"] for step in steps]
    assert "DBOS.recv" in step_names
    assert "draft.drafter__model.request" in step_names
    assert "review.reviewer__model.request" in step_names


async def test_dbos_recovers_in_flight_run_on_workflow_replay_without_re_running_finished_station(
    dbos_instance: Any,
    tmp_path: Path,
) -> None:
    store = SQLiteStore(tmp_path / "runs.db")
    draft_calls: list[str] = []
    review_calls: list[str] = []

    drafter = Agent("test", name="drafter", output_type=DraftSummary)
    reviewer = Agent("test", name="reviewer")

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

    factory = Factory("dbos-testmodel-recovery", [draft, review])
    runtime = DBOSRuntime()

    # Simulate a hard process interruption after station 1 persisted its artifact
    # to the store, leaving the run in "running" state before station 2 finished.
    with (
        drafter.override(model=TestModel(custom_output_args={"headline": "Drafted", "score": 7})),
        reviewer.override(model=TestModel(custom_output_text="recovered review")),
    ):
        with pytest.raises(KeyboardInterrupt):
            await factory.run("seed", store=store, run_id="db-tm-recover")

        in_flight = await store.get_run("db-tm-recover")
        assert in_flight.outcome == "running"
        assert len(draft_calls) == 1

        should_crash = False
        draft_calls.clear()
        review_calls.clear()

        recovered = await runtime.start(factory, "seed", store=store, run_id="db-tm-recover")

    assert recovered.outcome == "passed"
    assert recovered.output == "recovered review"
    assert draft_calls == []
    assert review_calls == ["Drafted"]


async def test_dbos_works_with_preattached_dbos_durability_and_test_model(
    dbos_instance: Any,
    tmp_path: Path,
) -> None:
    from pydantic_ai.durable_exec.dbos import DBOSDurability

    store = SQLiteStore(tmp_path / "runs.db")
    drafter = Agent(
        TestModel(custom_output_args={"headline": "Durable", "score": 6}),
        name="custom-drafter",
        output_type=DraftSummary,
        capabilities=[DBOSDurability(name="custom-drafter")],
    )

    @station
    async def draft(ctx: StationContext, prompt: str) -> DraftSummary:
        return (await ctx.run_agent(drafter, prompt)).output

    factory = Factory("dbos-testmodel-preattached", [draft])
    runtime = DBOSRuntime()

    run = await runtime.start(factory, "hello", store=store, run_id="db-tm-pre")
    assert run.outcome == "passed"
    assert DraftSummary.model_validate(run.output) == DraftSummary(headline="Durable", score=6)

    wf_id = runtime.workflow_id_for("dbos-testmodel-preattached", "db-tm-pre")
    steps = await dbos_instance.list_workflow_steps_async(wf_id)
    step_names = [step["function_name"] for step in steps]
    assert "custom-drafter__model.request" in step_names
