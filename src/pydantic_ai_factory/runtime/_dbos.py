"""DBOS durable execution runtime built natively on Pydantic AI's ``DBOSDurability``."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from pydantic import TypeAdapter
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.durable_exec import DurabilityEngineSpec
from pydantic_ai.models import Model

from ..factory._answer import Answer
from ..factory._dispatch import AlreadyRestarted, Job, JobKind, JobNotFound, JobState
from ..factory._goal import Declined, Goal, Signal
from ..factory._runner import (
    ApprovalRefused,
    OnStep,
    Run,
    abandon_run,
    resume_factory,
    run_factory,
)
from ..factory._signal_sink import SignalReceipt
from ..factory._store import RunConflict, Store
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
class _RunBinding:
    factory: Factory
    store: Store
    deps: Any
    input_value: Any
    on_step: OnStep | None
    budget: Budget | None
    capability_hook: AgentCapabilityHook
    tenant: str | None = None
    tags: tuple[str, ...] = ()


@dataclass
class _ResumeBinding:
    factory: Factory
    store: Store
    deps: Any
    on_step: OnStep | None
    budget: Budget | None
    capability_hook: AgentCapabilityHook


_RUN_BINDINGS: dict[str, _RunBinding] = {}
_RESUME_BINDINGS: dict[str, _ResumeBinding] = {}
_workflows_registered: tuple[Any, Any] | None = None


def _ensure_workflows() -> tuple[Any, Any]:
    """Register the two DBOS workflow functions once per process."""
    global _workflows_registered
    if _workflows_registered is not None:
        return _workflows_registered

    DBOS, _, _ = _import_dbos()

    @DBOS.workflow(name="pydantic_ai_factory.dbos.factory_run")
    async def _factory_run_workflow(
        binding_id: str,
        run_id: str,
        wait_for_answers: bool,
        answer_timeout_seconds: float,
    ) -> str:
        binding = _RUN_BINDINGS[binding_id]
        run = await run_factory(
            binding.factory,
            binding.input_value,
            store=binding.store,
            deps=binding.deps,
            run_id=run_id,
            on_step=binding.on_step,
            budget=binding.budget,
            capability_hook=binding.capability_hook,
            tenant=binding.tenant,
            tags=binding.tags,
        )
        while wait_for_answers and run.outcome == "waiting":
            raw: Any = await DBOS.recv_async(
                topic=_ANSWER_TOPIC,
                timeout_seconds=answer_timeout_seconds,
            )
            if raw is None:
                break
            answer = _ANSWER_ADAPTER.validate_json(raw)
            run = await resume_factory(
                binding.factory,
                answer,
                store=binding.store,
                deps=binding.deps,
                on_step=binding.on_step,
                budget=binding.budget,
                capability_hook=binding.capability_hook,
            )
        return run.run_id

    @DBOS.workflow(name="pydantic_ai_factory.dbos.factory_resume")
    async def _factory_resume_workflow(binding_id: str, answer_json: str) -> str:
        binding = _RESUME_BINDINGS[binding_id]
        answer = _ANSWER_ADAPTER.validate_json(answer_json)
        run = await resume_factory(
            binding.factory,
            answer,
            store=binding.store,
            deps=binding.deps,
            on_step=binding.on_step,
            budget=binding.budget,
            capability_hook=binding.capability_hook,
        )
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
    _live_bindings: dict[str, str] = field(default_factory=lambda: {}, init=False, repr=False)

    def workflow_id_for(self, factory_name: str, run_id: str) -> str:
        """Deterministic DBOS workflow ID for a factory run."""
        return f"{self.workflow_prefix}:{factory_name}:{run_id}"

    def _capability_hook(self) -> AgentCapabilityHook:
        _, _, DBOSDurability = _import_dbos()

        def _hook(call: AgentCallContext) -> tuple[AbstractCapability[Any], ...]:
            if has_durability_capability(call.agent):
                return ()
            if self.durability_factory is not None:
                return (self.durability_factory(call),)
            registered: dict[str, Model[Any]] = dict(self.models or {})
            override = getattr(call.agent, "_override_model", None)
            override_val = (
                override.get() if override is not None and hasattr(override, "get") else None
            )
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
        binding_id = uuid.uuid4().hex
        _RUN_BINDINGS[binding_id] = _RunBinding(
            factory=factory,
            store=store,
            deps=deps,
            input_value=input,
            on_step=on_step,
            budget=budget,
            capability_hook=self._capability_hook(),
            tenant=tenant,
            tags=tuple(tags),
        )
        wf_id = self.workflow_id_for(factory.name, identifier)
        try:
            with SetWorkflowID(wf_id):
                await run_wf(binding_id, identifier, False, self.answer_timeout_seconds)
        finally:
            _RUN_BINDINGS.pop(binding_id, None)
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
        binding_id = uuid.uuid4().hex
        _RUN_BINDINGS[binding_id] = _RunBinding(
            factory=factory,
            store=store,
            deps=deps,
            input_value=input,
            on_step=on_step,
            budget=budget,
            capability_hook=self._capability_hook(),
            tenant=tenant,
            tags=tuple(tags),
        )
        wf_id = self.workflow_id_for(factory.name, identifier)
        with SetWorkflowID(wf_id):
            handle: WorkflowHandleAsync[str] = await DBOS.start_workflow_async(
                run_wf,
                binding_id,
                identifier,
                True,
                self.answer_timeout_seconds,
            )
        self._live_handles[identifier] = handle
        self._live_bindings[identifier] = binding_id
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

        answer_json = answer.model_dump_json()
        wf_id = self.workflow_id_for(factory.name, answer.run_id)

        if answer.run_id in self._live_handles:
            handle = self._live_handles[answer.run_id]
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

        binding_id = uuid.uuid4().hex
        _RESUME_BINDINGS[binding_id] = _ResumeBinding(
            factory=factory,
            store=store,
            deps=deps,
            on_step=on_step,
            budget=budget,
            capability_hook=self._capability_hook(),
        )
        try:
            with SetWorkflowID(f"{wf_id}:resume:{current.revision}"):
                await resume_wf(binding_id, answer_json)
        finally:
            _RESUME_BINDINGS.pop(binding_id, None)
        return await store.get_run(answer.run_id)

    def _cleanup_live(self, run_id: str) -> None:
        self._live_handles.pop(run_id, None)
        binding_id = self._live_bindings.pop(run_id, None)
        if binding_id is not None:
            _RUN_BINDINGS.pop(binding_id, None)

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


@dataclass
class _DBOSIntakeBinding:
    runtime: DBOSRuntime
    factory: Factory
    store: Store
    signal: Signal[Any]
    scope_key: str
    deps: Any
    budget: Budget | None
    tenant: str | None
    tags: tuple[str, ...]
    start_run: bool


_INTAKE_BINDINGS: dict[str, _DBOSIntakeBinding] = {}
_intake_workflow: Any = None


def _ensure_intake_workflow() -> Any:
    global _intake_workflow
    if _intake_workflow is not None:
        return _intake_workflow
    DBOS, _, _ = _import_dbos()

    @DBOS.workflow(name="pydantic_ai_factory.dbos.intake")
    async def _dbos_intake_workflow(binding_id: str) -> dict[str, Any]:
        binding = _INTAKE_BINDINGS[binding_id]
        decision = await binding.factory.intake([binding.signal], store=binding.store)
        if isinstance(decision, Declined):
            return {"kind": "declined", "reason": decision.reason}
        if decision.scope_key is None and binding.scope_key != "default":
            decision = decision.model_copy(update={"scope_key": binding.scope_key})
        run_id: str | None = None
        if binding.start_run:
            run = await binding.runtime.start(
                binding.factory,
                decision,
                store=binding.store,
                deps=binding.deps,
                budget=binding.budget,
                tenant=binding.tenant,
                tags=binding.tags,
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
        signal_id = idempotency_key or f"sig-{uuid.uuid4().hex[:12]}"
        workflow_id = (
            f"intake:{self._factory.name}:{scope_key}:{idempotency_key}"
            if idempotency_key is not None
            else f"intake:{self._factory.name}:{scope_key}:{uuid.uuid4().hex[:12]}"
        )
        duplicate = idempotency_key is not None and idempotency_key in self._seen
        binding_id = uuid.uuid4().hex
        _INTAKE_BINDINGS[binding_id] = _DBOSIntakeBinding(
            runtime=self._runtime,
            factory=self._factory,
            store=self._store,
            signal=signal,
            scope_key=scope_key,
            deps=self._deps,
            budget=self._budget,
            tenant=self._tenant,
            tags=self._tags,
            start_run=self._start_run,
        )
        try:
            with SetWorkflowID(workflow_id):
                result: dict[str, Any] = await intake_wf(binding_id)
        finally:
            _INTAKE_BINDINGS.pop(binding_id, None)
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
