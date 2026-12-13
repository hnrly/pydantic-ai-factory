"""FactoryRuntime: the execution seam between a Factory declaration and how it runs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from ..stations import Budget
from ._answer import Answer
from ._runner import OnStep, Run, abandon_run, resume_factory, run_factory
from ._store import Store

if TYPE_CHECKING:
    from ._factory import Factory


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
    """Default in-process :class:`FactoryRuntime` backed by the core runner."""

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
    ) -> Run:
        """Run ``factory`` in the current process."""
        return await run_factory(
            factory,
            input,
            store=store,
            deps=deps,
            run_id=run_id,
            on_step=on_step,
            budget=budget,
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
        return await resume_factory(
            factory,
            answer,
            store=store,
            deps=deps,
            on_step=on_step,
            budget=budget,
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
