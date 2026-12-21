"""Temporal Signal-With-Start intake workflow, ``TemporalSignalSink``, and Temporal Schedules."""

from __future__ import annotations

import contextlib
import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel

from ..factory._goal import Declined, Signal
from ..factory._runner import recover_factory
from ..factory._signal_sink import SignalReceipt
from ..factory._store import RunNotFound, Store
from ..stations import Budget

if TYPE_CHECKING:
    from ..factory import Factory
    from ._temporal import TemporalRuntime

try:
    from temporalio import activity, workflow
    from temporalio.client import (
        Client,
        Schedule,
        ScheduleActionStartWorkflow,
        ScheduleSpec,
    )
    from temporalio.common import WorkflowIDConflictPolicy
    from temporalio.exceptions import WorkflowAlreadyStartedError
except ImportError as error:  # pragma: no cover - covered when [temporal] is absent
    raise ImportError(
        "TemporalSignalSink requires the [temporal] extra: "
        'install with `pip install "pydantic-ai-factory[temporal]"`'
    ) from error


class _CronTriggerLike(Protocol):
    """Structural protocol for cron triggers (avoids importing ``triggers`` from ``runtime``)."""

    @property
    def name(self) -> str: ...

    @property
    def schedule(self) -> str: ...

    @property
    def timezone(self) -> str: ...

    @property
    def source(self) -> str | None: ...


@dataclass
class _IntakeRegistration:
    factory: Factory
    store: Store
    runtime: TemporalRuntime | None = None
    deps: Any = None
    budget: Budget | None = None
    tenant: str | None = None
    tags: tuple[str, ...] = ()
    start_run: bool = True
    payload_types: Mapping[str, type[BaseModel]] | None = None


_INTAKE_REGISTRY: dict[str, _IntakeRegistration] = {}


def register_temporal_intake(
    factory: Factory,
    store: Store,
    *,
    runtime: TemporalRuntime | None = None,
    deps: Any = None,
    budget: Budget | None = None,
    tenant: str | None = None,
    tags: Sequence[str] = (),
    start_run: bool = True,
    payload_types: Mapping[str, type[BaseModel]] | None = None,
) -> None:
    """Register ``factory`` and ``store`` on the Temporal worker for ``FactoryIntakeWorkflow``."""
    _INTAKE_REGISTRY[factory.name] = _IntakeRegistration(
        factory=factory,
        store=store,
        runtime=runtime,
        deps=deps,
        budget=budget,
        tenant=tenant,
        tags=tuple(tags),
        start_run=start_run,
        payload_types=dict(payload_types) if payload_types is not None else None,
    )


def unregister_temporal_intake(factory_name: str) -> None:
    """Remove ``factory_name`` from the worker-side Temporal intake registry."""
    _INTAKE_REGISTRY.pop(factory_name, None)


