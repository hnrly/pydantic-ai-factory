"""RuntimeDispatcher: a Dispatcher backed directly by any FactoryRuntime."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..stations import Budget
from ._answer import Answer
from ._dispatch import AlreadyRestarted, Job, JobKind, JobNotFound, JobState
from ._mission import Mission
from ._runner import OnStep, RunConflict
from ._store import Store

if TYPE_CHECKING:
    from ._factory import Factory
    from ._runtime import FactoryRuntime


def _utc_now() -> datetime:
    return datetime.now(UTC)


class RuntimeDispatcher:
    """A :class:`Dispatcher` that delegates starts and answers to a :class:`FactoryRuntime`.

    By default (``background=True``), ``start()`` and ``answer()`` return a ``Job``
    immediately and execute ``runtime.start()`` / ``runtime.resume()`` in a tracked
    ``asyncio.Task``, updating the job's state as it progresses. Call :meth:`drain` to
    await all in-flight tasks. Pass ``background=False`` to run inline before returning.
    """

    def __init__(
        self,
        runtime: FactoryRuntime,
        factory: Factory,
        *,
        store: Store,
        deps: Any = None,
        on_step: OnStep | None = None,
        budget: Budget | None = None,
        background: bool = True,
        claim_seconds: float = 300.0,
    ) -> None:
        self._runtime = runtime
        self._factory = factory
        self._store = store
        self._deps = deps
        self._on_step = on_step
        self._budget = budget
        self._background = background
        self._claim_seconds = claim_seconds
        self._jobs: dict[str, Job] = {}
        self._restarts: dict[str, str] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._active_jobs: set[str] = set()

    @property
    def runtime(self) -> FactoryRuntime:
        """The underlying :class:`FactoryRuntime`."""
        return self._runtime

    async def start(
        self,
        mission: Mission,
        *,
        by: str,
        restart_of: str | None = None,
    ) -> Job:
        """Queue a new run of ``mission`` on the runtime and return its :class:`Job`."""
        if restart_of is not None:
            if restart_of in self._restarts:
                raise AlreadyRestarted(
                    f"run {restart_of!r} was already restarted as {self._restarts[restart_of]!r}"
                )
            now = _utc_now()
            for job_id, existing in list(self._jobs.items()):
                if existing.run_id == restart_of and existing.state in ("queued", "claimed"):
                    self._jobs[job_id] = existing.model_copy(
                        update={
                            "state": "failed",
                            "error": "Started again",
                            "updated_at": now,
                            "claimed_until": None,
                        }
                    )

        now = _utc_now()
        job_id = f"job-{uuid.uuid4().hex[:12]}"
        run_id = f"run-{uuid.uuid4().hex[:12]}"
        job = Job(
            job_id=job_id,
            run_id=run_id,
            kind="start",
            state="queued",
            by=by,
            mission=mission,
            restart_of=restart_of,
            created_at=now,
            updated_at=now,
        )
        self._jobs[job_id] = job
        if restart_of is not None:
            self._restarts[restart_of] = run_id

        if self._background:
            self._spawn(self._run_start(job_id, run_id, mission))
            return self._jobs[job_id]
        await self._run_start(job_id, run_id, mission)
        return self._jobs[job_id]

    async def answer(self, answer: Answer) -> Job:
        """Queue ``answer`` to resume its waiting run on the runtime."""
        now = _utc_now()
        job_id = f"job-{uuid.uuid4().hex[:12]}"
        job = Job(
            job_id=job_id,
            run_id=answer.run_id,
            kind="answer",
            state="queued",
            by=answer.by,
            answer=answer,
            created_at=now,
            updated_at=now,
        )
        self._jobs[job_id] = job

        if self._background:
            self._spawn(self._run_answer(job_id, answer))
            return self._jobs[job_id]
        await self._run_answer(job_id, answer)
        return self._jobs[job_id]

    def _fresh(self, item: Job) -> Job:
        if item.state == "claimed" and item.job_id in self._active_jobs:
            return item.model_copy(
                update={"claimed_until": _utc_now() + timedelta(seconds=self._claim_seconds)}
            )
        return item

    async def job(self, job_id: str) -> Job:
        """Return the :class:`Job` with ``job_id``, or raise :class:`JobNotFound`."""
        found = self._jobs.get(job_id)
        if found is None:
            raise JobNotFound(f"no job with id {job_id!r}")
        return self._fresh(found)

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
        """List jobs newest change first, matching the :class:`Dispatcher` contract."""
        items = [self._fresh(item) for item in self._jobs.values()]
        if latest_per_run:
            by_run: dict[str, Job] = {}
            for candidate in items:
                if candidate.refused:
                    continue
                prev = by_run.get(candidate.run_id)
                if prev is None or candidate.created_at >= prev.created_at:
                    by_run[candidate.run_id] = candidate
            items = list(by_run.values())

        states: set[str] | None = None
        if state is not None:
            states = {state} if isinstance(state, str) else set(state)

        restart_filter: set[str] | None = None
        if restart_of is not None:
            restart_filter = {restart_of} if isinstance(restart_of, str) else set(restart_of)

        run_filter: set[str] | None = None
        if run_id is not None:
            run_filter = {run_id} if isinstance(run_id, str) else set(run_id)

        filtered: list[Job] = []
        for item in items:
            if kind is not None and item.kind != kind:
                continue
            if states is not None and item.state not in states:
                continue
            if updated_after is not None and item.updated_at <= updated_after:
                continue
            if updated_before is not None and item.updated_at >= updated_before:
                continue
            if restart_filter is not None and (
                item.restart_of is None or item.restart_of not in restart_filter
            ):
                continue
            if run_filter is not None and item.run_id not in run_filter:
                continue
            filtered.append(item)

        filtered.sort(key=lambda j: (j.updated_at, j.created_at), reverse=True)
        return filtered[:limit]

    async def drain(self) -> None:
        """Await all in-flight background runtime tasks."""
        while self._tasks:
            batch = list(self._tasks)
            await asyncio.gather(*batch, return_exceptions=True)

    def _spawn(self, coro: Any) -> None:
        task: asyncio.Task[None] = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _mark_claimed(self, job_id: str) -> None:
        now = _utc_now()
        self._active_jobs.add(job_id)
        self._jobs[job_id] = self._jobs[job_id].model_copy(
            update={
                "state": "claimed",
                "updated_at": now,
                "claimed_until": now + timedelta(seconds=self._claim_seconds),
            }
        )

    def _mark_done(self, job_id: str) -> None:
        self._active_jobs.discard(job_id)
        now = _utc_now()
        self._jobs[job_id] = self._jobs[job_id].model_copy(
            update={"state": "done", "updated_at": now, "claimed_until": None}
        )

    def _mark_failed(self, job_id: str, error: Exception, *, refused: bool = False) -> None:
        self._active_jobs.discard(job_id)
        now = _utc_now()
        self._jobs[job_id] = self._jobs[job_id].model_copy(
            update={
                "state": "failed",
                "error": str(error) or type(error).__name__,
                "refused": refused,
                "updated_at": now,
                "claimed_until": None,
            }
        )

    async def _run_start(self, job_id: str, run_id: str, mission: Mission) -> None:
        self._mark_claimed(job_id)
        try:
            await self._runtime.start(
                self._factory,
                mission,
                store=self._store,
                deps=self._deps,
                run_id=run_id,
                on_step=self._on_step,
                budget=self._budget,
            )
        except Exception as error:
            self._mark_failed(job_id, error)
            return
        finally:
            self._active_jobs.discard(job_id)
        self._mark_done(job_id)

    async def _run_answer(self, job_id: str, answer: Answer) -> None:
        self._mark_claimed(job_id)
        try:
            await self._runtime.resume(
                self._factory,
                answer,
                store=self._store,
                deps=self._deps,
                on_step=self._on_step,
                budget=self._budget,
            )
        except RunConflict as error:
            self._mark_failed(job_id, error, refused=True)
            return
        except Exception as error:
            self._mark_failed(job_id, error)
            return
        finally:
            self._active_jobs.discard(job_id)
        self._mark_done(job_id)


def runtime_dispatcher(
    runtime: FactoryRuntime,
    factory: Factory,
    *,
    store: Store,
    deps: Any = None,
    on_step: OnStep | None = None,
    budget: Budget | None = None,
    background: bool = True,
) -> RuntimeDispatcher:
    """Wrap any :class:`FactoryRuntime` as a :class:`Dispatcher` for ``board_app`` or triggers."""
    return RuntimeDispatcher(
        runtime,
        factory,
        store=store,
        deps=deps,
        on_step=on_step,
        budget=budget,
        background=background,
    )
