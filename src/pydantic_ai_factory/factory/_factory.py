"""Factories: the ordered stations that work moves through, with bounded rework."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, cast

from pydantic_ai.agent import AbstractAgent

from .._methodology import Methodology
from ..artifacts import Artifact, ArtifactRef, ArtifactStore
from ..contracts import DefinitionError, check_name, digest_of, run_sync
from ..gates import Evidence, Gate
from ..stations import Budget, Checkpoint, Escalate, Station, StationContext
from ..stations._station import type_name
from ._answer import Answer, AnswerProblem, Approve, Reply, reply_problem
from ._mission import Accept, Declined, IntakeError, Mission, Signal, signal_artifact
from ._runner import (
    OnStep,
    Run,
    abandon_run,
    ahead_reason,
    resume_factory,
    run_factory,
    stale_reason,
)
from ._runtime import FactoryRuntime
from ._shape import FactoryShape, described, shape_of
from ._store import RunConflict, RunNotFound, Store

OnLimit = Literal["halt", "continue", "escalate"]
RouteChooser = Callable[[Artifact[Any], Evidence], Station[Any, Any] | None]


class FactoryDefinitionError(DefinitionError):
    """A factory was declared in a way that cannot work."""


@dataclass(frozen=True)
class Rework:
    """Send failed work back, a fixed number of times.

    When ``station`` fails its gate, the work goes back to ``to`` and runs forward again
    from there. ``to`` defaults to ``station`` itself. ``limit`` is how many times that
    may happen in one run; it is not reset when another rule sends the work back past
    this station. When the limit is reached, the run halts; with ``on_limit="continue"``
    it carries on to the next station, and with ``"escalate"`` it waits for a person.
    """

    station: Station[Any, Any]
    to: Station[Any, Any] | None = None
    limit: int = 1
    on_limit: OnLimit = "halt"
    identical_failure_limit: int | None = None

    @property
    def target(self) -> Station[Any, Any]:
        """Where work goes back to: ``to``, or the failing station itself."""
        return self.station if self.to is None else self.to


@dataclass(frozen=True)
class Route:
    """Deterministic forward branch after ``from_`` completes.

    ``choose`` is plain code over ``(output, evidence)`` returning one of the statically
    declared ``targets``, or ``None`` to end the run when ``allow_end=True``. Declaring
    ``targets`` statically lets :class:`Factory` validate every handoff type and forward
    order at declaration time.
    """

    from_: Station[Any, Any]
    choose: RouteChooser
    targets: tuple[Station[Any, Any], ...] = ()
    allow_end: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "targets", tuple(self.targets))


@dataclass(frozen=True)
class Factory:
    """A named, ordered list of stations, with the rules for sending work back.

    The order is the route. Each station's output is the next station's input, so their
    types must line up. A badly formed factory is refused when it is declared, with
    every finding at once.

    ``accept`` reads signals and returns a :class:`Mission`, or :class:`Declined`.
    :meth:`intake` calls it.

    A factory is a declaration. It holds no runs, no store and no other live state:
    :meth:`run` takes what one run needs and returns a record of it.
    """

    name: str
    stations: tuple[Station[Any, Any], ...]
    rework: tuple[Rework, ...] = ()
    routes: tuple[Route, ...] = ()
    accept: Accept | None = None
    version: str = "0"
    budget: Budget | None = None

    def __init__(
        self,
        name: str,
        stations: list[Station[Any, Any]] | tuple[Station[Any, Any], ...],
        *,
        rework: list[Rework] | tuple[Rework, ...] = (),
        routes: list[Route] | tuple[Route, ...] = (),
        accept: Accept | None = None,
        version: str = "0",
        budget: Budget | None = None,
    ) -> None:
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "stations", tuple(stations))
        object.__setattr__(self, "rework", tuple(rework))
        object.__setattr__(self, "routes", tuple(routes))
        object.__setattr__(self, "accept", accept)
        object.__setattr__(self, "version", version)
        object.__setattr__(self, "budget", budget)
        findings = self._findings()
        if accept is not None and not callable(accept):
            findings.append(f"accept must be a function that reads signals, not {accept!r}")
        if budget is not None and not isinstance(budget, Budget):  # pyright: ignore[reportUnnecessaryIsInstance]
            findings.append(f"budget must be a Budget, not {budget!r}")
        if findings:
            raise FactoryDefinitionError(f"factory {name!r}", findings)

    def index_of(self, station: str) -> int:
        """Return the position of the station called ``station``."""
        return [s.name for s in self.stations].index(station)

    def rework_for(self, station: str) -> Rework | None:
        """Return the rework rule that applies when the station ``station`` fails, if any."""
        return next((rule for rule in self.rework if rule.station.name == station), None)

    def route_for(self, station: str) -> Route | None:
        """Return the forward route rule declared for ``station``, if any."""
        return next((route for route in self.routes if route.from_.name == station), None)

    def as_station(
        self,
        *,
        name: str | None = None,
        gate: Gate[Any] | None = None,
        approval: bool | Checkpoint = False,
        version: str | None = None,
        budget: Budget | None = None,
    ) -> Station[Any, Any]:
        """Mount this factory as a single :class:`Station` inside an outer factory.

        The station takes this factory's first station input type and returns its last
        station output type. Each sub-run is recorded as evidence on the outer station
        and contributes its usage to the outer run's :attr:`Run.usage`.
        """
        station_name = self.name if name is None else name
        station_version = self.version if version is None else version
        first = self.stations[0]
        last = self.stations[-1]
        sub_factory = self

        async def _run_sub_factory(ctx: StationContext[Any], item: Any) -> Any:
            session = ctx._session  # pyright: ignore[reportPrivateUsage]
            sub_store: Store = (
                cast(Store, session.store)
                if hasattr(session.store, "put_run") and hasattr(session.store, "get_run")
                else _ArtifactBackedStore(session.store)
            )
            sub_run = await sub_factory.run(
                item,
                store=sub_store,
                deps=ctx.deps,
                run_id=f"{ctx.run_id}:{station_name}:{ctx.attempt}",
                budget=budget or sub_factory.budget or session.budget,
            )
            session.usage = session.usage + sub_run.usage
            await ctx.record(sub_run.model_dump(mode="json"), type=f"SubRun:{sub_factory.name}")
            if sub_run.outcome == "waiting":
                raise Escalate(
                    f"sub-factory {sub_factory.name!r} is waiting at {sub_run.stopped_at!r}"
                )
            if sub_run.outcome != "passed" or sub_run.output_ref is None:
                raise RuntimeError(
                    f"sub-factory {sub_factory.name!r} ended with outcome {sub_run.outcome!r} "
                    f"at {sub_run.stopped_at!r}"
                )
            output = await sub_store.get(sub_run.output_ref, last.output_type)
            return output.payload

        return Station(
            name=station_name,
            function=_run_sub_factory,
            input_type=first.input_type,
            output_type=last.output_type,
            gate=gate,
            version=station_version,
            agents=(),
            approval=approval,
            budget=budget or self.budget,
        )

    def agents(self) -> dict[str, tuple[AbstractAgent[Any, Any], ...]]:
        """Every agent each station may run, by station name, before anything runs."""
        return {station.name: station.agents for station in self.stations}

    def methodologies(self) -> dict[str, tuple[Methodology, ...]]:
        """Every methodology on each station's agents, by station name, before anything runs.

        Each is the methodology object itself; its ``ref`` is the name and version
        stamped on records.
        """
        return {station.name: station.methodologies for station in self.stations}

    @property
    def digest(self) -> str:
        """A digest of the factory's shape.

        It covers the stations in order, with their versions, types, gate versions,
        agents and methodologies, and the rework rules. A run records it, so a run
        that stopped can only be resumed on a factory of the same shape.
        """
        return digest_of(described(self))

    def shape(self) -> FactoryShape:
        """What this factory looks like, as plain data: the stations and rework rules.

        It is built from the same data :attr:`digest` hashes, and carries the digest.
        """
        return shape_of(self)

    async def run(
        self,
        input: Any,
        *,
        store: Store,
        deps: Any = None,
        run_id: str | None = None,
        on_step: OnStep | None = None,
        budget: Budget | None = None,
        runtime: FactoryRuntime | None = None,
        tenant: str | None = None,
        tags: Sequence[str] = (),
    ) -> Run:
        """Run ``input`` through the stations until the work finishes or has to stop.

        ``input`` is the first station's input. When that station takes a
        :class:`Mission` or a string, a plain string becomes a mission, and a station that
        takes a string is given ``mission.as_prompt()``. The mission is stored, named by
        ``run.mission_ref``, and every artifact the run makes carries its id. When a run
        of a mission made by :meth:`intake` ends, the factory stores an outcome signal and
        names it in ``run.outcome_signal``.

        The run stops early when a station did not run, when a station fails with no
        rework left, or when a person is needed. Rework happens only after a failure. A
        station that did not run is never retried.

        The run is saved in ``store`` after every step, so it can be loaded with
        ``store.get_run`` and resumed anywhere. ``on_step`` is awaited after each save,
        for watching progress.

        The call is traced as a span named ``factory`` and the factory's name. See the
        Observability page for the spans inside it.
        """
        if runtime is not None:
            return await runtime.start(
                self,
                input,
                store=store,
                deps=deps,
                run_id=run_id,
                on_step=on_step,
                budget=budget,
                tenant=tenant,
                tags=tags,
            )
        return await run_factory(
            self,
            input,
            store=store,
            deps=deps,
            run_id=run_id,
            on_step=on_step,
            budget=budget,
            tenant=tenant,
            tags=tags,
        )

    def check(self, run: Run, answer: Answer) -> AnswerProblem | None:
        """Say why ``answer`` does not fit ``run``, without running anything.

        Returns ``None`` when the answer fits, and otherwise the first problem found, in
        this order: the answer is for another run; it was made at an earlier revision of
        the run (``stale`` is then true), or names a revision the run has not reached;
        the run is not waiting; a factory of another shape made the run; the answer
        names another station, wait or piece of work, or claims to have overridden a
        gate; its kind does not fit the wait; it approves a wait that offers no work;
        or, for a reply, there is not exactly one result for each pending tool call.
        :meth:`resume` applies the same rules.
        """
        if answer.run_id == run.run_id:
            if answer.revision < run.revision:
                return AnswerProblem(
                    stale=True, reason=stale_reason(run.run_id, answer.revision, run.revision)
                )
            if answer.revision > run.revision:
                return AnswerProblem(
                    stale=False, reason=ahead_reason(run.run_id, answer.revision, run.revision)
                )
        problem = _problem_with(self, run, answer)
        if problem is None:
            return None
        return AnswerProblem(stale=False, reason=f"run {run.run_id!r}: {problem}")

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
        """Carry on a run that is waiting for a person, with that person's answer.

        ``answer`` comes from ``run.approve``, ``run.request_changes``, ``run.reject`` or,
        when the run waits on tool calls, ``run.reply``. It names its run, so the run is
        loaded from ``store``, and can be resumed in another process. Approving moves the
        work on; on an escalation it accepts the work as it stands. Asking for changes
        sends the work back to the station once, with the note as feedback. Rejecting
        ends the run as failed. Replying hands the results to the waiting agent.

        The answer is recorded in ``run.answers``. Raises :class:`RunConflict`, changing
        nothing, if the run has moved on since the answer's revision, and
        :class:`ApprovalRefused` for any other problem :meth:`check` finds.

        The call is traced as a span of its own, in a new trace, with the same
        ``factory.run.id`` as the run that started the work.
        """
        if runtime is not None:
            return await runtime.resume(
                self,
                answer,
                store=store,
                deps=deps,
                on_step=on_step,
                budget=budget,
            )
        return await resume_factory(
            self, answer, store=store, deps=deps, on_step=on_step, budget=budget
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
        """Carry on a waiting run, from code that is not async. See :meth:`resume`."""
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

    def run_sync(
        self,
        input: Any,
        *,
        store: Store,
        deps: Any = None,
        run_id: str | None = None,
        on_step: OnStep | None = None,
        budget: Budget | None = None,
        runtime: FactoryRuntime | None = None,
        tenant: str | None = None,
        tags: Sequence[str] = (),
    ) -> Run:
        """Run ``input`` through the stations, from code that is not async. See :meth:`run`."""
        return run_sync(
            self.run(
                input,
                store=store,
                deps=deps,
                run_id=run_id,
                on_step=on_step,
                budget=budget,
                runtime=runtime,
                tenant=tenant,
                tags=tags,
            )
        )

    async def abandon(self, run: Run, *, reason: str, by: str, store: Store) -> Run:
        """End a run that is stuck, and say why. Returns the run as saved.

        Use it when the worker driving a run has died, so the run would stay
        ``"running"`` for ever. The run is saved as ``"errored"``, with ``stopped_at``
        set to the station it was at, no ``station``, and ``abandoned`` saying ``reason``,
        who ended it (``by``) and when.

        The save is a compare-and-swap on ``run.revision``, as every save is. So it
        raises :class:`RunConflict`, changing nothing, if the stored run has moved on
        since ``run`` was read, and a worker that is still driving the run gets
        :class:`RunConflict` on its next save.

        Raises :class:`CannotAbandon` if the run is not ``"running"``, or ``reason`` is
        blank. A waiting run made by a factory of the same name but another shape may
        be abandoned too, since nobody can answer it here. A run of another factory
        cannot.
        """
        return await abandon_run(self, run, reason=reason, by=by, store=store)

    def abandon_sync(self, run: Run, *, reason: str, by: str, store: Store) -> Run:
        """End a run that is stuck, from code that is not async. See :meth:`abandon`."""
        return run_sync(self.abandon(run, reason=reason, by=by, store=store))

    async def intake(
        self, signals: Sequence[Signal[Any]], *, store: ArtifactStore
    ) -> Mission | Declined:
        """Show ``signals`` to the factory's ``accept`` function and return what it decided.

        Each signal is stored first, whatever is decided. A mission that comes back
        records the refs of those signals in ``signals``, and so does a ``Declined``.
        Intake does not start a run: pass the mission to :meth:`run`.

        Raises :class:`IntakeError` if there are no signals, the factory has no
        ``accept`` function, or it returns something other than a mission or ``Declined``.
        An error raised by ``accept`` itself is passed on, and the signals stay stored.
        """
        if self.accept is None:
            raise IntakeError(f"factory {self.name!r} has no accept function; pass accept=")
        received = list(signals)
        if not received:
            raise IntakeError(f"factory {self.name!r}: intake needs at least one signal")
        strangers = [item for item in received if not isinstance(item, Signal)]  # pyright: ignore[reportUnnecessaryIsInstance]
        if strangers:
            raise IntakeError(
                f"factory {self.name!r}: intake takes signals, not "
                f"{type(strangers[0]).__name__}; wrap it in Signal(...)"
            )
        refs: tuple[ArtifactRef, ...] = tuple(
            [await store.put(signal_artifact(item)) for item in received]
        )
        decision: object = self.accept(received)
        if inspect.isawaitable(decision):
            decision = await decision
        if isinstance(decision, Mission):
            return decision.model_copy(update={"signals": refs})
        if isinstance(decision, Declined):  # pyright: ignore[reportUnnecessaryIsInstance]
            return decision.model_copy(update={"signals": refs})
        raise IntakeError(
            f"factory {self.name!r}: accept returned {type(decision).__name__}, "
            "not a Mission or Declined"
        )

    def intake_sync(
        self, signals: Sequence[Signal[Any]], *, store: ArtifactStore
    ) -> Mission | Declined:
        """Show signals to the factory, from code that is not async. See :meth:`intake`."""
        return run_sync(self.intake(signals, store=store))

    def _findings(self) -> list[str]:
        findings: list[str] = []
        for label, value in (("name", self.name), ("version", self.version)):
            problem = check_name(value)
            if problem:
                findings.append(f"the {label} {problem}")
        if not self.stations:
            findings.append("a factory needs at least one station")
        strangers = [item for item in self.stations if not isinstance(item, Station)]  # pyright: ignore[reportUnnecessaryIsInstance]
        if strangers:
            findings.append(f"every item must be a Station, not {strangers[0]!r}")
            return findings

        names = [station.name for station in self.stations]
        for name in sorted({n for n in names if names.count(n) > 1}):
            findings.append(f"station name {name!r} is used more than once")

        routed_sources = {
            route.from_.name
            for route in self.routes
            if isinstance(route, Route) and isinstance(route.from_, Station)  # pyright: ignore[reportUnnecessaryIsInstance]
        }
        for before, after in zip(self.stations, self.stations[1:], strict=False):
            if before.name in routed_sources:
                continue
            if not _hands_on(before.output_type, after.input_type):
                findings.append(
                    f"{before.name!r} hands on {type_name(before.output_type)} "
                    f"but {after.name!r} takes {type_name(after.input_type)}"
                )

        def position(station: object) -> int | None:
            return next((i for i, s in enumerate(self.stations) if s is station), None)

        seen_routes: set[int] = set()
        for route in self.routes:
            if not isinstance(route, Route):  # pyright: ignore[reportUnnecessaryIsInstance]
                findings.append(f"every route must be a Route, not {route!r}")
                continue
            label = f"route from {getattr(route.from_, 'name', route.from_)!r}"
            if not callable(route.choose):
                findings.append(f"{label}: choose must be callable, not {route.choose!r}")
            source = position(route.from_)
            if source is None:
                findings.append(f"{label}: the station is not in this factory")
                continue
            if source in seen_routes:
                findings.append(f"{label}: declared more than once")
            seen_routes.add(source)
            if not route.targets and not route.allow_end:
                findings.append(f"{label}: declare at least one target or set allow_end=True")
            for target_station in route.targets:
                target = position(target_station)
                if target is None:
                    findings.append(
                        f"{label}: target {getattr(target_station, 'name', target_station)!r} "
                        "is not in this factory"
                    )
                elif target <= source:
                    findings.append(
                        f"{label}: target {target_station.name!r} must come later in the factory "
                        "(use Rework for backward edges)"
                    )
                elif not _hands_on(route.from_.output_type, target_station.input_type):
                    findings.append(
                        f"{label}: {route.from_.name!r} hands on "
                        f"{type_name(route.from_.output_type)} "
                        f"but {target_station.name!r} takes {type_name(target_station.input_type)}"
                    )

        seen: set[int] = set()
        for rule in self.rework:
            if not isinstance(rule, Rework):  # pyright: ignore[reportUnnecessaryIsInstance]
                findings.append(f"every rework rule must be a Rework, not {rule!r}")
                continue
            label = f"rework from {getattr(rule.station, 'name', rule.station)!r}"
            if type(rule.limit) is not int or rule.limit < 1:
                findings.append(f"{label}: the limit must be a whole number, at least 1")
            if rule.on_limit not in ("halt", "continue", "escalate"):
                findings.append(f"{label}: on_limit must be 'halt', 'continue' or 'escalate'")
            if rule.identical_failure_limit is not None and (
                type(rule.identical_failure_limit) is not int or rule.identical_failure_limit < 2
            ):
                findings.append(
                    f"{label}: identical_failure_limit must be a whole number, at least 2"
                )
            source = position(rule.station)
            if source is None:
                findings.append(f"{label}: the station is not in this factory")
                continue
            if source in seen:
                findings.append(f"{label}: declared more than once")
            seen.add(source)
            target = position(rule.target)
            if target is None:
                findings.append(f"{label}: the station it sends work to is not in this factory")
            elif target > source:
                findings.append(f"{label}: {rule.target.name!r} comes later in the factory")
            if rule.station.gate is None:
                findings.append(f"{label}: the station has no gate, so it can never fail")
        return findings


def _problem_with(factory: Factory, run: Run, answer: Answer) -> str | None:
    """The first refusal ``answer`` earns, after the stale rule, in ``Factory.check``'s order."""
    if answer.run_id != run.run_id:
        return f"the answer is for run {answer.run_id!r}"
    waiting = run.waiting
    if waiting is None:
        return f"it is not waiting; its outcome is {run.outcome!r}"
    if run.factory_digest != factory.digest:
        return (
            "a factory of another shape made it, so it cannot be resumed here; "
            "resume it on the factory that started it"
        )
    if (answer.station, answer.waiting, answer.work) != (
        waiting.station,
        waiting.kind,
        waiting.artifact,
    ):
        return (
            f"the answer was made on {answer.waiting} at {answer.station!r} for "
            f"{answer.work}, but the run waits on {waiting.kind} at {waiting.station!r} "
            f"for {waiting.artifact}"
        )
    if isinstance(answer, Approve) and answer.overrode:
        return "an answer cannot say it overrode a gate; only the factory sets overrode"
    if waiting.kind == "tool-calls" and not isinstance(answer, Reply):
        return "it waits on tool calls; answer them with run.reply"
    if waiting.kind != "tool-calls" and isinstance(answer, Reply):
        return f"it waits for {waiting.kind}; use run.approve, run.request_changes or run.reject"
    if isinstance(answer, Approve) and waiting.artifact is None:
        return f"station {waiting.station!r} offered no work to accept; ask for changes or reject"
    if isinstance(answer, Reply):
        return reply_problem(waiting, answer.results)
    return None


