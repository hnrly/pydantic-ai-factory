"""Versioned factory routing and graceful draining of in-flight runs."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ..artifacts import ArtifactStore
from ..contracts import Digest, FactoryError, Name, Record, run_sync
from ..stations import Budget
from ._answer import Answer, AnswerProblem
from ._factory import Factory, FactoryDefinitionError
from ._mission import Declined, Mission, Signal
from ._runner import ApprovalRefused, OnStep, Run
from ._runtime import FactoryRuntime
from ._shape import FactoryShape, StationShape
from ._store import RunStore, Store


class UnknownFactoryVersion(FactoryError):
    """A run belongs to a factory digest this :class:`VersionedFactory` does not hold."""


class ShapeDiff(Record):
    """Compatibility diff between two :class:`FactoryShape` versions."""

    old_version: Name
    new_version: Name
    old_digest: Digest
    new_digest: Digest
    compatible: bool
    added_stations: tuple[Name, ...] = ()
    removed_stations: tuple[Name, ...] = ()
    changed_stations: tuple[Name, ...] = ()
    breaking_reasons: tuple[str, ...] = ()


def compare_shapes(old: FactoryShape, new: FactoryShape) -> ShapeDiff:
    """Compare two :class:`FactoryShape` records and classify compatibility.

    A change is compatible when the factory keeps its name, every existing station keeps
    its relative order and input/output types, and any new stations are appended
    downstream. Removing or reordering a station, renaming the factory, or changing an
    existing station's input/output type is a breaking shape change: in-flight runs must
    drain on the old version via :class:`VersionedFactory`.
    """
    breaking: list[str] = []
    if old.name != new.name:
        breaking.append(f"factory renamed from {old.name!r} to {new.name!r}")

    old_by_name: dict[str, StationShape] = {s.name: s for s in old.stations}
    new_by_name: dict[str, StationShape] = {s.name: s for s in new.stations}
    old_names = [s.name for s in old.stations]
    new_names = [s.name for s in new.stations]

    removed = tuple(name for name in old_names if name not in new_by_name)
    added = tuple(name for name in new_names if name not in old_by_name)
    for name in removed:
        breaking.append(f"station {name!r} was removed")

    shared_in_old = [name for name in old_names if name in new_by_name]
    shared_in_new = [name for name in new_names if name in old_by_name]
    if shared_in_old != shared_in_new:
        breaking.append("existing stations were reordered")

    if not removed and new_names[: len(old_names)] != old_names:
        inserted = [name for name in added if new_names.index(name) < len(old_names)]
        for name in inserted:
            breaking.append(f"station {name!r} was inserted before an existing station")

    changed: list[str] = []
    for name in shared_in_old:
        before = old_by_name[name]
        after = new_by_name[name]
        if before.input != after.input:
            breaking.append(
                f"station {name!r} input type changed from {before.input} to {after.input}"
            )
        if before.output != after.output:
            breaking.append(
                f"station {name!r} output type changed from {before.output} to {after.output}"
            )
        if before != after:
            changed.append(name)

    return ShapeDiff(
        old_version=old.version,
        new_version=new.version,
        old_digest=old.digest,
        new_digest=new.digest,
        compatible=not breaking,
        added_stations=added,
        removed_stations=removed,
        changed_stations=tuple(changed),
        breaking_reasons=tuple(breaking),
    )


class VersionDrainStatus(Record):
    """Active run counts for one factory version in a :class:`VersionedFactory`."""

    version: Name
    digest: Digest
    active: bool
    running: int = 0
    waiting: int = 0
    can_retire: bool = False


class DrainReport(Record):
    """Snapshot of how many in-flight runs remain on each version of a factory."""

    factory: Name
    current_version: Name
    current_digest: Digest
    versions: tuple[VersionDrainStatus, ...]

    @property
    def drained(self) -> bool:
        """True once every previous version has zero running or waiting runs."""
        return all(v.can_retire for v in self.versions if not v.active)

    @property
    def retiring_runs(self) -> int:
        """Total running and waiting runs still pinned to previous versions."""
        return sum(v.running + v.waiting for v in self.versions if not v.active)


@dataclass(frozen=True)
class VersionedFactory:
    """Routes new runs to ``current`` while draining in-flight runs on their pinned version.

    When a factory's shape changes, existing waiting or running runs carry the
    ``factory_digest`` of the version that started them. Wrapping ``current`` and any
    ``previous`` versions in a :class:`VersionedFactory` lets operators deploy the new
    version immediately:

    * :meth:`run` and :meth:`intake` always use ``current``.
    * :meth:`resume`, :meth:`check`, and :meth:`abandon` look up the exact version whose
      ``digest`` matches ``run.factory_digest`` so in-flight runs finish cleanly on their
      pinned :class:`FactoryShape`.
    * :meth:`drain_status` reports how many active runs remain on each older version so
      operators know when an old version can be retired.
    """

    current: Factory
    previous: tuple[Factory, ...] = ()

    def __init__(
        self,
        current: Factory,
        *,
        previous: Sequence[Factory] = (),
    ) -> None:
        prev_tuple = tuple(previous)
        object.__setattr__(self, "current", current)
        object.__setattr__(self, "previous", prev_tuple)
        findings: list[str] = []
        if not isinstance(current, Factory):  # pyright: ignore[reportUnnecessaryIsInstance]
            findings.append(f"current must be a Factory, not {current!r}")
        seen_digests: dict[str, str] = {}
        if isinstance(current, Factory):  # pyright: ignore[reportUnnecessaryIsInstance]
            seen_digests[current.digest] = current.version
        for item in prev_tuple:
            if not isinstance(item, Factory):  # pyright: ignore[reportUnnecessaryIsInstance]
                findings.append(f"every previous entry must be a Factory, not {item!r}")
                continue
            if isinstance(current, Factory) and item.name != current.name:  # pyright: ignore[reportUnnecessaryIsInstance]
                findings.append(
                    f"previous factory {item.name!r} does not match current name {current.name!r}"
                )
            if item.digest in seen_digests:
                findings.append(
                    f"duplicate factory digest {item.digest} (versions "
                    f"{seen_digests[item.digest]!r} and {item.version!r})"
                )
            else:
                seen_digests[item.digest] = item.version
        if findings:
            label = current.name if isinstance(current, Factory) else repr(current)  # pyright: ignore[reportUnnecessaryIsInstance]
            raise FactoryDefinitionError(f"versioned factory {label!r}", findings)

    @property
    def name(self) -> str:
        """The factory name shared by all versions."""
        return self.current.name

    @property
    def version(self) -> str:
        """The active version string."""
        return self.current.version

    @property
    def digest(self) -> str:
        """The digest of ``current``."""
        return self.current.digest

    def shape(self) -> FactoryShape:
        """The :class:`FactoryShape` of ``current``."""
        return self.current.shape()

    @property
    def versions(self) -> tuple[Factory, ...]:
        """All registered versions, ``current`` first followed by ``previous``."""
        return (self.current, *self.previous)

    def factory_for(self, run: Run) -> Factory:
        """Return the exact :class:`Factory` version that owns ``run``.

        Raises :class:`UnknownFactoryVersion` if no registered version matches
        ``run.factory_digest``.
        """
        for candidate in self.versions:
            if candidate.digest == run.factory_digest:
                return candidate
        known = ", ".join(f"{f.version} ({f.digest[:19]})" for f in self.versions)
        raise UnknownFactoryVersion(
            f"run {run.run_id!r} belongs to factory digest {run.factory_digest} "
            f"(version {run.factory_version!r}), which is not registered in "
            f"{self.name!r}; known versions: {known}"
        )

    def diff_from(self, older: Factory) -> ShapeDiff:
        """Compare ``older`` against ``current``."""
        return compare_shapes(older.shape(), self.current.shape())

    async def run(
        self,
        input: Any,
        *,
        store: Store,
        deps: Any = None,
        run_id: str | None = None,
        on_step: OnStep | None = None,
        budget: Budget | None = None,
        tenant: str | None = None,
        tags: Sequence[str] = (),
        runtime: FactoryRuntime | None = None,
    ) -> Run:
        """Start a new run on ``current``."""
        return await self.current.run(
            input,
            store=store,
            deps=deps,
            run_id=run_id,
            on_step=on_step,
            budget=budget,
            tenant=tenant,
            tags=tags,
            runtime=runtime,
        )

    def run_sync(
        self,
        input: Any,
        *,
        store: Store,
        deps: Any = None,
        run_id: str | None = None,
        on_step: OnStep | None = None,
        budget: Budget | None = None,
        tenant: str | None = None,
        tags: Sequence[str] = (),
        runtime: FactoryRuntime | None = None,
    ) -> Run:
        """Start a new run on ``current``, from code that is not async."""
        return run_sync(
            self.run(
                input,
                store=store,
                deps=deps,
                run_id=run_id,
                on_step=on_step,
                budget=budget,
                tenant=tenant,
                tags=tags,
                runtime=runtime,
            )
        )

    async def intake(
        self, signals: Sequence[Signal[Any]], *, store: ArtifactStore
    ) -> Mission | Declined:
        """Show signals to ``current``."""
        return await self.current.intake(signals, store=store)

    def intake_sync(
        self, signals: Sequence[Signal[Any]], *, store: ArtifactStore
    ) -> Mission | Declined:
        """Show signals to ``current``, from code that is not async."""
        return run_sync(self.intake(signals, store=store))

    def check(self, run: Run, answer: Answer) -> AnswerProblem | None:
        """Validate ``answer`` against the pinned version that owns ``run``."""
        try:
            target = self.factory_for(run)
        except UnknownFactoryVersion as error:
            return AnswerProblem(stale=False, reason=str(error))
        return target.check(run, answer)

    async def resume(
        self,
        answer: Answer,
        *,
        store: Store,
        deps: Any = None,
        on_step: OnStep | None = None,
        budget: Budget | None = None,
        runtime: FactoryRuntime | None = None,
    ) -> Run:
        """Resume a waiting run on the exact :class:`Factory` version that started it."""
        run = await store.get_run(answer.run_id)
        try:
            target = self.factory_for(run)
        except UnknownFactoryVersion as error:
            raise ApprovalRefused(str(error)) from error
        return await target.resume(
            answer,
            store=store,
            deps=deps,
            on_step=on_step,
            budget=budget,
            runtime=runtime,
        )

    def resume_sync(
        self,
        answer: Answer,
        *,
        store: Store,
        deps: Any = None,
        on_step: OnStep | None = None,
        budget: Budget | None = None,
        runtime: FactoryRuntime | None = None,
    ) -> Run:
        """Resume a waiting run on its pinned version, from code that is not async."""
        return run_sync(
            self.resume(
                answer,
                store=store,
                deps=deps,
                on_step=on_step,
                budget=budget,
                runtime=runtime,
            )
        )

    async def abandon(
        self,
        run: Run,
        *,
        store: Store,
        by: str,
        reason: str,
    ) -> Run:
        """Abandon an in-flight run using its pinned version."""
        target = self.factory_for(run)
        return await target.abandon(run, store=store, by=by, reason=reason)

    def abandon_sync(
        self,
        run: Run,
        *,
        store: Store,
        by: str,
        reason: str,
    ) -> Run:
        """Abandon an in-flight run, from code that is not async."""
        return run_sync(self.abandon(run, store=store, by=by, reason=reason))

    async def drain_status(self, store: RunStore) -> DrainReport:
        """Count active (running and waiting) runs per registered version in ``store``."""
        page_size = 1000
        running_counts: dict[str, int] = {f.digest: 0 for f in self.versions}
        waiting_counts: dict[str, int] = {f.digest: 0 for f in self.versions}
        cursor: dict[str, Any] = {}
        while True:
            page = await store.list_runs(
                factory=self.name,
                outcome=("running", "waiting"),
                limit=page_size,
                **cursor,
            )
            for run in page:
                if run.factory_digest not in running_counts:
                    continue
                if run.outcome == "running":
                    running_counts[run.factory_digest] += 1
                elif run.outcome == "waiting":
                    waiting_counts[run.factory_digest] += 1
            if len(page) < page_size:
                break
            last = page[-1]
            cursor = {"updated_before": last.updated_at, "before_run_id": last.run_id}

        statuses: list[VersionDrainStatus] = []
        for idx, factory in enumerate(self.versions):
            is_current = idx == 0
            running = running_counts[factory.digest]
            waiting = waiting_counts[factory.digest]
            statuses.append(
                VersionDrainStatus(
                    version=factory.version,
                    digest=factory.digest,
                    active=is_current,
                    running=running,
                    waiting=waiting,
                    can_retire=(not is_current and running == 0 and waiting == 0),
                )
            )
        return DrainReport(
            factory=self.name,
            current_version=self.current.version,
            current_digest=self.current.digest,
            versions=tuple(statuses),
        )

    def drain_status_sync(self, store: RunStore) -> DrainReport:
        """Count active runs per registered version, from code that is not async."""
        return run_sync(self.drain_status(store))