def _deserialise_signal(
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


def _deterministic_intake_run_id() -> str | None:
    try:
        info = activity.info()
    except RuntimeError:
        return None
    key = f"{info.workflow_id}:{info.workflow_run_id}:{info.activity_id}"
    return hashlib.sha256(key.encode()).hexdigest()[:32]


@activity.defn(name="pydantic_ai_factory.temporal.intake")
async def _intake_activity(
    factory_name: str,
    scope_key: str,
    signal_jsons: list[str],
) -> dict[str, Any]:
    reg = _INTAKE_REGISTRY.get(factory_name)
    if reg is None:
        raise LookupError(
            f"factory {factory_name!r} is not registered for Temporal intake on this worker"
        )
    signals = [_deserialise_signal(raw, reg.payload_types) for raw in signal_jsons]
    decision = await reg.factory.intake(signals, store=reg.store)
    if isinstance(decision, Declined):
        return {"kind": "declined", "reason": decision.reason}
    if decision.scope_key is None and scope_key != "default":
        decision = decision.model_copy(update={"scope_key": scope_key})
    run_id: str | None = _deterministic_intake_run_id()
    outcome: str | None = None
    if reg.start_run:
        if reg.runtime is not None:
            with contextlib.suppress(WorkflowAlreadyStartedError):
                run_id, _ = await reg.runtime.start_durable(
                    reg.factory,
                    decision,
                    store=reg.store,
                    deps=reg.deps,
                    run_id=run_id,
                    budget=reg.budget,
                    tenant=reg.tenant,
                    tags=reg.tags,
                )
            outcome = "started"
        else:
            existing = None
            if run_id is not None:
                with contextlib.suppress(RunNotFound):
                    existing = await reg.store.get_run(run_id)
            if existing is not None:
                if existing.outcome == "running":
                    recovered = await recover_factory(
                        reg.factory,
                        existing.run_id,
                        store=reg.store,
                        deps=reg.deps,
                        budget=reg.budget,
                    )
                    run_id = recovered.run_id
                    outcome = recovered.outcome
                else:
                    run_id = existing.run_id
                    outcome = existing.outcome
            else:
                run = await reg.factory.run(
                    decision,
                    store=reg.store,
                    deps=reg.deps,
                    run_id=run_id,
                    budget=reg.budget,
                    tenant=reg.tenant,
                    tags=reg.tags,
                )
                run_id = run.run_id
                outcome = run.outcome
    return {
        "kind": "goal",
        "goal_id": decision.id,
        "run_id": run_id,
        "outcome": outcome,
    }


@activity.defn(name="pydantic_ai_factory.temporal.deliver_cron_tick")
async def _deliver_cron_tick_activity(
    factory_name: str,
    trigger_name: str,
    source: str,
    scope_key: str,
    schedule: str,
    fired_at_iso: str,
) -> dict[str, Any]:
    payload = {
        "schedule": schedule,
        "fired_at": fired_at_iso,
        "trigger_name": trigger_name,
    }
    sig = Signal(payload, source=source)
    return await _intake_activity(factory_name, scope_key, [sig.model_dump_json()])


@workflow.defn(name="pydantic_ai_factory.intake")
class FactoryIntakeWorkflow:
    """Long-lived entity workflow receiving external signals via Temporal Signal-With-Start.

    One workflow instance exists per ``(factory_name, scope_key)`` with workflow ID
    ``intake:{factory_name}:{scope_key}``. Incoming signals are deduplicated by
    ``idempotency_key``, batched through ``_intake_activity`` (which persists signals
    to ``Store`` and calls ``Factory.intake``), and rotated with ``continue_as_new``
    when Temporal suggests it.
    """

    def __init__(self) -> None:
        self._buffer: list[str] = []
        self._seen_keys: set[str] = set()
        self._seen_keys_order: list[str] = []
        self._processed: int = 0
        self._last_decision: dict[str, Any] | None = None
        self._shutdown: bool = False

    def _record_key(self, key: str) -> None:
        if key not in self._seen_keys:
            self._seen_keys.add(key)
            self._seen_keys_order.append(key)
            if len(self._seen_keys_order) > 1000:
                oldest = self._seen_keys_order.pop(0)
                self._seen_keys.discard(oldest)

    @workflow.signal(name="deliver_signal")
    def on_signal(self, signal_json: str, idempotency_key: str | None = None) -> None:
        if idempotency_key is not None:
            if idempotency_key in self._seen_keys:
                return
            self._record_key(idempotency_key)
        self._buffer.append(signal_json)

    @workflow.signal(name="shutdown")
    def request_shutdown(self) -> None:
        self._shutdown = True

    @workflow.query(name="pending_signals")
    def pending_signals(self) -> int:
        return len(self._buffer)

    @workflow.query(name="processed_count")
    def processed_count(self) -> int:
        return self._processed

    @workflow.query(name="last_decision")
    def last_decision(self) -> dict[str, Any] | None:
        return self._last_decision

    @workflow.run
    async def run(
        self,
        factory_name: str,
        scope_key: str = "default",
        pending_signals: list[str] | None = None,
        seen_keys: list[str] | None = None,
    ) -> dict[str, Any]:
        if seen_keys:
            for key in seen_keys:
                self._record_key(key)
        if pending_signals:
            self._buffer = [*pending_signals, *self._buffer]
        while True:
            await workflow.wait_condition(lambda: bool(self._buffer) or self._shutdown)
            if self._buffer:
                batch = list(self._buffer)
                self._buffer.clear()
                decision = await workflow.execute_activity(
                    _intake_activity,
                    args=[factory_name, scope_key, batch],
                    start_to_close_timeout=timedelta(minutes=5),
                )
                self._processed += len(batch)
                self._last_decision = decision
            if self._shutdown and not self._buffer:
                return {
                    "processed": self._processed,
                    "last_decision": self._last_decision,
                }
            if workflow.info().is_continue_as_new_suggested():
                workflow.continue_as_new(
                    args=[
                        factory_name,
                        scope_key,
                        list(self._buffer),
                        list(self._seen_keys_order),
                    ]
                )


@workflow.defn(name="pydantic_ai_factory.cron_tick")
class CronTickWorkflow:
    """Workflow triggered by a Temporal Schedule to deliver a cron signal to intake."""

    @workflow.run
    async def run(
        self,
        factory_name: str,
        trigger_name: str,
        source: str,
        scope_key: str,
        schedule: str,
    ) -> dict[str, Any]:
        fired_at = workflow.now().astimezone(UTC).isoformat()
        return await workflow.execute_activity(
            _deliver_cron_tick_activity,
            args=[factory_name, trigger_name, source, scope_key, schedule, fired_at],
            start_to_close_timeout=timedelta(minutes=5),
        )


class TemporalSignalSink:
    """Deliver external :class:`Signal`s to Temporal using Signal-With-Start.

    The web / webhook process only needs a Temporal ``Client`` — zero model API keys
    and zero ``Factory`` runtime state.
    """

    def __init__(
        self,
        client: Client,
        *,
        factory_name: str,
        task_queue: str = "pydantic-ai-factory",
    ) -> None:
        self._client = client
        self._factory_name = factory_name
        self._task_queue = task_queue

    async def deliver(
        self,
        signal: Signal[Any],
        *,
        scope_key: str = "default",
        idempotency_key: str | None = None,
    ) -> SignalReceipt:
        """Start or signal ``FactoryIntakeWorkflow`` for ``(factory_name, scope_key)``."""
        wf_id = f"intake:{self._factory_name}:{scope_key}"
        signal_id = idempotency_key or f"sig-{uuid.uuid4().hex[:12]}"
        await self._client.start_workflow(
            FactoryIntakeWorkflow.run,
            args=[self._factory_name, scope_key],
            id=wf_id,
            task_queue=self._task_queue,
            start_signal="deliver_signal",
            start_signal_args=[signal.model_dump_json(), idempotency_key],
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
        return SignalReceipt(
            signal_id=signal_id,
            transport="temporal_signal",
            target_id=wf_id,
        )


async def register_cron_schedule(
    client: Client,
    trigger: _CronTriggerLike,
    *,
    factory_name: str,
    task_queue: str = "pydantic-ai-factory",
    scope_key: str = "default",
) -> str:
    """Register a :class:`CronTrigger` as a native Temporal Schedule.

    Uses Temporal's built-in ``Schedule`` / ``ScheduleSpec`` so production cron jobs
    survive restarts without a custom ``asyncio`` polling loop.
    """
    schedule_id = f"schedule:{factory_name}:{trigger.name}"
    await client.create_schedule(
        schedule_id,
        Schedule(
            action=ScheduleActionStartWorkflow(
                CronTickWorkflow.run,
                args=[
                    factory_name,
                    trigger.name,
                    trigger.source or f"cron:{trigger.name}",
                    scope_key,
                    trigger.schedule,
                ],
                id=f"cron:{factory_name}:{trigger.name}",
                task_queue=task_queue,
            ),
            spec=ScheduleSpec(
                cron_expressions=[trigger.schedule],
                time_zone_name=trigger.timezone,
            ),
        ),
    )
    return schedule_id


def intake_workflows() -> list[type[Any]]:
    """Return Temporal workflow classes required for Signal-With-Start intake and Schedules."""
    return [FactoryIntakeWorkflow, CronTickWorkflow]


def intake_activities() -> list[Any]:
    """Return Temporal activity functions required for Signal-With-Start intake and Schedules."""
    return [_intake_activity, _deliver_cron_tick_activity]


def build_cron_tick_payload(
    *,
    schedule: str,
    trigger_name: str,
    fired_at: datetime | None = None,
) -> dict[str, str]:
    """Build the JSON payload emitted by a Temporal Schedule cron tick."""
    ts = (fired_at or datetime.now(UTC)).astimezone(UTC).isoformat()
    return {"schedule": schedule, "fired_at": ts, "trigger_name": trigger_name}
