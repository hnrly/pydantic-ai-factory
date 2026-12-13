"""FactoryRuntime: the execution seam between a Factory declaration and how it runs."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from pydantic_ai.messages import ModelMessage
from pydantic_ai_harness.step_persistence import (
    StepPersistence,
    StepStore,
    ToolEffectRecord,
    continue_run,
)

from ..stations import AgentCallContext, AgentCapabilityHook, AgentHistoryHook, Budget
from ._answer import Answer
from ._runner import (
    CannotRecover,
    OnStep,
    Run,
    abandon_run,
    recover_factory,
    resume_factory,
    run_factory,
)
from ._store import Store

if TYPE_CHECKING:
    from ._factory import Factory
    from ._runtime_dispatcher import RuntimeDispatcher


class UnresolvedToolEffectsError(CannotRecover):
    """A crashed agent call has tool effects whose outcome was not settled before crash.

    Pydantic AI Harness ``StepPersistence`` records tool effects before and after execution
    but does not automatically retry interrupted side-effecting tools. Inspect ``effects``
    or pass ``allow_interrupted=True`` when the tools are idempotent and safe to replay.
    """

    def __init__(
        self,
        run_id: str,
        step_id: str,
        effects: Sequence[ToolEffectRecord],
    ) -> None:
        self.run_id = run_id
        self.step_run_id = step_id
        self.effects = tuple(effects)
        tools = ", ".join(effect.tool_name for effect in self.effects)
        super().__init__(
            f"run {run_id!r} has {len(self.effects)} unresolved tool effect(s) "
            f"in {step_id!r} ({tools}); pass allow_interrupted=True to continue anyway"
        )


def step_run_id(
    run_id: str,
    station: str,
    attempt: int,
    call_index: int,
    agent_name: str,
) -> str:
    """Stable ``StepPersistence`` run identifier for one agent call inside a station attempt."""
    return f"{run_id}__{station}__{attempt}__{call_index}__{agent_name}"


def step_persistence_hook(
    step_store: StepStore,
    *,
    recovery: bool = False,
) -> AgentCapabilityHook:
    """Return an :data:`AgentCapabilityHook` that attaches Harness ``StepPersistence``."""

    def _hook(call: AgentCallContext) -> tuple[StepPersistence, ...]:
        base = step_run_id(
            call.run_id, call.station, call.attempt, call.call_index, call.agent_name
        )
        sid = f"{base}__rec_{uuid.uuid4().hex[:8]}" if recovery else base
        return (
            StepPersistence(
                store=step_store,
                agent_name=call.agent_name,
                run_id=sid,
                parent_run_id=call.run_id,
                metadata={
                    "factory_run_id": call.run_id,
                    "station": call.station,
                    "attempt": str(call.attempt),
                    "call_index": str(call.call_index),
                    "agent": call.agent_name,
                },
            ),
        )

    return _hook


def _recovery_history_hook(
    step_store: StepStore,
    *,
    allow_interrupted: bool,
) -> AgentHistoryHook:
    """Return an :data:`AgentHistoryHook` that restores settled turns via ``continue_run``."""

    async def _hook(call: AgentCallContext) -> Sequence[ModelMessage] | None:
        base = step_run_id(
            call.run_id, call.station, call.attempt, call.call_index, call.agent_name
        )
        candidates = [
            rec
            for rec in await step_store.list_runs(parent_run_id=call.run_id)
            if rec.run_id == base or rec.run_id.startswith(f"{base}__rec_")
        ]
        if not candidates:
            return None
        latest_id = candidates[-1].run_id
        if not allow_interrupted:
            unresolved = await step_store.list_unresolved_tool_effects(run_id=latest_id)
            if unresolved:
                raise UnresolvedToolEffectsError(call.run_id, latest_id, unresolved)
        if (
            await step_store.latest_snapshot(
                run_id=latest_id, include_interrupted=allow_interrupted
            )
            is None
        ):
            return None
        messages = await continue_run(
            step_store,
            run_id=latest_id,
            include_interrupted=allow_interrupted,
        )
        return messages or None

    return _hook


async def recover_run(
    factory: Factory,
    run_id: str,
    *,
    store: Store,
    step_store: StepStore | None = None,
    deps: Any = None,
    on_step: OnStep | None = None,
    budget: Budget | None = None,
    allow_interrupted: bool = False,
) -> Run:
    """Recover a ``"running"`` run after a local process crash.

    When ``step_store`` is supplied, settled agent turns persisted by Pydantic AI Harness
    ``StepPersistence`` are restored via ``continue_run()`` before re-running the
    interrupted station, and new turns continue persisting to ``step_store``.
    """
    cap_hook = step_persistence_hook(step_store, recovery=True) if step_store is not None else None
    hist_hook = (
        _recovery_history_hook(step_store, allow_interrupted=allow_interrupted)
        if step_store is not None
        else None
    )
    if step_store is not None and not allow_interrupted:
        for child in await step_store.list_runs(parent_run_id=run_id):
            unresolved = await step_store.list_unresolved_tool_effects(run_id=child.run_id)
            if unresolved:
                raise UnresolvedToolEffectsError(run_id, child.run_id, unresolved)
    return await recover_factory(
        factory,
        run_id,
        store=store,
        deps=deps,
        on_step=on_step,
        budget=budget,
        capability_hook=cap_hook,
        history_hook=hist_hook,
    )


@runtime_checkable
class FactoryRuntime(Protocol):
    """Execution seam separating a frozen :class:`Factory` declaration from how it runs.

    :class:`InProcessRuntime` is the default in-process implementation. Durable execution
    backends (Temporal, DBOS, Prefect) implement this protocol without changing any
    station, gate, methodology, or factory definition.
    """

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
        """Start a new run of ``factory`` on ``input``."""
        ...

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
        """Resume a waiting run with a person's ``answer``."""
        ...

    async def status(self, run_id: str, *, store: Store) -> Run:
        """Read the current persisted :class:`Run` record for ``run_id``."""
        ...

    async def cancel(
        self,
        factory: Factory,
        run_id: str,
        *,
        store: Store,
        reason: str,
        by: str,
    ) -> Run:
        """Cancel / abandon a run that can no longer finish."""
        ...


