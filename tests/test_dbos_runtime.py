"""End-to-end tests for DBOSRuntime composing natively with Pydantic AI's DBOSDurability."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest
from dbos import DBOS, DBOSConfig
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.durable_exec.dbos import DBOSDurability
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pydantic_ai_factory import (
    ApprovalRefused,
    DurableCapabilityError,
    Factory,
    FactoryRuntime,
    MemoryStore,
    SQLiteStore,
    StationContext,
    station,
)
from pydantic_ai_factory.runtime import (
    DBOSRuntime,
    has_durability_capability,
    register_dbos_factory,
    unregister_dbos_factory,
)


@pytest.fixture
def dbos_instance(tmp_path: Path) -> Iterator[None]:
    """Spin up an isolated SQLite-backed DBOS instance for each test."""
    DBOS.destroy(destroy_registry=True)
    # Reset our workflow registration cache because destroy_registry clears DBOS's table.
    import pydantic_ai_factory.runtime._dbos as dbos_mod

    dbos_mod._workflows_registered = None  # pyright: ignore[reportPrivateUsage]
    dbos_mod._intake_workflow = None  # pyright: ignore[reportPrivateUsage]
    dbos_mod._ensure_workflows()  # pyright: ignore[reportPrivateUsage]
    config: DBOSConfig = {
        "name": f"test-factory-{tmp_path.name}",
        "system_database_url": f"sqlite:///{tmp_path / 'dbos.sqlite'}",
    }
    DBOS(config=config)
    DBOS.launch()
    try:
        yield
    finally:
        DBOS.destroy(destroy_registry=True)
        dbos_mod._workflows_registered = None  # pyright: ignore[reportPrivateUsage]
        dbos_mod._intake_workflow = None  # pyright: ignore[reportPrivateUsage]


@dataclass
class _UnsupportedCap(AbstractCapability[Any]):
    id: str | None = field(default="unsupported_dbos", kw_only=True)

    def durable_unsupported_reason(self, spec: Any) -> str | None:
        return "cannot replay"


@pytest.mark.anyio
async def test_dbos_runtime_executes_factory_workflow_with_dbos_durability(
    dbos_instance: None,
) -> None:
    writer: Agent[None, str] = Agent("test", name="writer")
    reviewer: Agent[None, str] = Agent("test", name="reviewer")

    @station
    async def draft(ctx: StationContext, prompt: str) -> str:
        return (await ctx.run_agent(writer, prompt)).output

    @station
    async def review(ctx: StationContext, text: str) -> str:
        return (await ctx.run_agent(reviewer, f"review: {text}")).output

    factory = Factory("editorial", [draft, review])
    store = MemoryStore()
    runtime = DBOSRuntime()
    assert isinstance(runtime, FactoryRuntime)

    def write_model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("v1 draft")])

    def review_model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("approved: v1 draft")])

    with (
        writer.override(model=FunctionModel(write_model)),
        reviewer.override(model=FunctionModel(review_model)),
    ):
        run = await factory.run("launch post", store=store, run_id="dbos-1", runtime=runtime)

    assert run.outcome == "passed"
    assert run.output == "approved: v1 draft"
    wf_status = await DBOS.get_workflow_status_async(runtime.workflow_id_for("editorial", "dbos-1"))
    assert wf_status is not None
    assert wf_status.status == "SUCCESS"
    steps = await DBOS.list_workflow_steps_async(runtime.workflow_id_for("editorial", "dbos-1"))
    assert len(steps) >= 2
    assert (await runtime.status("dbos-1", store=store)).output == "approved: v1 draft"


@pytest.mark.anyio
async def test_dbos_runtime_suspends_on_recv_and_wakes_on_send_for_human_approval(
    dbos_instance: None,
) -> None:
    writer: Agent[None, str] = Agent("test", name="writer")

    @station(approval=True)
    async def draft(ctx: StationContext, prompt: str) -> str:
        return (await ctx.run_agent(writer, prompt)).output

    @station
    async def publish(_ctx: StationContext, text: str) -> str:
        return f"published:{text}"

    factory = Factory("pub", [draft, publish])
    store = MemoryStore()
    runtime = DBOSRuntime(answer_timeout_seconds=10.0)

    def write_model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("hello world")])

    with writer.override(model=FunctionModel(write_model)):
        run_id, handle = await runtime.start_durable(
            factory, "announce", store=store, run_id="dbos-wait-1"
        )
        # Wait until the workflow pauses at the human approval checkpoint.
        waiting = None
        for _ in range(200):
            try:
                candidate = await store.get_run(run_id)
                if candidate.outcome == "waiting":
                    waiting = candidate
                    break
            except Exception:
                pass
            await asyncio.sleep(0.01)

        assert waiting is not None
        assert waiting.waiting is not None
        assert waiting.waiting.kind == "approval"

        answer = waiting.approve(by="luke")
        resumed = await runtime.resume(factory, answer, store=store)
        wf_result = await handle.get_result()

    assert wf_result == "dbos-wait-1"
    assert resumed.outcome == "passed"
    assert resumed.output == "published:hello world"


@pytest.mark.anyio
async def test_dbos_runtime_resume_and_cancel_and_pre_attached_durability(
    dbos_instance: None,
) -> None:
    def model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("ready")])

    fn_model = FunctionModel(model)
    # Agent already carrying DBOSDurability must not double-attach.
    durable_agent: Agent[None, str] = Agent(
        fn_model,
        name="durable_agent",
        capabilities=[DBOSDurability(name="pre_attached", models={"fn": fn_model})],
    )
    assert has_durability_capability(durable_agent)

    @station(approval=True)
    async def produce(ctx: StationContext, prompt: str) -> str:
        return (await ctx.run_agent(durable_agent, prompt)).output

    factory = Factory("pre-durable", [produce])
    store = MemoryStore()
    runtime = DBOSRuntime()

    waiting = await runtime.start(factory, "go", store=store, run_id="dbos-2")
    assert waiting.outcome == "waiting"

    # Invalid answer is refused before touching DBOS.
    bad_answer = waiting.approve(by="luke").model_copy(update={"work": None})
    with pytest.raises(ApprovalRefused):
        await runtime.resume(factory, bad_answer, store=store)

    done = await runtime.resume(factory, waiting.approve(by="luke"), store=store)
    assert done.outcome == "passed"
    assert done.output == "ready"


@pytest.mark.anyio
async def test_dbos_runtime_rejects_non_durable_capabilities() -> None:
    unsafe: Agent[None, str] = Agent("test", name="unsafe", capabilities=[_UnsupportedCap()])

    @station
    async def s(ctx: StationContext, prompt: str) -> str:
        return (await ctx.run_agent(unsafe, prompt)).output

    factory = Factory("bad-dbos", [s])
    runtime = DBOSRuntime()

    with pytest.raises(DurableCapabilityError, match="cannot replay"):
        await runtime.start(factory, "hi", store=MemoryStore())


def test_dbos_runtime_recovers_waiting_workflow_across_process_restart(
    tmp_path: Path,
) -> None:
    import pydantic_ai_factory.runtime._dbos as dbos_mod

    dbos_db = tmp_path / "dbos_restart.sqlite"
    runs_db = tmp_path / "runs_restart.sqlite"
    config: DBOSConfig = {
        "name": f"test-factory-restart-{tmp_path.name}",
        "system_database_url": f"sqlite:///{dbos_db}",
    }

    def write_model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("recovered draft")])

    def make_factory() -> Factory:
        writer: Agent[None, str] = Agent(FunctionModel(write_model), name="writer")

        @station(approval=True)
        async def draft(ctx: StationContext, prompt: str) -> str:
            return (await ctx.run_agent(writer, prompt)).output

        @station
        async def publish(_ctx: StationContext, text: str) -> str:
            return f"published:{text}"

        return Factory("restart-pub", [draft, publish])

    async def process_1() -> Any:
        DBOS.destroy(destroy_registry=True)
        dbos_mod._workflows_registered = None  # pyright: ignore[reportPrivateUsage]
        dbos_mod._DBOS_FACTORY_REGISTRY.clear()  # pyright: ignore[reportPrivateUsage]
        dbos_mod._ensure_workflows()  # pyright: ignore[reportPrivateUsage]

        factory_v1 = make_factory()
        store_v1 = SQLiteStore(runs_db)
        register_dbos_factory(factory_v1, store_v1)
        DBOS(config=config)
        DBOS.launch()

        runtime_v1 = DBOSRuntime(answer_timeout_seconds=15.0)
        run_id, _handle_v1 = await runtime_v1.start_durable(
            factory_v1, "announce restart", store=store_v1, run_id="dbos-restart-1"
        )
        waiting = None
        for _ in range(250):
            try:
                candidate = await store_v1.get_run(run_id)
                if candidate.outcome == "waiting":
                    waiting = candidate
                    break
            except Exception:
                pass
            await asyncio.sleep(0.01)
        assert waiting is not None
        assert waiting.waiting is not None
        assert waiting.waiting.kind == "approval"

        # Simulate a hard process crash: destroy DBOS and wipe all in-memory state.
        DBOS.destroy(destroy_registry=True)
        dbos_mod._workflows_registered = None  # pyright: ignore[reportPrivateUsage]
        dbos_mod._intake_workflow = None  # pyright: ignore[reportPrivateUsage]
        dbos_mod._DBOS_FACTORY_REGISTRY.clear()  # pyright: ignore[reportPrivateUsage]
        return waiting

    async def process_2(waiting: Any) -> None:
        # Fresh process: call only public register_dbos_factory before DBOS.launch().
        factory_v2 = make_factory()
        store_v2 = SQLiteStore(runs_db)
        register_dbos_factory(factory_v2, store_v2)
        DBOS(config=config)
        DBOS.launch()

        # Resume using a brand-new DBOSRuntime (no _live_handles from Process 1).
        runtime_v2 = DBOSRuntime(answer_timeout_seconds=15.0)
        resumed = await runtime_v2.resume(factory_v2, waiting.approve(by="luke"), store=store_v2)
        assert resumed.outcome == "passed"
        assert resumed.output == "published:recovered draft"

        wf_status = await DBOS.get_workflow_status_async(
            runtime_v2.workflow_id_for("restart-pub", "dbos-restart-1")
        )
        assert wf_status is not None
        assert wf_status.status == "SUCCESS"

    try:
        waiting_run = asyncio.run(process_1())
        asyncio.run(process_2(waiting_run))
    finally:
        unregister_dbos_factory("restart-pub")
        DBOS.destroy(destroy_registry=True)
        dbos_mod._workflows_registered = None  # pyright: ignore[reportPrivateUsage]
        dbos_mod._intake_workflow = None  # pyright: ignore[reportPrivateUsage]
        dbos_mod._DBOS_FACTORY_REGISTRY.clear()  # pyright: ignore[reportPrivateUsage]


def test_dbos_workflow_input_round_trips_artifact_payload() -> None:
    from pydantic_ai_factory import Artifact, station
    from pydantic_ai_factory.runtime import _dbos as dbos_mod  # pyright: ignore[reportPrivateUsage]

    @station
    async def echo(_ctx: Any, text: str) -> str:
        return text

    factory = Factory("artifact-roundtrip", [echo])
    art: Artifact[str] = Artifact.create("hello artifact")
    envelope = dbos_mod._encode_workflow_input(art)  # pyright: ignore[reportPrivateUsage]
    decoded: Any = dbos_mod._decode_workflow_input(factory, envelope)  # pyright: ignore[reportPrivateUsage]
    assert isinstance(decoded, Artifact)
    assert cast(Artifact[Any], decoded).payload == "hello artifact"
