"""Temporal durable execution runtime built natively on Pydantic AI's ``TemporalDurability``."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import json
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast

from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic_ai.agent import AbstractAgent
from pydantic_ai.capabilities import AbstractCapability

from ..artifacts import Artifact, ArtifactNotFound, ArtifactRef, decode_artifact, encode_artifact
from ..factory._answer import Answer
from ..factory._dispatch import AlreadyRestarted, Job, JobKind, JobNotFound, JobState
from ..factory._goal import Goal
from ..factory._runner import (
    ApprovalRefused,
    OnStep,
    Run,
    RunOutcome,
    abandon_run,
    recover_factory,
    resume_factory,
    run_factory,
)
from ..factory._store import RunConflict, RunNotFound, Store
from ..stations import AgentCallContext, AgentCapabilityHook, Budget
from ._capabilities import check_durable_capabilities, has_durability_capability
from ._temporal_intake import (
    TemporalSignalSink,
    intake_activities,
    intake_workflows,
)

if TYPE_CHECKING:
    from ..factory import Factory

try:
    from pydantic_ai.durable_exec.temporal import (
        AgentPlugin,
        PydanticAIPlugin,
        TemporalDurability,
    )
    from temporalio import activity, workflow
    from temporalio.client import Client, WorkflowHandle
    from temporalio.contrib.pydantic import pydantic_data_converter
    from temporalio.converter import DataConverter
    from temporalio.worker import UnsandboxedWorkflowRunner, Worker, WorkflowRunner
except ImportError as error:  # pragma: no cover - covered when [temporal] is absent
    raise ImportError(
        "TemporalRuntime requires the [temporal] extra: "
        'install with `pip install "pydantic-ai-factory[temporal]"`'
    ) from error

PayloadT = TypeVar("PayloadT")

_ANSWER_ADAPTER: TypeAdapter[Answer] = TypeAdapter(Answer)


@dataclass
class _FactoryRegistration:
    factory: Factory
    store: Store
    deps: Any = None
    on_step: OnStep | None = None
    budget: Budget | None = None
    capability_hook: AgentCapabilityHook | None = None
    tenant: str | None = None
    tags: tuple[str, ...] = ()
    loop: asyncio.AbstractEventLoop | None = None
    loop_thread_id: int | None = None


_FACTORY_REGISTRY: dict[str, _FactoryRegistration] = {}
_ARTIFACT_CACHE_LIMIT = 256
_STAGED_ARTIFACTS: dict[tuple[str, str], Artifact[Any]] = {}
_LOADED_ARTIFACTS: OrderedDict[tuple[str, str], bytes] = OrderedDict()


def _running_loop_info() -> tuple[asyncio.AbstractEventLoop | None, int | None]:
    try:
        return asyncio.get_running_loop(), threading.get_ident()
    except RuntimeError:
        return None, None


def _cache_loaded_artifact(factory_name: str, digest: str, raw: bytes) -> None:
    key = (factory_name, digest)
    _LOADED_ARTIFACTS[key] = raw
    _LOADED_ARTIFACTS.move_to_end(key)
    while len(_LOADED_ARTIFACTS) > _ARTIFACT_CACHE_LIMIT:
        _LOADED_ARTIFACTS.popitem(last=False)


def _read_artifact_sync(
    reg: _FactoryRegistration, ref: ArtifactRef, payload_type: type[PayloadT]
) -> Artifact[PayloadT]:
    """Read an immutable artifact from ``reg.store`` outside Temporal's workflow event loop.

    Dispatches onto the worker's live asyncio event loop when called from a different thread
    so loop-bound connection pools (such as ``PostgresStore``'s ``asyncpg`` pool) work across
    cold replay without deadlocking Temporal debug mode.
    """
    loop = reg.loop
    if loop is not None and loop.is_running() and reg.loop_thread_id != threading.get_ident():
        return asyncio.run_coroutine_threadsafe(reg.store.get(ref, payload_type), loop).result()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, reg.store.get(ref, payload_type)).result()


def register_temporal_factory(
    factory: Factory,
    store: Store,
    *,
    deps: Any = None,
    on_step: OnStep | None = None,
    budget: Budget | None = None,
    capability_hook: AgentCapabilityHook | None = None,
    tenant: str | None = None,
    tags: Sequence[str] = (),
) -> None:
    """Register ``factory`` and ``store`` on the Temporal worker for :class:`FactoryRunWorkflow`.

    Call this during worker startup so :class:`FactoryRunWorkflow` and its store activities
    resolve factories by ``factory.name`` without process-local caller bindings.
    """
    loop, loop_thread_id = _running_loop_info()
    _FACTORY_REGISTRY[factory.name] = _FactoryRegistration(
        factory=factory,
        store=store,
        deps=deps,
        on_step=on_step,
        budget=budget,
        capability_hook=capability_hook,
        tenant=tenant,
        tags=tuple(tags),
        loop=loop,
        loop_thread_id=loop_thread_id,
    )


def unregister_temporal_factory(factory_name: str) -> None:
    """Remove ``factory_name`` from the worker-side Temporal factory registry."""
    _FACTORY_REGISTRY.pop(factory_name, None)
    for key in [k for k in _STAGED_ARTIFACTS if k[0] == factory_name]:
        _STAGED_ARTIFACTS.pop(key, None)
    for key in [k for k in _LOADED_ARTIFACTS if k[0] == factory_name]:
        _LOADED_ARTIFACTS.pop(key, None)


def _require_registration(factory_name: str) -> _FactoryRegistration:
    reg = _FACTORY_REGISTRY.get(factory_name)
    if reg is None:
        raise LookupError(
            f"factory {factory_name!r} is not registered on this Temporal worker; "
            "call register_temporal_factory(factory, store) at worker startup"
        )
    return reg


def _encode_workflow_input(value: Any) -> dict[str, Any]:
    if isinstance(value, Goal):
        return {"kind": "goal", "json": value.model_dump_json()}
    if isinstance(value, BaseModel):
        return {"kind": "pydantic", "json": value.model_dump_json()}
    return {"kind": "json", "value": value}


def _decode_workflow_input(factory: Factory, envelope: dict[str, Any] | None) -> Any:
    if envelope is None:
        return None
    kind = envelope.get("kind")
    if kind == "goal":
        return Goal.model_validate_json(str(envelope["json"]))
    if kind == "pydantic":
        first_station = factory.stations[0] if factory.stations else None
        if first_station is not None and first_station.input_type is not None:
            return TypeAdapter(first_station.input_type).validate_json(str(envelope["json"]))
        return json.loads(str(envelope["json"]))
    return envelope.get("value")


# ---------------------------------------------------------------------------
# Deterministic Store activities so Store I/O stays outside workflow code and
# Replayer.replay_workflow(history) replays every Store call from history.
# ---------------------------------------------------------------------------


@activity.defn(name="pydantic_ai_factory.temporal.store_put_artifact")
async def _store_put_artifact_activity(factory_name: str, ref_json: str) -> str:
    reg = _require_registration(factory_name)
    loop, loop_thread_id = _running_loop_info()
    if loop is not None:
        reg.loop = loop
        reg.loop_thread_id = loop_thread_id
    ref = ArtifactRef.model_validate_json(ref_json)
    key = (factory_name, ref.digest)
    staged = _STAGED_ARTIFACTS.get(key)
    if staged is not None:
        saved_ref = await reg.store.put(staged)
        _STAGED_ARTIFACTS.pop(key, None)
        _cache_loaded_artifact(factory_name, saved_ref.digest, encode_artifact(staged))
        return saved_ref.model_dump_json()
    if await reg.store.exists(ref):
        return ref.model_dump_json()
    raise ArtifactNotFound(f"artifact {ref.digest} is not staged or persisted in the worker store")


@activity.defn(name="pydantic_ai_factory.temporal.store_get_artifact")
async def _store_get_artifact_activity(factory_name: str, ref_json: str) -> str | None:
    reg = _require_registration(factory_name)
    loop, loop_thread_id = _running_loop_info()
    if loop is not None:
        reg.loop = loop
        reg.loop_thread_id = loop_thread_id
    ref = ArtifactRef.model_validate_json(ref_json)
    try:
        artifact = await reg.store.get(ref, object)
    except ArtifactNotFound:
        return None
    _cache_loaded_artifact(factory_name, ref.digest, encode_artifact(artifact))
    return ref.model_dump_json()


@activity.defn(name="pydantic_ai_factory.temporal.store_exists_artifact")
async def _store_exists_artifact_activity(factory_name: str, ref_json: str) -> bool:
    reg = _require_registration(factory_name)
    ref = ArtifactRef.model_validate_json(ref_json)
    return await reg.store.exists(ref)


@activity.defn(name="pydantic_ai_factory.temporal.store_get_run")
async def _store_get_run_activity(factory_name: str, run_id: str) -> str | None:
    reg = _require_registration(factory_name)
    try:
        run = await reg.store.get_run(run_id)
    except RunNotFound:
        return None
    return run.model_dump_json()


@activity.defn(name="pydantic_ai_factory.temporal.store_put_run")
async def _store_put_run_activity(
    factory_name: str, run_json: str, replaces_json: str | None
) -> str | None:
    reg = _require_registration(factory_name)
    run = Run.model_validate_json(run_json)
    replaces = Run.model_validate_json(replaces_json) if replaces_json is not None else None
    try:
        await reg.store.put_run(run, replaces=replaces)
    except RunConflict as error:
        return str(error)
    return None


@activity.defn(name="pydantic_ai_factory.temporal.store_list_runs")
async def _store_list_runs_activity(factory_name: str, filters_json: str) -> list[str]:
    reg = _require_registration(factory_name)
    filters = cast("dict[str, Any]", json.loads(filters_json))
    updated_after = (
        datetime.fromisoformat(filters["updated_after"])
        if filters.get("updated_after") is not None
        else None
    )
    updated_before = (
        datetime.fromisoformat(filters["updated_before"])
        if filters.get("updated_before") is not None
        else None
    )
    runs = await reg.store.list_runs(
        outcome=filters.get("outcome"),
        factory=filters.get("factory"),
        tenant=filters.get("tenant"),
        tags=filters.get("tags"),
        goal_id=filters.get("goal_id"),
        order=filters.get("order", "newest"),
        limit=int(filters.get("limit", 50)),
        updated_after=updated_after,
        updated_before=updated_before,
        before_run_id=filters.get("before_run_id"),
    )
    return [r.model_dump_json() for r in runs]


def _store_activities() -> list[Any]:
    return [
        _store_put_artifact_activity,
        _store_get_artifact_activity,
        _store_exists_artifact_activity,
        _store_get_run_activity,
        _store_put_run_activity,
        _store_list_runs_activity,
    ]


class _TemporalStoreProxy:
    """Workflow-safe ``Store`` proxy keeping artifact payloads out of Temporal history.

    Run metadata and lightweight :class:`ArtifactRef` handles flow through Temporal
    activities for deterministic replay, while full artifact payloads are read from and
    written to the worker's registered :class:`ArtifactStore` directly so large payloads
    never bloat Temporal workflow event history.
    """

    def __init__(self, factory_name: str, timeout: timedelta) -> None:
        self._factory_name = factory_name
        self._timeout = timeout

    async def put(self, artifact: Artifact[Any]) -> ArtifactRef:
        ref = artifact.ref
        key = (self._factory_name, ref.digest)
        staged = not workflow.unsafe.is_replaying()
        if staged:
            _STAGED_ARTIFACTS[key] = artifact
        try:
            ref_json: str = await workflow.execute_local_activity(
                _store_put_artifact_activity,
                args=[self._factory_name, ref.model_dump_json()],
                start_to_close_timeout=self._timeout,
            )
        finally:
            if staged:
                _STAGED_ARTIFACTS.pop(key, None)
        return ArtifactRef.model_validate_json(ref_json)

    async def get(self, ref: ArtifactRef, payload_type: type[PayloadT]) -> Artifact[PayloadT]:
        found_ref_json: str | None = await workflow.execute_local_activity(
            _store_get_artifact_activity,
            args=[self._factory_name, ref.model_dump_json()],
            start_to_close_timeout=self._timeout,
        )
        if found_ref_json is None:
            raise ArtifactNotFound(f"no artifact stored for {ref.digest}")
        found_ref = ArtifactRef.model_validate_json(found_ref_json)
        raw = _LOADED_ARTIFACTS.get((self._factory_name, found_ref.digest))
        if raw is not None:
            return decode_artifact(found_ref, raw, payload_type)
        reg = _require_registration(self._factory_name)
        with workflow.unsafe.sandbox_unrestricted():
            artifact = _read_artifact_sync(reg, found_ref, payload_type)
        _cache_loaded_artifact(self._factory_name, found_ref.digest, encode_artifact(artifact))
        return artifact

    async def exists(self, ref: ArtifactRef) -> bool:
        return bool(
            await workflow.execute_activity(
                _store_exists_artifact_activity,
                args=[self._factory_name, ref.model_dump_json()],
                start_to_close_timeout=self._timeout,
            )
        )

    async def get_run(self, run_id: str) -> Run:
        raw: str | None = await workflow.execute_activity(
            _store_get_run_activity,
            args=[self._factory_name, run_id],
            start_to_close_timeout=self._timeout,
        )
        if raw is None:
            raise RunNotFound(f"no run stored for {run_id!r}")
        return Run.model_validate_json(raw)

    async def put_run(self, run: Run, *, replaces: Run | None) -> None:
        conflict: str | None = await workflow.execute_activity(
            _store_put_run_activity,
            args=[
                self._factory_name,
                run.model_dump_json(),
                replaces.model_dump_json() if replaces is not None else None,
            ],
            start_to_close_timeout=self._timeout,
        )
        if conflict is not None:
            raise RunConflict(conflict)

    async def list_runs(
        self,
        *,
        outcome: RunOutcome | Sequence[RunOutcome] | None = None,
        factory: str | None = None,
        tenant: str | None = None,
        tags: Sequence[str] | None = None,
        goal_id: str | None = None,
        order: Literal["newest", "oldest"] = "newest",
        limit: int = 50,
        updated_after: datetime | None = None,
        updated_before: datetime | None = None,
        before_run_id: str | None = None,
    ) -> list[Run]:
        filters = {
            "outcome": list(outcome) if isinstance(outcome, (list, tuple)) else outcome,
            "factory": factory,
            "tenant": tenant,
            "tags": list(tags) if tags is not None else None,
            "goal_id": goal_id,
            "order": order,
            "limit": limit,
            "updated_after": updated_after.isoformat() if updated_after is not None else None,
            "updated_before": updated_before.isoformat() if updated_before is not None else None,
            "before_run_id": before_run_id,
        }
        raw_runs: list[str] = await workflow.execute_activity(
            _store_list_runs_activity,
            args=[self._factory_name, json.dumps(filters)],
            start_to_close_timeout=self._timeout,
        )
        return [Run.model_validate_json(item) for item in raw_runs]


@workflow.defn(name="pydantic_ai_factory.run")
class FactoryRunWorkflow:
    """Workflow-level Temporal execution for one factory run.

    Executes ``run_factory`` / ``recover_factory`` / ``resume_factory`` directly inside
    workflow code so agents carrying Pydantic AI's :class:`TemporalDurability` dispatch
    each model request and tool call as its own Temporal Activity (enabling native
    ``Goal.as_capability(verify=...)`` durability and deterministic replay). All ``Store``
    I/O is routed through Temporal activities via :class:`_TemporalStoreProxy`, human
    ``Waiting`` / ``Answer`` pauses suspend on Temporal signals (``answer``) or synchronous
    updates (``submit_answer``), and live state is queryable via ``status``.
    """

    def __init__(self) -> None:
        self._run_id: str = ""
        self._outcome: str = "running"
        self._station: str | None = None
        self._pending_answers: list[tuple[str, int]] = []
        self._next_seq: int = 0
        self._completed_results: dict[int, dict[str, str | None]] = {}
        self._completed_errors: dict[int, str] = {}
        self._cancelled: bool = False

    @workflow.signal(name="answer")
    def deliver_answer(self, answer_json: str) -> None:
        seq = self._next_seq
        self._next_seq += 1
        self._pending_answers.append((answer_json, seq))

    @workflow.signal(name="cancel")
    def cancel_run(self) -> None:
        self._cancelled = True

    @workflow.update(name="submit_answer")
    async def submit_answer(self, answer_json: str) -> dict[str, str | None]:
        seq = self._next_seq
        self._next_seq += 1
        self._pending_answers.append((answer_json, seq))
        await workflow.wait_condition(
            lambda: seq in self._completed_results or seq in self._completed_errors
        )
        if seq in self._completed_errors:
            raise RuntimeError(self._completed_errors.pop(seq))
        return self._completed_results.pop(seq)

    @workflow.query(name="status")
    def query_status(self) -> dict[str, str | None]:
        return {
            "run_id": self._run_id,
            "outcome": self._outcome,
            "station": self._station,
        }

    async def _run_initial(
        self,
        reg: _FactoryRegistration,
        proxy_store: Store,
        run_id: str,
        input_envelope: dict[str, Any] | None,
        tenant: str | None,
        tags: Sequence[str],
    ) -> Run:
        existing: Run | None = None
        with contextlib.suppress(RunNotFound):
            existing = await proxy_store.get_run(run_id)
        if existing is not None:
            if existing.outcome != "running":
                return existing
            return await recover_factory(
                reg.factory,
                run_id,
                store=proxy_store,
                deps=reg.deps,
                on_step=reg.on_step,
                budget=reg.budget,
                capability_hook=reg.capability_hook,
            )
        decoded_input = _decode_workflow_input(reg.factory, input_envelope)
        return await run_factory(
            reg.factory,
            decoded_input,
            store=proxy_store,
            deps=reg.deps,
            run_id=run_id,
            on_step=reg.on_step,
            budget=reg.budget,
            capability_hook=reg.capability_hook,
            tenant=tenant if tenant is not None else reg.tenant,
            tags=tuple(tags) if tags else reg.tags,
        )

    async def _run_resume(
        self,
        reg: _FactoryRegistration,
        proxy_store: Store,
        answer_json: str,
    ) -> Run:
        answer = _ANSWER_ADAPTER.validate_json(answer_json)
        existing: Run | None = None
        with contextlib.suppress(RunNotFound):
            existing = await proxy_store.get_run(answer.run_id)
        if existing is not None and answer in existing.answers:
            if existing.outcome != "running":
                return existing
            return await recover_factory(
                reg.factory,
                answer.run_id,
                store=proxy_store,
                deps=reg.deps,
                on_step=reg.on_step,
                budget=reg.budget,
                capability_hook=reg.capability_hook,
            )
        return await resume_factory(
            reg.factory,
            answer,
            store=proxy_store,
            deps=reg.deps,
            on_step=reg.on_step,
            budget=reg.budget,
            capability_hook=reg.capability_hook,
        )

    @workflow.run
    async def run(
        self,
        factory_name: str,
        run_id: str,
        input_envelope: dict[str, Any] | None,
        wait_for_answers: bool,
        activity_timeout_seconds: float,
        answer_timeout_seconds: float,
        initial_answer_json: str | None = None,
        tenant: str | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, str | None]:
        self._run_id = run_id
        reg = _require_registration(factory_name)
        act_timeout = timedelta(seconds=activity_timeout_seconds)
        proxy_store = _TemporalStoreProxy(factory_name, act_timeout)

        if initial_answer_json is not None:
            run_record = await self._run_resume(reg, proxy_store, initial_answer_json)
        else:
            run_record = await self._run_initial(
                reg, proxy_store, run_id, input_envelope, tenant, tags or ()
            )
        self._outcome = str(run_record.outcome)
        self._station = run_record.station

        while wait_for_answers and self._outcome == "waiting":
            try:
                await workflow.wait_condition(
                    lambda: bool(self._pending_answers) or self._cancelled,
                    timeout=timedelta(seconds=answer_timeout_seconds),
                )
            except TimeoutError:
                break
            if self._cancelled:
                cancelled_run = run_record.model_copy(
                    update={
                        "outcome": "errored",
                        "station": None,
                        "waiting": None,
                        "revision": run_record.revision + 1,
                    }
                )
                await proxy_store.put_run(cancelled_run, replaces=run_record)
                self._outcome = "errored"
                self._station = None
                break
            answer_json, seq = self._pending_answers.pop(0)
            try:
                run_record = await self._run_resume(reg, proxy_store, answer_json)
            except (ApprovalRefused, RunConflict, ValidationError, ValueError) as error:
                self._completed_errors[seq] = str(error)
                continue
            self._outcome = str(run_record.outcome)
            self._station = run_record.station
            self._completed_results[seq] = {
                "run_id": run_record.run_id,
                "outcome": self._outcome,
                "station": self._station,
            }

        return {
            "run_id": self._run_id,
            "outcome": self._outcome,
            "station": self._station,
        }


@dataclass
class TemporalRuntime:
    """Durable :class:`FactoryRuntime` backed by Temporal and Pydantic AI's ``TemporalDurability``.

    Each factory run maps to one :class:`FactoryRunWorkflow` execution with deterministic
    workflow ID ``f"{workflow_prefix}:{factory.name}:{run_id}"``. ``run_factory`` executes
    at workflow level so agents carrying ``TemporalDurability`` run each model request and
    tool call as its own Temporal Activity via ``PydanticAIPlugin`` and ``AgentPlugin``,
    while ``Store`` reads/writes execute through deterministic Temporal activities.
    """

    client: Client
    task_queue: str = "pydantic-ai-factory"
    workflow_prefix: str = "factory"
    activity_timeout: timedelta = field(default_factory=lambda: timedelta(minutes=10))
    answer_timeout: timedelta = field(default_factory=lambda: timedelta(days=7))
    durability_factory: Callable[[AgentCallContext], AbstractCapability[Any]] | None = None
    _live_handles: dict[str, Any] = field(default_factory=lambda: {}, init=False, repr=False)

    def workflow_id_for(self, factory_name: str, run_id: str) -> str:
        """Deterministic Temporal workflow ID for a factory run."""
        return f"{self.workflow_prefix}:{factory_name}:{run_id}"

    @staticmethod
    def data_converter() -> DataConverter:
        """Return the Pydantic-aware Temporal ``DataConverter`` used by ``PydanticAIPlugin``."""
        return pydantic_data_converter

    @staticmethod
    def worker_plugins(*agents: AbstractAgent[Any, Any]) -> list[Any]:
        """Build Pydantic AI Temporal worker plugins for agents carrying ``TemporalDurability``.

        Always includes :class:`PydanticAIPlugin`, plus an :class:`AgentPlugin` for each
        agent that carries a :class:`TemporalDurability` capability.
        """
        plugins: list[Any] = [PydanticAIPlugin()]
        for agent in agents:
            if has_durability_capability(agent):
                plugins.append(AgentPlugin(agent))
        return plugins

    def worker(
        self,
        *,
        agents: Sequence[AbstractAgent[Any, Any]] = (),
        task_queue: str | None = None,
        workflow_runner: WorkflowRunner | None = None,
    ) -> Worker:
        """Create a Temporal :class:`Worker` registered with factory workflows and activities.

        ``workflow_runner`` defaults to :class:`UnsandboxedWorkflowRunner` for compatibility
        with Pydantic AI's ``TemporalDurability`` and local worker stores; pass a configured
        :class:`SandboxedWorkflowRunner` to enable Temporal's workflow sandbox.
        """
        loop, loop_thread_id = _running_loop_info()
        if loop is not None:
            for reg in _FACTORY_REGISTRY.values():
                reg.loop = loop
                reg.loop_thread_id = loop_thread_id
        plugins = self.worker_plugins(*agents)
        return Worker(
            self.client,
            task_queue=task_queue or self.task_queue,
            workflows=[FactoryRunWorkflow, *intake_workflows()],
            activities=[*_store_activities(), *intake_activities()],
            workflow_runner=workflow_runner or UnsandboxedWorkflowRunner(),
            plugins=plugins,
        )

    def signal_sink(
        self,
        factory_name: str,
        *,
        task_queue: str | None = None,
    ) -> TemporalSignalSink:
        """Return a :class:`TemporalSignalSink` targeting ``factory_name`` on this runtime."""
        return TemporalSignalSink(
            self.client,
            factory_name=factory_name,
            task_queue=task_queue or self.task_queue,
        )

    def _capability_hook(self) -> AgentCapabilityHook | None:
        if self.durability_factory is None:
            return None
        factory_fn = self.durability_factory

        def _hook(call: AgentCallContext) -> tuple[AbstractCapability[Any], ...]:
            if has_durability_capability(call.agent):
                return ()
            return (factory_fn(call),)

        return _hook

    def _ensure_registered(
        self,
        factory: Factory,
        store: Store,
        *,
        deps: Any = None,
        on_step: OnStep | None = None,
        budget: Budget | None = None,
        tenant: str | None = None,
        tags: Sequence[str] = (),
    ) -> None:
        register_temporal_factory(
            factory,
            store,
            deps=deps,
            on_step=on_step,
            budget=budget,
            capability_hook=self._capability_hook(),
            tenant=tenant,
            tags=tags,
        )

    async def start(
        self,
        factory: Factory,
        input: Any,
        *,
        store: Store,
        deps: Any = None,
        run_id: str | None = None,
        on_step: OnStep | None = None,
        budget: Budget | None = None,
        tenant: str | None = None,
        tags: Sequence[str] = (),
    ) -> Run:
        """Execute ``factory`` inside :class:`FactoryRunWorkflow` and return the :class:`Run`."""
        check_durable_capabilities(factory, spec=TemporalDurability.engine_spec)
        actual_run_id = run_id if run_id is not None else uuid.uuid4().hex
        self._ensure_registered(
            factory,
            store,
            deps=deps,
            on_step=on_step,
            budget=budget,
            tenant=tenant,
            tags=tags,
        )
        wf_id = self.workflow_id_for(factory.name, actual_run_id)
        await self.client.execute_workflow(
            FactoryRunWorkflow.run,
            args=[
                factory.name,
                actual_run_id,
                _encode_workflow_input(input),
                False,
                self.activity_timeout.total_seconds(),
                self.answer_timeout.total_seconds(),
                None,
                tenant,
                list(tags),
            ],
            id=wf_id,
            task_queue=self.task_queue,
        )
        return await store.get_run(actual_run_id)

    async def start_durable(
        self,
        factory: Factory,
        input: Any,
        *,
        store: Store,
        deps: Any = None,
        run_id: str | None = None,
        on_step: OnStep | None = None,
        budget: Budget | None = None,
        tenant: str | None = None,
        tags: Sequence[str] = (),
    ) -> tuple[str, WorkflowHandle[Any, dict[str, str | None]]]:
        """Start a long-lived :class:`FactoryRunWorkflow` that suspends on ``Waiting``."""
        check_durable_capabilities(factory, spec=TemporalDurability.engine_spec)
        actual_run_id = run_id if run_id is not None else uuid.uuid4().hex
        self._ensure_registered(
            factory,
            store,
            deps=deps,
            on_step=on_step,
            budget=budget,
            tenant=tenant,
            tags=tags,
        )
        wf_id = self.workflow_id_for(factory.name, actual_run_id)
        handle = await self.client.start_workflow(
            FactoryRunWorkflow.run,
            args=[
                factory.name,
                actual_run_id,
                _encode_workflow_input(input),
                True,
                self.activity_timeout.total_seconds(),
                self.answer_timeout.total_seconds(),
                None,
                tenant,
                list(tags),
            ],
            id=wf_id,
            task_queue=self.task_queue,
        )
        self._live_handles[actual_run_id] = handle
        return actual_run_id, handle

    async def signal_answer(self, factory: Factory, answer: Answer) -> None:
        """Send an ``Answer`` to a waiting Temporal workflow via its ``answer`` signal."""
        wf_id = self.workflow_id_for(factory.name, answer.run_id)
        handle = self._live_handles.get(answer.run_id) or self.client.get_workflow_handle(wf_id)
        await handle.signal("answer", answer.model_dump_json())

    async def resume(
        self,
        factory: Factory,
        answer: Answer,
        *,
        store: Store,
        deps: Any = None,
        on_step: OnStep | None = None,
        budget: Budget | None = None,
    ) -> Run:
        """Deliver ``answer`` via Temporal Update (if live) or a resume workflow."""
        check_durable_capabilities(factory, spec=TemporalDurability.engine_spec)
        saved = await store.get_run(answer.run_id)
        if problem := factory.check(saved, answer):
            if problem.stale:
                raise RunConflict(problem.reason)
            raise ApprovalRefused(problem.reason)

        answer_json = answer.model_dump_json()
        handle = self._live_handles.get(answer.run_id)
        if handle is not None:
            summary: dict[str, str | None] = await handle.execute_update(
                "submit_answer", answer_json
            )
            if summary.get("outcome") != "waiting":
                await handle.result()
                self._live_handles.pop(answer.run_id, None)
            return await store.get_run(answer.run_id)

        self._ensure_registered(
            factory,
            store,
            deps=deps,
            on_step=on_step,
            budget=budget,
        )
        resume_wf_id = (
            f"{self.workflow_id_for(factory.name, answer.run_id)}:resume:{uuid.uuid4().hex[:8]}"
        )
        await self.client.execute_workflow(
            FactoryRunWorkflow.run,
            args=[
                factory.name,
                answer.run_id,
                None,
                False,
                self.activity_timeout.total_seconds(),
                self.answer_timeout.total_seconds(),
                answer_json,
                None,
                [],
            ],
            id=resume_wf_id,
            task_queue=self.task_queue,
        )
        return await store.get_run(answer.run_id)

    async def status(self, run_id: str, *, store: Store) -> Run:
        """Read the current :class:`Run` record from ``store``."""
        return await store.get_run(run_id)

    async def cancel(
        self,
        factory: Factory,
        run_id: str,
        *,
        store: Store,
        by: str,
        reason: str | None = None,
    ) -> Run:
        """Cancel the Temporal workflow for ``run_id`` and record the run as abandoned."""
        wf_id = self.workflow_id_for(factory.name, run_id)
        handle = self._live_handles.pop(run_id, None) or self.client.get_workflow_handle(wf_id)
        with contextlib.suppress(Exception):
            await handle.cancel()
        run = await store.get_run(run_id)
        if run.outcome == "running":
            return await abandon_run(
                factory,
                run,
                store=store,
                reason=reason or "cancelled",
                by=by,
            )
        if run.outcome == "waiting":
            return await resume_factory(
                factory,
                run.reject(by=by, note=reason or "cancelled"),
                store=store,
            )
        return run

    def as_dispatcher(
        self,
        factory: Factory,
        *,
        store: Store,
        deps: Any = None,
        on_step: OnStep | None = None,
        budget: Budget | None = None,
    ) -> _TemporalDispatcher:
        """Return a :class:`Dispatcher` backed by this Temporal runtime for ``board_app``."""
        return _TemporalDispatcher(
            runtime=self,
            factory=factory,
            store=store,
            deps=deps,
            on_step=on_step,
            budget=budget,
        )


@dataclass
class _TemporalDispatcher:
    """Thin :class:`Dispatcher` adapter launching Temporal workflows for ``board_app``."""

    runtime: TemporalRuntime
    factory: Factory
    store: Store
    deps: Any = None
    on_step: OnStep | None = None
    budget: Budget | None = None
    _jobs: dict[str, Job] = field(default_factory=lambda: {}, init=False, repr=False)

    async def start(
        self,
        goal: Goal,
        *,
        by: str,
        restart_of: str | None = None,
    ) -> Job:
        now = datetime.now(UTC)
        if restart_of is not None:
            for existing in self._jobs.values():
                if existing.restart_of == restart_of:
                    raise AlreadyRestarted(f"run {restart_of!r} was already restarted")
            for jid, existing in list(self._jobs.items()):
                if existing.run_id == restart_of and existing.state in ("queued", "claimed"):
                    self._jobs[jid] = existing.model_copy(
                        update={
                            "state": "failed",
                            "error": "Started again",
                            "updated_at": now,
                            "claimed_until": None,
                        }
                    )
        run_id = uuid.uuid4().hex
        job_id = uuid.uuid4().hex
        await self.runtime.start_durable(
            self.factory,
            goal,
            store=self.store,
            deps=self.deps,
            run_id=run_id,
            on_step=self.on_step,
            budget=self.budget,
        )
        job = Job(
            job_id=job_id,
            run_id=run_id,
            kind="start",
            state="claimed",
            by=by,
            goal=goal,
            restart_of=restart_of,
            created_at=now,
            updated_at=now,
            claimed_until=now + self.runtime.answer_timeout,
        )
        self._jobs[job_id] = job
        return job

    async def answer(self, answer: Answer) -> Job:
        now = datetime.now(UTC)
        job_id = uuid.uuid4().hex
        try:
            await self.runtime.resume(
                self.factory,
                answer,
                store=self.store,
                deps=self.deps,
                on_step=self.on_step,
                budget=self.budget,
            )
            job = Job(
                job_id=job_id,
                run_id=answer.run_id,
                kind="answer",
                state="done",
                by=answer.by,
                answer=answer,
                created_at=now,
                updated_at=now,
            )
        except (ApprovalRefused, RunConflict) as error:
            job = Job(
                job_id=job_id,
                run_id=answer.run_id,
                kind="answer",
                state="failed",
                by=answer.by,
                answer=answer,
                refused=True,
                error=str(error),
                created_at=now,
                updated_at=now,
            )
        self._jobs[job_id] = job
        return job

    async def job(self, job_id: str) -> Job:
        if job_id not in self._jobs:
            raise JobNotFound(f"no job {job_id!r}")
        current = self._jobs[job_id]
        if current.kind == "start" and current.state in ("queued", "claimed"):
            with contextlib.suppress(RunNotFound):
                run = await self.store.get_run(current.run_id)
                now = datetime.now(UTC)
                if run.outcome in ("passed", "failed", "waiting"):
                    current = current.model_copy(
                        update={
                            "state": "done",
                            "updated_at": now,
                            "claimed_until": None,
                        }
                    )
                    self._jobs[job_id] = current
                elif run.outcome == "errored":
                    current = current.model_copy(
                        update={
                            "state": "failed",
                            "error": f"run {run.run_id!r} errored",
                            "updated_at": now,
                            "claimed_until": None,
                        }
                    )
                    self._jobs[job_id] = current
        return current

    async def list_jobs(
        self,
        *,
        kind: JobKind | None = None,
        state: JobState | Sequence[JobState] | None = None,
        updated_after: datetime | None = None,
        updated_before: datetime | None = None,
        latest_per_run: bool = False,
        restart_of: str | Sequence[str] | None = None,
        run_id: str | Sequence[str] | None = None,
        limit: int = 100,
    ) -> list[Job]:
        if limit < 1 or limit > 1000:
            raise ValueError(f"limit must be between 1 and 1000, got {limit}")
        items = [await self.job(jid) for jid in list(self._jobs)]
        if latest_per_run:
            by_run: dict[str, Job] = {}
            for item in sorted(items, key=lambda j: j.created_at):
                if not item.refused:
                    by_run[item.run_id] = item
            items = list(by_run.values())
        if kind is not None:
            items = [j for j in items if j.kind == kind]
        if state is not None:
            allowed = {state} if isinstance(state, str) else set(state)
            items = [j for j in items if j.state in allowed]
        if updated_after is not None:
            items = [j for j in items if j.updated_at >= updated_after]
        if updated_before is not None:
            items = [j for j in items if j.updated_at <= updated_before]
        if restart_of is not None:
            targets = {restart_of} if isinstance(restart_of, str) else set(restart_of)
            items = [j for j in items if j.restart_of in targets]
        if run_id is not None:
            rids = {run_id} if isinstance(run_id, str) else set(run_id)
            items = [j for j in items if j.run_id in rids]
        items.sort(key=lambda j: j.updated_at, reverse=True)
        return items[:limit]