@dataclass(frozen=True)
class InProcessRuntime:
    """Default in-process :class:`FactoryRuntime` backed by the core runner.

    Pass ``step_store`` (such as ``FileStepStore`` or ``SqliteStepStore`` from
    ``pydantic_ai_harness.step_persistence``) to attach Harness ``StepPersistence`` to
    every agent call for zero-engine local crash recovery via :meth:`recover`.
    """

    step_store: StepStore | None = None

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
        """Run ``factory`` in the current process."""
        cap_hook = step_persistence_hook(self.step_store) if self.step_store is not None else None
        return await run_factory(
            factory,
            input,
            store=store,
            deps=deps,
            run_id=run_id,
            on_step=on_step,
            budget=budget,
            capability_hook=cap_hook,
            tenant=tenant,
            tags=tags,
        )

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
        """Resume a waiting run in the current process."""
        cap_hook = (
            step_persistence_hook(self.step_store, recovery=True)
            if self.step_store is not None
            else None
        )
        return await resume_factory(
            factory,
            answer,
            store=store,
            deps=deps,
            on_step=on_step,
            budget=budget,
            capability_hook=cap_hook,
        )

    async def recover(
        self,
        factory: Factory,
        run_id: str,
        *,
        store: Store,
        deps: Any = None,
        on_step: OnStep | None = None,
        budget: Budget | None = None,
        allow_interrupted: bool = False,
    ) -> Run:
        """Recover a ``"running"`` run after a local process crash."""
        return await recover_run(
            factory,
            run_id,
            store=store,
            step_store=self.step_store,
            deps=deps,
            on_step=on_step,
            budget=budget,
            allow_interrupted=allow_interrupted,
        )

    async def status(self, run_id: str, *, store: Store) -> Run:
        """Return the stored :class:`Run` record for ``run_id``."""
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
        """Abandon ``run_id`` via the factory's store-backed abandon path."""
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
        background: bool = True,
    ) -> RuntimeDispatcher:
        """Return a :class:`RuntimeDispatcher` backed by this :class:`InProcessRuntime`."""
        from ._runtime_dispatcher import RuntimeDispatcher

        return RuntimeDispatcher(
            self,
            factory,
            store=store,
            deps=deps,
            on_step=on_step,
            budget=budget,
            background=background,
        )
