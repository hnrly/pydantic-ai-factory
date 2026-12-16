"""DBOS durable execution runtime built natively on Pydantic AI's ``DBOSDurability``."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from pydantic import BaseModel, TypeAdapter
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.durable_exec import DurabilityEngineSpec
from pydantic_ai.models import Model

from ..artifacts import Artifact, ArtifactRef
from ..factory._answer import Answer
from ..factory._dispatch import AlreadyRestarted, Job, JobKind, JobNotFound, JobState
from ..factory._goal import Declined, Goal, Signal
from ..factory._runner import (
    ApprovalRefused,
    OnStep,
    Run,
    abandon_run,
    recover_factory,
    resume_factory,
    run_factory,
)
from ..factory._signal_sink import SignalReceipt
from ..factory._store import RunConflict, RunNotFound, Store
from ..stations import AgentCallContext, AgentCapabilityHook, Budget
from ._capabilities import check_durable_capabilities, has_durability_capability

if TYPE_CHECKING:
    from dbos import WorkflowHandleAsync

    from ..factory import Factory

_ANSWER_TOPIC = "pydantic_ai_factory.answer"
_ANSWER_ADAPTER: TypeAdapter[Answer] = TypeAdapter(Answer)


def _dbos_engine_spec() -> DurabilityEngineSpec | None:
    try:
        from pydantic_ai.durable_exec.dbos import DBOSDurability
    except ImportError:
        return None
    return DBOSDurability.engine_spec


def _import_dbos() -> tuple[Any, Any, Any]:
    """Import ``DBOS``, ``SetWorkflowID``, and ``DBOSDurability`` lazily."""
    try:
        from dbos import DBOS, SetWorkflowID
        from pydantic_ai.durable_exec.dbos import DBOSDurability
    except ImportError as error:  # pragma: no cover - covered when [dbos] is absent
        raise ImportError(
            "DBOSRuntime requires the [dbos] extra: "
            'install with `pip install "pydantic-ai-factory[dbos]"`'
        ) from error
    return DBOS, SetWorkflowID, DBOSDurability


@dataclass
class _DBOSFactoryRegistration:
    factory: Factory
    store: Store
    deps: Any = None
    on_step: OnStep | None = None
    budget: Budget | None = None
    capability_hook: AgentCapabilityHook | None = None
    models: Mapping[str, Model] | None = None
    durability_factory: Callable[[AgentCallContext], AbstractCapability[Any]] | None = None
    tenant: str | None = None
    tags: tuple[str, ...] = ()
    payload_types: Mapping[str, type[BaseModel]] | None = None


_DBOS_FACTORY_REGISTRY: dict[str, _DBOSFactoryRegistration] = {}
_workflows_registered: tuple[Any, Any] | None = None


def register_dbos_factory(
    factory: Factory,
    store: Store,
    *,
    deps: Any = None,
    on_step: OnStep | None = None,
    budget: Budget | None = None,
    capability_hook: AgentCapabilityHook | None = None,
    models: Mapping[str, Model] | None = None,
    durability_factory: Callable[[AgentCallContext], AbstractCapability[Any]] | None = None,
    tenant: str | None = None,
    tags: Sequence[str] = (),
    payload_types: Mapping[str, type[BaseModel]] | None = None,
) -> None:
    """Register ``factory`` and ``store`` for DBOS workflow execution and crash recovery.

    Call this at process startup before ``DBOS.launch()`` so DBOS workflows recovered after a
    process restart resolve factories and stores by ``factory.name`` without process-local
    ephemeral bindings.
    """
    _DBOS_FACTORY_REGISTRY[factory.name] = _DBOSFactoryRegistration(
        factory=factory,
        store=store,
        deps=deps,
        on_step=on_step,
        budget=budget,
        capability_hook=capability_hook,
        models=dict(models) if models is not None else None,
        durability_factory=durability_factory,
        tenant=tenant,
        tags=tuple(tags),
        payload_types=dict(payload_types) if payload_types is not None else None,
    )
    # Register DBOS workflow and step definitions at startup so DBOS.launch() can recover
    # pending workflows immediately after a process restart.
    with contextlib.suppress(RuntimeError):
        _ensure_workflows()
        _ensure_intake_workflow()


def unregister_dbos_factory(factory_name: str) -> None:
    """Remove ``factory_name`` from the DBOS factory registry."""
    _DBOS_FACTORY_REGISTRY.pop(factory_name, None)


def _require_dbos_registration(factory_name: str) -> _DBOSFactoryRegistration:
    reg = _DBOS_FACTORY_REGISTRY.get(factory_name)
    if reg is None:
        raise LookupError(
            f"factory {factory_name!r} is not registered for DBOS; "
            "call register_dbos_factory(factory, store) at process startup"
        )
    return reg


def _encode_workflow_input(value: Any) -> dict[str, Any]:
    if isinstance(value, Artifact):
        return {"kind": "artifact", "json": value.model_dump_json()}
    if isinstance(value, Goal):
        return {"kind": "goal", "json": value.model_dump_json()}
    if isinstance(value, BaseModel):
        return {"kind": "pydantic", "json": value.model_dump_json()}
    return {"kind": "json", "value": value}


def _decode_workflow_input(factory: Factory, envelope: dict[str, Any] | None) -> Any:
    if envelope is None:
        return None
    kind = envelope.get("kind")
    if kind == "artifact":
        art_data = json.loads(str(envelope["json"]))
        first_station = factory.stations[0] if factory.stations else None
        if first_station is not None and first_station.input_type is not None:
            art_data["payload"] = TypeAdapter(first_station.input_type).validate_python(
                art_data.get("payload")
            )
        return Artifact[Any].model_validate(art_data)
    if kind == "goal":
        return Goal.model_validate_json(str(envelope["json"]))
    if kind == "pydantic":
        first_station = factory.stations[0] if factory.stations else None
        if first_station is not None and first_station.input_type is not None:
            return TypeAdapter(first_station.input_type).validate_json(str(envelope["json"]))
        return json.loads(str(envelope["json"]))
    return envelope.get("value")


def _encode_signal(signal: Signal[Any]) -> str:
    payload: Any = signal.payload
    if isinstance(payload, BaseModel):
        payload = payload.model_dump(mode="json")
    return json.dumps({"payload": payload, "source": signal.source})


def _decode_signal(
    raw_json: str, payload_types: Mapping[str, type[BaseModel]] | None
) -> Signal[Any]:
    data = json.loads(raw_json)
    payload = data.get("payload")
    source = data.get("source")
    if (
        payload_types
        and isinstance(source, str)
        and source in payload_types
        and isinstance(payload, dict)
    ):
        payload = payload_types[source].model_validate(payload)
    return Signal(payload, source=source)


def _build_dbos_capability_hook(
    *,
    models: Mapping[str, Model] | None = None,
    durability_factory: Callable[[AgentCallContext], AbstractCapability[Any]] | None = None,
) -> AgentCapabilityHook:
    _, _, DBOSDurability = _import_dbos()

    def _hook(call: AgentCallContext) -> tuple[AbstractCapability[Any], ...]:
        if has_durability_capability(call.agent):
            return ()
        if durability_factory is not None:
            return (durability_factory(call),)
        registered: dict[str, Model[Any]] = dict(models or {})
        override = getattr(call.agent, "_override_model", None)
        override_val = override.get() if override is not None and hasattr(override, "get") else None
        active_model: Any = (
            override_val.value
            if override_val is not None and hasattr(override_val, "value")
            else call.agent.model
        )
        if isinstance(active_model, Model):
            registered.setdefault(call.agent_name, cast(Model[Any], active_model))
        return (
            DBOSDurability(
                name=f"{call.station}.{call.agent_name}",
                models=registered or None,
            ),
        )

    return _hook


def _resolve_capability_hook(reg: _DBOSFactoryRegistration) -> AgentCapabilityHook:
    if reg.capability_hook is not None:
        return reg.capability_hook
    return _build_dbos_capability_hook(
        models=reg.models,
        durability_factory=reg.durability_factory,
    )


class _DBOSStoreProxy:
    """Deterministic :class:`Store` adapter routing mutable run I/O through DBOS steps.

    Wrapping ``get_run`` and ``put_run`` as ``@DBOS.step`` functions ensures that DBOS workflow
    replay after a process restart observes the exact ``Run`` snapshots recorded before the
    crash (avoiding ``RunConflict`` or ``DBOSUnexpectedStepError``), while immutable
    content-addressed artifact reads/writes go straight to the registered ``Store``.
    """

    def __init__(
        self,
        factory_name: str,
        store: Store,
        get_run_step: Any,
        put_run_step: Any,
    ) -> None:
        self._factory_name = factory_name
        self._store = store
        self._get_run_step = get_run_step
        self._put_run_step = put_run_step

    async def put(self, artifact: Artifact[Any]) -> ArtifactRef:
        return await self._store.put(artifact)

    async def get(self, ref: ArtifactRef, payload_type: type[Any]) -> Artifact[Any]:
        return await self._store.get(ref, payload_type)

    async def put_run(self, run: Run, *, replaces: Run | None = None) -> None:
        replaces_json = replaces.model_dump_json() if replaces is not None else None
        await self._put_run_step(self._factory_name, run.model_dump_json(), replaces_json)

    async def get_run(self, run_id: str) -> Run:
        raw: str | None = await self._get_run_step(self._factory_name, run_id)
        if raw is None:
            raise RunNotFound(f"run {run_id!r} not found")
        return Run.model_validate_json(raw)

    async def list_runs(
        self,
        *,
        factory: str | None = None,
        outcome: Any = None,
        tenant: str | None = None,
        tags: Sequence[str] | None = None,
        goal_id: str | None = None,
        limit: int = 100,
    ) -> list[Run]:
        return await self._store.list_runs(
            factory=factory,
            outcome=outcome,
            tenant=tenant,
            tags=tags,
            goal_id=goal_id,
            limit=limit,
        )


async def _run_initial(
    reg: _DBOSFactoryRegistration,
    store: Store,
    run_id: str,
    input_envelope: dict[str, Any] | None,
    tenant: str | None,
    tags: Sequence[str],
) -> Run:
    hook = _resolve_capability_hook(reg)
    existing: Run | None = None
    with contextlib.suppress(RunNotFound):
        existing = await store.get_run(run_id)
    if existing is not None:
        if existing.factory != reg.factory.name:
            raise RunConflict(
                f"run {run_id!r} belongs to factory {existing.factory!r}, not {reg.factory.name!r}"
            )
        if existing.outcome != "running":
            return existing
        return await recover_factory(
            reg.factory,
            run_id,
            store=store,
            deps=reg.deps,
            on_step=reg.on_step,
            budget=reg.budget,
            capability_hook=hook,
        )
    decoded_input = _decode_workflow_input(reg.factory, input_envelope)
    return await run_factory(
        reg.factory,
        decoded_input,
        store=store,
        deps=reg.deps,
        run_id=run_id,
        on_step=reg.on_step,
        budget=reg.budget,
        capability_hook=hook,
        tenant=tenant if tenant is not None else reg.tenant,
        tags=tuple(tags) if tags else reg.tags,
    )


async def _run_resume(reg: _DBOSFactoryRegistration, store: Store, answer_json: str) -> Run:
    hook = _resolve_capability_hook(reg)
    answer = _ANSWER_ADAPTER.validate_json(answer_json)
    existing: Run | None = None
    with contextlib.suppress(RunNotFound):
        existing = await store.get_run(answer.run_id)
    if existing is not None and answer in existing.answers:
        if existing.outcome != "running":
            return existing
        return await recover_factory(
            reg.factory,
            answer.run_id,
            store=store,
            deps=reg.deps,
            on_step=reg.on_step,
            budget=reg.budget,
            capability_hook=hook,
        )
    return await resume_factory(
        reg.factory,
        answer,
        store=store,
        deps=reg.deps,
        on_step=reg.on_step,
        budget=reg.budget,
        capability_hook=hook,
    )


def _ensure_workflows() -> tuple[Any, Any]:
    """Register the DBOS workflow and store step functions once per process."""
    global _workflows_registered
    if _workflows_registered is not None:
        return _workflows_registered

    DBOS, _, _ = _import_dbos()

    @DBOS.step(name="pydantic_ai_factory.dbos.store_get_run")
    async def _dbos_store_get_run(factory_name: str, run_id: str) -> str | None:
        reg = _require_dbos_registration(factory_name)
        try:
            run = await reg.store.get_run(run_id)
        except RunNotFound:
            return None
        return run.model_dump_json()

    @DBOS.step(name="pydantic_ai_factory.dbos.store_put_run")
    async def _dbos_store_put_run(
        factory_name: str, run_json: str, replaces_json: str | None
    ) -> None:
        reg = _require_dbos_registration(factory_name)
        run_obj = Run.model_validate_json(run_json)
        replaces_obj = Run.model_validate_json(replaces_json) if replaces_json is not None else None
        try:
            await reg.store.put_run(run_obj, replaces=replaces_obj)
        except RunConflict:
            # If the worker crashed after committing put_run but before DBOS recorded the step,
            # replay re-runs this step against the already-written run. Treat an exact match as
            # idempotent while preserving genuine concurrent CAS conflicts.
            try:
                current = await reg.store.get_run(run_obj.run_id)
            except RunNotFound:
                current = None
            if current == run_obj:
                return
            raise

    @DBOS.workflow(name="pydantic_ai_factory.dbos.factory_run")
    async def _factory_run_workflow(
        factory_name: str,
        run_id: str,
        input_envelope: dict[str, Any] | None,
        wait_for_answers: bool,
        answer_timeout_seconds: float,
        tenant: str | None = None,
        tags: list[str] | None = None,
    ) -> str:
        reg = _require_dbos_registration(factory_name)
        proxy_store = cast(
            Store,
            _DBOSStoreProxy(factory_name, reg.store, _dbos_store_get_run, _dbos_store_put_run),
        )
        run = await _run_initial(reg, proxy_store, run_id, input_envelope, tenant, tags or ())
        while wait_for_answers and run.outcome == "waiting":
            raw: Any = await DBOS.recv_async(
                topic=_ANSWER_TOPIC,
                timeout_seconds=answer_timeout_seconds,
            )
            if raw is None:
                break
            run = await _run_resume(reg, proxy_store, str(raw))
        return run.run_id

    @DBOS.workflow(name="pydantic_ai_factory.dbos.factory_resume")
    async def _factory_resume_workflow(factory_name: str, answer_json: str) -> str:
        reg = _require_dbos_registration(factory_name)
        proxy_store = cast(
            Store,
            _DBOSStoreProxy(factory_name, reg.store, _dbos_store_get_run, _dbos_store_put_run),
        )
        run = await _run_resume(reg, proxy_store, answer_json)
        return run.run_id

    _workflows_registered = (_factory_run_workflow, _factory_resume_workflow)
    return _workflows_registered


@dataclass
class DBOSRuntime:
    """Durable :class:`FactoryRuntime` backed by DBOS and Pydantic AI's ``DBOSDurability``.

    - Maps each factory run to a DBOS workflow (``workflow_id_for(factory.name, run_id)``).
    - Automatically wires ``DBOSDurability`` into every ``ctx.run_agent`` call whose agent
      does not already carry a durability capability, so model requests and toolset I/O run
      as durable DBOS steps.
    - Supports zero-polling human-in-the-loop waits via ``DBOS.recv_async()`` /
      ``DBOS.send_async()`` when started with :meth:`start_durable`, as well as
      request/response :meth:`start` + :meth:`resume`.
    """

    workflow_prefix: str = "factory"
    answer_timeout_seconds: float = 86400.0
    models: Mapping[str, Model] | None = None
    durability_factory: Callable[[AgentCallContext], AbstractCapability[Any]] | None = None
    _live_handles: dict[str, Any] = field(default_factory=lambda: {}, init=False, repr=False)

    def workflow_id_for(self, factory_name: str, run_id: str) -> str:
        """Deterministic DBOS workflow ID for a factory run."""
        return f"{self.workflow_prefix}:{factory_name}:{run_id}"

    def _capability_hook(self) -> AgentCapabilityHook:
        return _build_dbos_capability_hook(
            models=self.models,
            durability_factory=self.durability_factory,
        )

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
        register_dbos_factory(
            factory,
            store,
            deps=deps,
            on_step=on_step,
            budget=budget,
            capability_hook=self._capability_hook(),
            models=self.models,
            durability_factory=self.durability_factory,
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
        """Execute ``factory`` inside a DBOS workflow with ``DBOSDurability``."""
        check_durable_capabilities(factory, spec=_dbos_engine_spec())
        _, SetWorkflowID, _ = _import_dbos()
        run_wf, _ = _ensure_workflows()

        identifier = uuid.uuid4().hex if run_id is None else run_id
        self._ensure_registered(
            factory,
            store,
            deps=deps,
            on_step=on_step,
            budget=budget,
            tenant=tenant,
            tags=tags,
        )
        wf_id = self.workflow_id_for(factory.name, identifier)
        with SetWorkflowID(wf_id):
            await run_wf(
                factory.name,
                identifier,
                _encode_workflow_input(input),
                False,
                self.answer_timeout_seconds,
                tenant,
                list(tags),
            )
        return await store.get_run(identifier)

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
    ) -> tuple[str, WorkflowHandleAsync[str]]:
        """Launch a long-lived DBOS workflow that suspends on ``DBOS.recv_async`` when waiting.

        Returns ``(run_id, handle)``. Call :meth:`resume` with a human :class:`Answer` to
        wake the workflow via ``DBOS.send_async`` without polling.
        """
        check_durable_capabilities(factory, spec=_dbos_engine_spec())
        DBOS, SetWorkflowID, _ = _import_dbos()
        run_wf, _ = _ensure_workflows()

        identifier = uuid.uuid4().hex if run_id is None else run_id
        self._ensure_registered(
            factory,
            store,
            deps=deps,
            on_step=on_step,
            budget=budget,
            tenant=tenant,
            tags=tags,
        )
        wf_id = self.workflow_id_for(factory.name, identifier)
        with SetWorkflowID(wf_id):
            handle: WorkflowHandleAsync[str] = await DBOS.start_workflow_async(
                run_wf,
                factory.name,
                identifier,
                _encode_workflow_input(input),
                True,
                self.answer_timeout_seconds,
                tenant,
                list(tags),
            )
        self._live_handles[identifier] = handle
        return identifier, handle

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
        """Deliver ``answer`` to a waiting DBOS workflow or resume inside a new DBOS workflow."""
        check_durable_capabilities(factory, spec=_dbos_engine_spec())
        DBOS, SetWorkflowID, _ = _import_dbos()
        _, resume_wf = _ensure_workflows()

        current = await store.get_run(answer.run_id)
        if problem := factory.check(current, answer):
            if problem.stale:
                raise RunConflict(problem.reason)
            raise ApprovalRefused(problem.reason)

        self._ensure_registered(
            factory,
            store,
            deps=deps,
            on_step=on_step,
            budget=budget,
        )
        answer_json = answer.model_dump_json()
        wf_id = self.workflow_id_for(factory.name, answer.run_id)

        handle = self._live_handles.get(answer.run_id)
        if handle is None:
            existing_status = await DBOS.get_workflow_status_async(wf_id)
            if existing_status is not None and existing_status.status in ("PENDING", "ENQUEUED"):
                handle = await DBOS.retrieve_workflow_async(wf_id)
                self._live_handles[answer.run_id] = handle

        if handle is not None:
            wf_status = await handle.get_status()
            if wf_status.status not in ("PENDING", "ENQUEUED"):
                self._cleanup_live(answer.run_id)
            else:
                prior_rev = current.revision
                await DBOS.send_async(wf_id, answer_json, topic=_ANSWER_TOPIC)
                while True:
                    updated = await store.get_run(answer.run_id)
                    if updated.revision > prior_rev and updated.outcome != "running":
                        if updated.outcome != "waiting":
                            await handle.get_result()
                            self._cleanup_live(answer.run_id)
                        return updated
                    wf_status = await handle.get_status()
                    if wf_status.status not in ("PENDING", "ENQUEUED"):
                        await handle.get_result()
                        self._cleanup_live(answer.run_id)
                        return await store.get_run(answer.run_id)
                    await asyncio.sleep(0.01)

        with SetWorkflowID(f"{wf_id}:resume:{current.revision}"):
            await resume_wf(factory.name, answer_json)
        return await store.get_run(answer.run_id)

    def _cleanup_live(self, run_id: str) -> None:
        self._live_handles.pop(run_id, None)

    async def status(self, run_id: str, *, store: Store) -> Run:
        """Read the current persisted :class:`Run` record for ``run_id``."""
        return await store.get_run(run_id)

    async def cancel(
        self,
        factory: Factory,
        run_id: str,
        *,
        store: Store,
        reason: str,
        by: str,
    ) -> Run:
        """Cancel the DBOS workflow (if active) and abandon the run in ``store``."""
        DBOS, _, _ = _import_dbos()
        wf_id = self.workflow_id_for(factory.name, run_id)
        with contextlib.suppress(Exception):
            await DBOS.cancel_workflow_async(wf_id)
        self._cleanup_live(run_id)
        run = await store.get_run(run_id)
        return await abandon_run(factory, run, store=store, reason=reason, by=by)

    def as_dispatcher(
        self,
        factory: Factory,
        *,
        store: Store,
        deps: Any = None,
        on_step: OnStep | None = None,
        budget: Budget | None = None,
    ) -> _DBOSDispatcher:
        """Return a :class:`Dispatcher` adapter backed by this :class:`DBOSRuntime`."""
        return _DBOSDispatcher(
            runtime=self,
            factory=factory,
            store=store,
            deps=deps,
            on_step=on_step,
            budget=budget,
        )

    def signal_sink(
        self,
        factory: Factory,
        store: Store,
        *,
        deps: Any = None,
        budget: Budget | None = None,
        tenant: str | None = None,
        tags: Sequence[str] = (),
        start_run: bool = True,
    ) -> DBOSSignalSink:
        """Return a :class:`DBOSSignalSink` backed by this :class:`DBOSRuntime`."""
        return DBOSSignalSink(
            self,
            factory,
            store,
            deps=deps,
            budget=budget,
            tenant=tenant,
            tags=tags,
            start_run=start_run,
        )


@dataclass
class _DBOSDispatcher:
    """Thin :class:`Dispatcher` adapter launching DBOS workflows for ``board_app``."""

    runtime: DBOSRuntime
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
            claimed_until=now + timedelta(seconds=self.runtime.answer_timeout_seconds),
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
            raise JobNotFound(f"job {job_id!r} not found")
        current = self._jobs[job_id]
        if current.state == "claimed":
            try:
                run = await self.store.get_run(current.run_id)
            except Exception:
                return current
            now = datetime.now(UTC)
            if run.outcome in ("passed", "failed", "waiting"):
                current = current.model_copy(
                    update={"state": "done", "updated_at": now, "claimed_until": None}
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
            states = {state} if isinstance(state, str) else set(state)
            items = [j for j in items if j.state in states]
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


_intake_workflow: Any = None


def _ensure_intake_workflow() -> Any:
    global _intake_workflow
    if _intake_workflow is not None:
        return _intake_workflow
    DBOS, _, _ = _import_dbos()

    @DBOS.workflow(name="pydantic_ai_factory.dbos.intake")
    async def _dbos_intake_workflow(
        factory_name: str,
        signal_json: str,
        scope_key: str,
        start_run: bool,
        workflow_prefix: str = "factory",
        answer_timeout_seconds: float = 86400.0,
        tenant: str | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        reg = _require_dbos_registration(factory_name)
        signal = _decode_signal(signal_json, reg.payload_types)
        decision = await reg.factory.intake([signal], store=reg.store)
        if isinstance(decision, Declined):
            return {"kind": "declined", "reason": decision.reason}
        if decision.scope_key is None and scope_key != "default":
            decision = decision.model_copy(update={"scope_key": scope_key})
        run_id: str | None = None
        if start_run:
            intake_wf_id = getattr(DBOS, "workflow_id", None)
            child_run_id = (
                f"intake-{uuid.uuid5(uuid.NAMESPACE_URL, str(intake_wf_id)).hex[:12]}"
                if intake_wf_id
                else None
            )
            runtime = DBOSRuntime(
                workflow_prefix=workflow_prefix,
                answer_timeout_seconds=answer_timeout_seconds,
                models=reg.models,
                durability_factory=reg.durability_factory,
            )
            run = await runtime.start(
                reg.factory,
                decision,
                store=reg.store,
                deps=reg.deps,
                on_step=reg.on_step,
                budget=reg.budget,
                run_id=child_run_id,
                tenant=tenant if tenant is not None else reg.tenant,
                tags=tuple(tags) if tags else reg.tags,
            )
            run_id = run.run_id
        return {
            "kind": "goal",
            "goal_id": decision.id,
            "run_id": run_id,
            "decision_json": decision.model_dump_json(),
        }

    _intake_workflow = _dbos_intake_workflow
    return _intake_workflow


class DBOSSignalSink:
    """Deliver external :class:`Signal`s through a durable DBOS workflow.

    Uses ``SetWorkflowID`` keyed by ``idempotency_key`` so duplicate webhook or event
    deliveries resolve to the existing DBOS workflow result rather than starting a
    second intake or run.
    """

    def __init__(
        self,
        runtime: DBOSRuntime,
        factory: Factory,
        store: Store,
        *,
        deps: Any = None,
        budget: Budget | None = None,
        tenant: str | None = None,
        tags: Sequence[str] = (),
        start_run: bool = True,
    ) -> None:
        self._runtime = runtime
        self._factory = factory
        self._store = store
        self._deps = deps
        self._budget = budget
        self._tenant = tenant
        self._tags = tuple(tags)
        self._start_run = start_run
        self._seen: set[str] = set()

    async def deliver(
        self,
        signal: Signal[Any],
        *,
        scope_key: str = "default",
        idempotency_key: str | None = None,
    ) -> SignalReceipt:
        """Durably deliver ``signal`` into DBOS intake and return a :class:`SignalReceipt`."""
        _, SetWorkflowID, _ = _import_dbos()
        intake_wf = _ensure_intake_workflow()
        register_dbos_factory(
            self._factory,
            self._store,
            deps=self._deps,
            budget=self._budget,
            models=self._runtime.models,
            durability_factory=self._runtime.durability_factory,
            tenant=self._tenant,
            tags=self._tags,
        )
        signal_id = idempotency_key or f"sig-{uuid.uuid4().hex[:12]}"
        workflow_id = (
            f"intake:{self._factory.name}:{scope_key}:{idempotency_key}"
            if idempotency_key is not None
            else f"intake:{self._factory.name}:{scope_key}:{uuid.uuid4().hex[:12]}"
        )
        duplicate = idempotency_key is not None and idempotency_key in self._seen
        with SetWorkflowID(workflow_id):
            result: dict[str, Any] = await intake_wf(
                self._factory.name,
                _encode_signal(signal),
                scope_key,
                self._start_run,
                self._runtime.workflow_prefix,
                self._runtime.answer_timeout_seconds,
                self._tenant,
                list(self._tags),
            )
        if idempotency_key is not None:
            self._seen.add(idempotency_key)
        decision: Goal | Declined | None = None
        if result.get("kind") == "declined":
            decision = Declined(str(result.get("reason", "")))
        elif result.get("kind") == "goal" and isinstance(result.get("decision_json"), str):
            decision = Goal.model_validate_json(result["decision_json"])
        run_id = result.get("run_id") if isinstance(result.get("run_id"), str) else None
        return SignalReceipt(
            signal_id=signal_id,
            transport="dbos_workflow",
            target_id=workflow_id,
            duplicate=duplicate,
            decision=decision,
            run_id=run_id,
        )
