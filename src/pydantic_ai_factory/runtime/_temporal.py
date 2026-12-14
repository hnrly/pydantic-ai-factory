"""Temporal durable execution runtime built natively on Pydantic AI's ``TemporalDurability``."""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter
from pydantic_ai.agent import AbstractAgent
from pydantic_ai.capabilities import AbstractCapability

from ..factory._answer import Answer
from ..factory._dispatch import AlreadyRestarted, Job, JobKind, JobNotFound, JobState
from ..factory._goal import Goal
from ..factory._runner import (
    ApprovalRefused,
    OnStep,
    Run,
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
    from temporalio.common import RetryPolicy
    from temporalio.exceptions import ApplicationError
    from temporalio.worker import UnsandboxedWorkflowRunner, Worker
except ImportError as error:  # pragma: no cover - covered when [temporal] is absent
    raise ImportError(
        "TemporalRuntime requires the [temporal] extra: "
        'install with `pip install "pydantic-ai-factory[temporal]"`'
    ) from error

_ANSWER_ADAPTER: TypeAdapter[Answer] = TypeAdapter(Answer)


@dataclass
class _TemporalBinding:
    factory: Factory
    store: Store
    deps: Any
    input_value: Any
    on_step: OnStep | None
    budget: Budget | None
    capability_hook: AgentCapabilityHook | None
    tenant: str | None = None
    tags: tuple[str, ...] = ()


_BINDINGS: dict[str, _TemporalBinding] = {}


@activity.defn(name="pydantic_ai_factory.temporal.run_start")
async def _run_start_activity(binding_id: str, run_id: str) -> dict[str, str | None]:
    binding = _BINDINGS[binding_id]
    existing: Run | None = None
    with contextlib.suppress(RunNotFound):
        existing = await binding.store.get_run(run_id)
    if existing is not None:
        if existing.outcome != "running":
            return {
                "run_id": existing.run_id,
                "outcome": existing.outcome,
                "station": existing.station,
            }
        run = await recover_factory(
            binding.factory,
            run_id,
            store=binding.store,
            deps=binding.deps,
            on_step=binding.on_step,
            budget=binding.budget,
            capability_hook=binding.capability_hook,
        )
    else:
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
    return {
        "run_id": run.run_id,
        "outcome": run.outcome,
        "station": run.station,
    }


@activity.defn(name="pydantic_ai_factory.temporal.run_resume")
async def _run_resume_activity(binding_id: str, answer_json: str) -> dict[str, str | None]:
    binding = _BINDINGS[binding_id]
    answer = _ANSWER_ADAPTER.validate_json(answer_json)
    existing: Run | None = None
    with contextlib.suppress(RunNotFound):
        existing = await binding.store.get_run(answer.run_id)
    if existing is not None and answer in existing.answers:
        if existing.outcome != "running":
            return {
                "run_id": existing.run_id,
                "outcome": existing.outcome,
                "station": existing.station,
            }
        run = await recover_factory(
            binding.factory,
            answer.run_id,
            store=binding.store,
            deps=binding.deps,
            on_step=binding.on_step,
            budget=binding.budget,
            capability_hook=binding.capability_hook,
        )
        return {
            "run_id": run.run_id,
            "outcome": run.outcome,
            "station": run.station,
        }
    try:
        run = await resume_factory(
            binding.factory,
            answer,
            store=binding.store,
            deps=binding.deps,
            on_step=binding.on_step,
            budget=binding.budget,
            capability_hook=binding.capability_hook,
        )
    except (ApprovalRefused, RunConflict) as error:
        raise ApplicationError(str(error), type=type(error).__name__, non_retryable=True) from error
    return {
        "run_id": run.run_id,
        "outcome": run.outcome,
        "station": run.station,
    }


@workflow.defn(name="pydantic_ai_factory.temporal.FactoryWorkflow")
class FactoryWorkflow:
    """One Temporal workflow execution per factory run.

    Station execution runs inside Temporal activities; human ``Waiting`` / ``Answer``
    pauses use Temporal signals (``answer``) or synchronous updates (``submit_answer``),
    and live state is queryable via ``status``.
    """

    def __init__(self) -> None:
        self._run_id: str = ""
        self._outcome: str = "running"
        self._station: str | None = None
        self._pending_answers: list[tuple[str, int]] = []
        self._next_seq: int = 0
        self._completed_results: dict[int, dict[str, str | None]] = {}
        self._completed_errors: dict[int, str] = {}

    @workflow.signal(name="answer")
    def deliver_answer(self, answer_json: str) -> None:
        seq = self._next_seq
        self._next_seq += 1
        self._pending_answers.append((answer_json, seq))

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

    @workflow.run
    async def run(
        self,
        binding_id: str,
        run_id: str,
        wait_for_answers: bool,
        activity_timeout_seconds: float,
        answer_timeout_seconds: float,
        initial_answer_json: str | None = None,
    ) -> dict[str, str | None]:
        self._run_id = run_id
        act_timeout = timedelta(seconds=activity_timeout_seconds)
        resume_retry = RetryPolicy(non_retryable_error_types=["ApprovalRefused", "RunConflict"])
        if initial_answer_json is not None:
            summary: dict[str, str | None] = await workflow.execute_activity(
                _run_resume_activity,
                args=[binding_id, initial_answer_json],
                start_to_close_timeout=act_timeout,
                retry_policy=resume_retry,
            )
        else:
            summary = await workflow.execute_activity(
                _run_start_activity,
                args=[binding_id, run_id],
                start_to_close_timeout=act_timeout,
            )
        self._outcome = str(summary["outcome"])
        self._station = summary["station"]

        while wait_for_answers and self._outcome == "waiting":
            try:
                await workflow.wait_condition(
                    lambda: bool(self._pending_answers),
                    timeout=timedelta(seconds=answer_timeout_seconds),
                )
            except TimeoutError:
                break
            answer_json, seq = self._pending_answers.pop(0)
            try:
                summary = await workflow.execute_activity(
                    _run_resume_activity,
                    args=[binding_id, answer_json],
                    start_to_close_timeout=act_timeout,
                    retry_policy=resume_retry,
                )
            except Exception as error:
                self._completed_errors[seq] = str(error)
                continue
            self._outcome = str(summary["outcome"])
            self._station = summary["station"]
            self._completed_results[seq] = summary

        return {
            "run_id": self._run_id,
            "outcome": self._outcome,
            "station": self._station,
        }


@dataclass
class TemporalRuntime:
    """Durable :class:`FactoryRuntime` backed by Temporal and Pydantic AI's ``TemporalDurability``.

    Each factory run maps to one Temporal workflow execution with deterministic workflow ID
    ``f"{workflow_prefix}:{factory.name}:{run_id}"``. Station execution runs inside Temporal
    activities, human ``Waiting`` / ``Answer`` pauses suspend on Temporal signals (``answer``)
    or synchronous updates (``submit_answer``), and agents carrying ``TemporalDurability``
    register their activities on the worker via Pydantic AI's ``PydanticAIPlugin`` and
    ``AgentPlugin``.
    """

    client: Client
    task_queue: str = "pydantic-ai-factory"
    workflow_prefix: str = "factory"
    activity_timeout: timedelta = field(default_factory=lambda: timedelta(minutes=10))
    answer_timeout: timedelta = field(default_factory=lambda: timedelta(days=7))
    durability_factory: Callable[[AgentCallContext], AbstractCapability[Any]] | None = None
    _live_handles: dict[str, Any] = field(default_factory=lambda: {}, init=False, repr=False)
    _live_bindings: dict[str, str] = field(default_factory=lambda: {}, init=False, repr=False)

    def workflow_id_for(self, factory_name: str, run_id: str) -> str:
        """Deterministic Temporal workflow ID for a factory run."""
        return f"{self.workflow_prefix}:{factory_name}:{run_id}"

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
    ) -> Worker:
        """Create a Temporal :class:`Worker` registered with factory workflows and activities."""
        plugins = self.worker_plugins(*agents)
        return Worker(
            self.client,
            task_queue=task_queue or self.task_queue,
            workflows=[FactoryWorkflow, *intake_workflows()],
            activities=[_run_start_activity, _run_resume_activity, *intake_activities()],
            workflow_runner=UnsandboxedWorkflowRunner(),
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
        """Execute ``factory`` inside a Temporal workflow and return the resulting :class:`Run`."""
        check_durable_capabilities(factory, spec=TemporalDurability.engine_spec)
        actual_run_id = run_id if run_id is not None else uuid.uuid4().hex
        binding_id = uuid.uuid4().hex
        _BINDINGS[binding_id] = _TemporalBinding(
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
        wf_id = self.workflow_id_for(factory.name, actual_run_id)
        try:
            await self.client.execute_workflow(
                FactoryWorkflow.run,
                args=[
                    binding_id,
                    actual_run_id,
                    False,
                    self.activity_timeout.total_seconds(),
                    self.answer_timeout.total_seconds(),
                    None,
                ],
                id=wf_id,
                task_queue=self.task_queue,
            )
            return await store.get_run(actual_run_id)
        finally:
            _BINDINGS.pop(binding_id, None)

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
        """Start a long-lived Temporal workflow that suspends on ``Waiting`` for signals/updates."""
        check_durable_capabilities(factory, spec=TemporalDurability.engine_spec)
        actual_run_id = run_id if run_id is not None else uuid.uuid4().hex
        binding_id = uuid.uuid4().hex
        _BINDINGS[binding_id] = _TemporalBinding(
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
        wf_id = self.workflow_id_for(factory.name, actual_run_id)
        handle = await self.client.start_workflow(
            FactoryWorkflow.run,
            args=[
                binding_id,
                actual_run_id,
                True,
                self.activity_timeout.total_seconds(),
                self.answer_timeout.total_seconds(),
                None,
            ],
            id=wf_id,
            task_queue=self.task_queue,
        )
        self._live_handles[actual_run_id] = handle
        self._live_bindings[actual_run_id] = binding_id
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
                self._cleanup_live(answer.run_id)
            return await store.get_run(answer.run_id)

        binding_id = uuid.uuid4().hex
        _BINDINGS[binding_id] = _TemporalBinding(
            factory=factory,
            store=store,
            deps=deps,
            input_value=None,
            on_step=on_step,
            budget=budget,
            capability_hook=self._capability_hook(),
        )
        resume_wf_id = (
            f"{self.workflow_id_for(factory.name, answer.run_id)}:resume:{uuid.uuid4().hex[:8]}"
        )
        try:
            await self.client.execute_workflow(
                FactoryWorkflow.run,
                args=[
                    binding_id,
                    answer.run_id,
                    False,
                    self.activity_timeout.total_seconds(),
                    self.answer_timeout.total_seconds(),
                    answer_json,
                ],
                id=resume_wf_id,
                task_queue=self.task_queue,
            )
            return await store.get_run(answer.run_id)
        finally:
            _BINDINGS.pop(binding_id, None)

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
        handle = self._live_handles.get(run_id) or self.client.get_workflow_handle(wf_id)
        with contextlib.suppress(Exception):
            await handle.cancel()
        self._cleanup_live(run_id)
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

    def _cleanup_live(self, run_id: str) -> None:
        self._live_handles.pop(run_id, None)
        binding_id = self._live_bindings.pop(run_id, None)
        if binding_id is not None:
            _BINDINGS.pop(binding_id, None)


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