def _hands_on(output: Any, input: Any) -> bool:
    """Whether a station's output type can be the next station's input type."""
    if input is Any or output is Any:
        return True
    if isinstance(output, type) and isinstance(input, type):
        return issubclass(output, input)
    return output == input


class _ArtifactBackedStore:
    """Minimal ``Store`` wrapping an outer ``ArtifactStore`` with in-memory run records."""

    def __init__(self, artifacts: ArtifactStore) -> None:
        self._artifacts = artifacts
        self._runs: dict[str, Run] = {}

    async def put(self, artifact: Artifact[Any]) -> ArtifactRef:
        return await self._artifacts.put(artifact)

    async def get(self, ref: ArtifactRef, payload_type: Any = None) -> Artifact[Any]:
        return await self._artifacts.get(ref, payload_type)

    async def exists(self, ref: ArtifactRef) -> bool:
        return await self._artifacts.exists(ref)

    async def put_run(self, run: Run, *, replaces: Run | None) -> None:
        existing = self._runs.get(run.run_id)
        if replaces is None:
            if existing is not None:
                raise RunConflict(f"run {run.run_id!r} already exists")
        elif existing is None or existing.revision != replaces.revision:
            raise RunConflict(f"run {run.run_id!r} moved on")
        self._runs[run.run_id] = run

    async def get_run(self, run_id: str) -> Run:
        if run_id not in self._runs:
            raise RunNotFound(f"no run {run_id!r}")
        return self._runs[run_id]

    async def list_runs(self, **kwargs: Any) -> list[Run]:
        return list(self._runs.values())
