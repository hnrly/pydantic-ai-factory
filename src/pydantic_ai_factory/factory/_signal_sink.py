"""Runtime-agnostic SignalSink protocol, receipts, and in-process implementation."""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from ..contracts import Name, Record
from ._goal import Accept, Declined, Goal, Signal

if TYPE_CHECKING:
    from ._dispatch import Dispatcher
    from ._factory import Factory
    from ._runtime import FactoryRuntime
    from ._store import Store

SignalTransport = Literal["in_process", "temporal_signal", "dbos_workflow"]
"""Which transport durably accepted a signal."""


class SignalReceipt(Record):
    """Confirmation that a :class:`SignalSink` accepted a signal for intake."""

    signal_id: str
    transport: SignalTransport
    target_id: str
    duplicate: bool = False
    decision: Goal | Declined | None = None
    run_id: Name | None = None
    job_id: str | None = None


@runtime_checkable
class SignalSink(Protocol):
    """Runtime-agnostic destination for external :class:`Signal`s.

    Event adapters (webhooks, GitHub, Slack, cron) parse and verify incoming events
    into typed ``Signal``s, then hand them to a ``SignalSink``. The sink decides how
    the signal reaches the factory's intake — directly in-process, via Temporal
    Signal-With-Start into ``FactoryIntakeWorkflow``, or via a DBOS workflow.
    """

    async def deliver(
        self,
        signal: Signal[Any],
        *,
        scope_key: str = "default",
        idempotency_key: str | None = None,
    ) -> SignalReceipt:
        """Durably deliver ``signal`` for intake and return a :class:`SignalReceipt`."""
        ...


class InProcessSignalSink:
    """In-process :class:`SignalSink` backed directly by ``Factory.intake`` and ``Store``.

    Suitable for local development, tests, and single-process deployments. Deduplicates
    repeated deliveries carrying the same ``idempotency_key`` in memory.
    """

    def __init__(
        self,
        factory: Factory,
        store: Store,
        *,
        dispatcher: Dispatcher | None = None,
        runtime: FactoryRuntime | None = None,
        accept: Accept | None = None,
        start_run: bool = True,
        by: str | None = None,
        deps: Any = None,
        tenant: str | None = None,
        tags: Sequence[str] = (),
    ) -> None:
        self._factory = factory
        self._store = store
        self._dispatcher = dispatcher
        self._runtime = runtime
        self._accept = accept
        self._start_run = start_run
        self._by = by
        self._deps = deps
        self._tenant = tenant
        self._tags = tuple(tags)
        self._seen: dict[str, SignalReceipt] = {}

    async def deliver(
        self,
        signal: Signal[Any],
        *,
        scope_key: str = "default",
        idempotency_key: str | None = None,
    ) -> SignalReceipt:
        """Deliver ``signal`` directly to ``factory.intake`` and optionally start/queue a run."""
        if idempotency_key is not None and idempotency_key in self._seen:
            return self._seen[idempotency_key].model_copy(update={"duplicate": True})

        signal_id = idempotency_key or f"sig-{uuid.uuid4().hex[:12]}"
        target_id = f"in_process:{self._factory.name}:{scope_key}"

        if self._accept is not None:
            raw = self._accept([signal])
            decision: Goal | Declined = await raw if inspect.isawaitable(raw) else raw
        else:
            decision = await self._factory.intake([signal], store=self._store)

        run_id: str | None = None
        job_id: str | None = None
        if isinstance(decision, Goal):
            if decision.scope_key is None and scope_key != "default":
                decision = decision.model_copy(update={"scope_key": scope_key})
            actor = self._by or f"signal:{signal.source or 'in_process'}"
            if self._dispatcher is not None:
                job = await self._dispatcher.start(decision, by=actor)
                job_id = job.job_id
                run_id = job.run_id
            elif self._start_run:
                run = await self._factory.run(
                    decision,
                    store=self._store,
                    deps=self._deps,
                    runtime=self._runtime,
                    tenant=self._tenant,
                    tags=self._tags,
                )
                run_id = run.run_id

        receipt = SignalReceipt(
            signal_id=signal_id,
            transport="in_process",
            target_id=target_id,
            decision=decision,
            run_id=run_id,
            job_id=job_id,
        )
        if idempotency_key is not None:
            self._seen[idempotency_key] = receipt
        return receipt
