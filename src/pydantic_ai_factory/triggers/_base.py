"""Core trigger protocol, errors, and signal-to-mission delivery."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal, Protocol, runtime_checkable

from ..contracts import FactoryError, Name, Record
from ..factory import (
    Accept,
    Declined,
    Dispatcher,
    Factory,
    FactoryRuntime,
    Job,
    Mission,
    Run,
    Signal,
    Store,
)

TriggerStatus = Literal["accepted", "declined", "ignored", "challenge"]
"""Outcome of handling one external event through a trigger."""


class TriggerError(FactoryError):
    """A trigger could not parse, validate, or deliver an external event."""


class TriggerSignatureError(TriggerError):
    """An incoming webhook or event failed signature or timestamp verification."""


class TriggerResult(Record):
    """What happened when a trigger handled an external event.

    - ``status="ignored"``: the event did not match the trigger's filters (no signal emitted).
    - ``status="challenge"``: an integration handshake (such as Slack ``url_verification``);
      ``challenge`` holds the token to echo back.
    - ``status="declined"``: the factory's intake declined the signal; ``decision`` is a
      :class:`~pydantic_ai_factory.Declined`.
    - ``status="accepted"``: intake produced a :class:`~pydantic_ai_factory.Mission` (in
      ``decision``), and optionally started a ``run`` or queued a ``job`` on a dispatcher.
    """

    trigger: Name
    status: TriggerStatus
    signal: Signal[Any] | None = None
    decision: Mission | Declined | None = None
    run: Run | None = None
    job: Job | None = None
    challenge: str | None = None


EventToMission = Callable[[Signal[Any]], Mission | Declined | Awaitable[Mission | Declined]]
"""Optional per-trigger mapper from a typed ``Signal`` to a ``Mission`` or ``Declined``."""


@runtime_checkable
class Trigger(Protocol):
    """External event source that converts incoming events into typed :class:`Signal`s."""

    @property
    def name(self) -> str:
        """Stable name identifying this trigger."""
        ...

    @property
    def source(self) -> str:
        """Default ``Signal.source`` tag emitted by this trigger."""
        ...


async def _resolve_decision(
    signal: Signal[Any],
    *,
    factory: Factory | None,
    store: Store | None,
    accept: Accept | None,
    to_mission: EventToMission | None,
) -> Mission | Declined:
    if to_mission is not None:
        raw = to_mission(signal)
        return await raw if inspect.isawaitable(raw) else raw
    if accept is not None:
        raw_accept = accept([signal])
        return await raw_accept if inspect.isawaitable(raw_accept) else raw_accept
    if factory is not None:
        if store is None:
            raise TriggerError("store is required when delivering a signal through factory.intake")
        return await factory.intake([signal], store=store)
    raise TriggerError("provide factory, accept, or to_mission to convert a signal into a Mission")


async def deliver_signal(
    trigger_name: str,
    signal: Signal[Any],
    *,
    factory: Factory | None = None,
    store: Store | None = None,
    dispatcher: Dispatcher | None = None,
    runtime: FactoryRuntime | None = None,
    accept: Accept | None = None,
    to_mission: EventToMission | None = None,
    by: str | None = None,
    start_run: bool = False,
    deps: Any = None,
    tenant: str | None = None,
    tags: Sequence[str] = (),
) -> TriggerResult:
    """Deliver a typed ``signal`` into intake, and optionally queue a job or start a run.

    When ``dispatcher`` is supplied, an accepted ``Mission`` is queued via
    ``dispatcher.start(mission, by=...)`` without running the factory in the web process.
    When ``start_run=True`` (and ``factory`` and ``store`` are supplied), the run is
    executed directly through ``factory.run(..., runtime=runtime)``.
    """
    decision = await _resolve_decision(
        signal,
        factory=factory,
        store=store,
        accept=accept,
        to_mission=to_mission,
    )
    if isinstance(decision, Declined):
        return TriggerResult(
            trigger=trigger_name,
            status="declined",
            signal=signal,
            decision=decision,
        )

    job: Job | None = None
    run: Run | None = None
    actor = by or f"trigger:{trigger_name}"

    if dispatcher is not None:
        job = await dispatcher.start(decision, by=actor)
    elif start_run:
        if factory is None or store is None:
            raise TriggerError("start_run=True requires both factory and store")
        run = await factory.run(
            decision,
            store=store,
            deps=deps,
            runtime=runtime,
            tenant=tenant,
            tags=tags,
        )

    return TriggerResult(
        trigger=trigger_name,
        status="accepted",
        signal=signal,
        decision=decision,
        run=run,
        job=job,
    )
