"""The runner: moves one piece of work through a factory's stations and records every attempt."""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Self, TypeVar, cast

from pydantic import AwareDatetime, Field, model_validator
from pydantic_ai import DeferredToolResults, ToolApproved, ToolDenied

from .. import _tracing as tracing
from ..artifacts import Artifact, ArtifactRef
from ..contracts import Digest, FactoryError, Name, Record, check_name
from ..gates import Evidence
from ..stations import (
    Action,
    AgentCapabilityHook,
    AgentHistoryHook,
    Budget,
    Feedback,
    Question,
    StationInputInvalid,
    StationResult,
    UsageSummary,
    Waiting,
)
from ..stations._ask import ask_request, ask_result
from ..stations._station import coerce, recorded_as
from ._answer import Answer, Approve, Changes, Reject, Reply, reply_problem
from ._goal import FeedbackUnit, Goal, Outcome, Signal, signal_artifact
from ._store import RunConflict, Store

if TYPE_CHECKING:
    from ._factory import Factory

RunOutcome = Literal["running", "passed", "failed", "errored", "waiting"]

OnStep = Callable[["Run"], Awaitable[None]]

_A = TypeVar("_A", Approve, Changes, Reject, Reply)
_Key = TypeVar("_Key", bound=Question | Action | str)


class ApprovalRefused(FactoryError):
    """An answer could not be applied to a run, so nothing changed.

    The run is not waiting, the answer is of the wrong kind, names another wait or
    other work, or the factory's shape has changed since the run stopped.
    ``Factory.check`` says the same thing without raising.
    """


class CannotAbandon(FactoryError):
    """A run could not be abandoned, so nothing changed.

    Only a run that is still ``"running"`` can be abandoned, or a waiting run that a
    factory of the same name but another shape made, since nobody can answer it here.
    """


class CannotRecover(FactoryError):
    """A run could not be recovered from its last saved state."""


class Abandoned(Record):
    """Why a run was ended before it could finish, who ended it, and when.

    ``Factory.abandon`` records it on a run whose worker stopped part-way through.
    """

    reason: str
    by: Name
    at: AwareDatetime

    @model_validator(mode="after")
    def _says_why(self) -> Self:
        if not self.reason.strip():
            raise ValueError("an abandoned run needs a reason saying why it was ended")
        return self


RUN_SCHEMA_VERSION = 1
"""The version of the stored run format that this release writes."""


class Run(Record):
    """The record of one piece of work moving through a factory.

    ``outcome`` says how the run went: ``"passed"``, ``"failed"``, ``"errored"``, or
    ``"waiting"`` for a person. ``finished`` says whether the work reached the last
    station. ``output`` is the last station's output, once the run has finished;
    ``input_ref`` and ``output_ref`` name the artifacts that hold the input and output.

    ``waiting`` says what a person is asked. Answer with :meth:`approve`,
    :meth:`request_changes` or :meth:`reject`. When an agent asked something,
    :attr:`question` or :attr:`questions` say what, and :attr:`action` or :attr:`actions`
    what it wants to do; answer with :meth:`reply`, :meth:`allow` or :meth:`deny`. Pass
    the answer to ``Factory.resume``.

    ``steps`` holds one result per attempt, in order, and ``answers`` every answer a
    person gave, tool replies included. ``revision`` counts the saves, for
    compare-and-swap in the store. A run read back from a store holds its payloads as
    plain JSON data.

    ``station`` is the station the work is at while the run is ``"running"`` or
    ``"waiting"``, and ``None`` once it has ended. The runner saves it before each
    station attempt starts, so a store always says where a running run is. On rework it
    names the station the work went back to. ``stopped_at`` names where a run that did
    not finish stopped, a waiting run included.

    ``abandoned`` is set when ``Factory.abandon`` ended the run, which is then
    ``"errored"``.

    ``goal_id`` is the id of the run's goal, and ``goal_ref`` names the artifact
    that records it. When a run of a goal made by intake ends, ``outcome_signal``
    names the outcome signal it emitted.

    ``created_at`` is when the run was first saved, in UTC. It never changes.

    ``updated_at`` is when the run was last saved, in UTC. A waiting run's
    ``updated_at`` is when it started waiting.
    """

    run_id: Name
    schema_version: int = RUN_SCHEMA_VERSION
    factory: Name
    factory_version: Name
    factory_digest: Digest
    revision: int = 0
    outcome: RunOutcome
    finished: bool
    station: Name | None
    stopped_at: Name | None = None
    input_ref: ArtifactRef
    output_ref: ArtifactRef | None = None
    output: Any = None
    waiting: Waiting | None = None
    steps: tuple[StationResult, ...] = ()
    answers: tuple[Answer, ...] = ()
    feedback_units: tuple[FeedbackUnit, ...] = ()
    reworked: dict[Name, int] = Field(default_factory=lambda: {})
    usage: UsageSummary = Field(default_factory=UsageSummary)
    goal_id: Name | None = None
    goal_ref: ArtifactRef | None = None
    tenant: Name | None = None
    tags: tuple[Name, ...] = ()
    outcome_signal: ArtifactRef | None = None
    abandoned: Abandoned | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        if (self.outcome == "waiting") != (self.waiting is not None):
            raise ValueError("a run is waiting exactly when it says what it waits for")
        if (self.station is None) != (self.outcome not in ("running", "waiting")):
            raise ValueError("a run names the station it is at exactly while it has not ended")
        if self.waiting is not None and not (
            self.station == self.stopped_at == self.waiting.station
        ):
            raise ValueError("a waiting run is at the station where it stopped and waits")
        if self.abandoned is not None and self.outcome != "errored":
            raise ValueError("an abandoned run must have outcome 'errored'")
        if (self.goal_id is None) != (self.goal_ref is None):
            raise ValueError("a run names its goal's id and the goal's artifact together")
        if self.outcome_signal is not None and (
            self.goal_id is None or self.outcome in ("running", "waiting")
        ):
            raise ValueError("only a run of a goal that has ended emits an outcome signal")
        if self.finished:
            if self.outcome not in ("passed", "failed"):
                raise ValueError("a finished run either passed or failed")
            if self.stopped_at is not None or self.output_ref is None:
                raise ValueError("a finished run has an output and did not stop early")
        else:
            if self.outcome == "passed":
                raise ValueError("a run that passed must have finished")
            if self.output_ref is not None:
                raise ValueError("a run that has not finished has no output yet")
            if (self.stopped_at is None) != (self.outcome == "running"):
                raise ValueError("a run names where it stopped unless it is still running")
        return self

    def latest(self, station: str) -> StationResult | None:
        """Return the most recent result for ``station``, or ``None`` if it never ran."""
        return next((step for step in reversed(self.steps) if step.station == station), None)

    def attempts(self, station: str) -> int:
        """Return how many times ``station`` was attempted."""
        return len({step.attempt for step in self.steps if step.station == station})

    # Each answer copies the run's id and its wait, so a caller supplies only who
    # answered, what they said and, from a web page, the revision they saw. Leaving
    # ``revision`` out uses the run's own, which is right for code that has just read it.

    def approve(self, *, by: str, note: str | None = None, revision: int | None = None) -> Approve:
        """Approve what this run is waiting on. Pass the answer to ``Factory.resume``."""
        return self._answer(Approve, by=by, revision=revision, note=note)

    def request_changes(self, *, by: str, note: str, revision: int | None = None) -> Changes:
        """Send the waiting work back to its station once, with ``note`` as the feedback."""
        return self._answer(Changes, by=by, revision=revision, note=note)

    def reject(self, *, by: str, note: str, revision: int | None = None) -> Reject:
        """Reject the waiting work. The run ends as failed."""
        return self._answer(Reject, by=by, revision=revision, note=note)

    @property
    def questions(self) -> tuple[Question, ...]:
        """The questions an agent is waiting for a person to answer, in the order it asked."""
        return self.waiting.questions if self.waiting is not None else ()

    @property
    def question(self) -> Question | None:
        """The question the run waits on, when it waits on exactly one; otherwise ``None``."""
        return self.questions[0] if len(self.questions) == 1 else None

    @property
    def actions(self) -> tuple[Action, ...]:
        """The tool calls an agent is waiting for a person to allow or deny."""
        return self.waiting.actions if self.waiting is not None else ()

    @property
    def action(self) -> Action | None:
        """The action the run waits on, when it waits on exactly one; otherwise ``None``."""
        return self.actions[0] if len(self.actions) == 1 else None

    def reply(
        self,
        answer: str | Mapping[_Key, Any],
        /,
        *,
        by: str,
        revision: int | None = None,
    ) -> Reply:
        """Answer what an agent asked. Pass the answer to ``Factory.resume``.

        When the run waits on one question, ``answer`` is the answer to it. When it waits
        on more, ``answer`` maps each :class:`Question` to its answer and each
        :class:`Action` to ``True`` to allow it or ``False`` to deny it. Pydantic AI's
        ``ToolApproved`` and ``ToolDenied`` may stand in for ``True`` and ``False``.

        A question asked with ``AskPerson`` is answered with one of its option labels, a
        list of labels when it is ``multi_select``, or your own words. The answers to one
        call go back to the agent together, as Pydantic AI Harness's ``ask_user_result``
        makes them. Raises :class:`ApprovalRefused`, with the reason ``Factory.check``
        would give, unless every question and action gets exactly one answer.
        """
        waiting = self._tool_calls(revision)
        if isinstance(answer, str):
            pairs: list[tuple[Any, Any]] = [(self._only(waiting, "question"), answer)]
        else:
            pairs = list(answer.items())
        answers: dict[str, Any] = {}
        asked: dict[str, dict[str, Any]] = {}
        for key, value in pairs:
            if isinstance(key, Question) and key.header is not None:
                headers = asked.setdefault(key.call_id, {})
                if key.header in headers:
                    raise ApprovalRefused(
                        f"run {self.run_id!r}: more than one answer for {key.text!r}"
                    )
                headers[key.header] = value
                continue
            call_id = key if isinstance(key, str) else key.call_id
            if call_id in answers:
                raise ApprovalRefused(f"run {self.run_id!r}: more than one answer for {call_id!r}")
            answers[call_id] = value
        calls = (
            {call.tool_call_id: call for call in waiting.requests.calls} if waiting.requests else {}
        )
        for call_id, headers in asked.items():
            call = calls.get(call_id)
            request = (
                None
                if call is None
                else ask_request(call, waiting.requests and waiting.requests.metadata.get(call_id))
            )
            if call_id in answers or request is None:
                raise ApprovalRefused(
                    f"run {self.run_id!r}: it does not wait on one question call {call_id!r}"
                )
            try:
                answers[call_id] = ask_result(request, headers)
            except ValueError as error:
                raise ApprovalRefused(f"run {self.run_id!r}: {error}") from None
        return self._reply(waiting, answers, by=by, revision=revision)

    def allow(self, *, by: str, revision: int | None = None) -> Reply:
        """Let the one action the run waits on go ahead. Pass the answer to ``Factory.resume``."""
        waiting = self._tool_calls(revision)
        action = self._only(waiting, "action")
        return self._reply(waiting, {action.call_id: ToolApproved()}, by=by, revision=revision)

    def deny(self, *, by: str, note: str, revision: int | None = None) -> Reply:
        """Stop the one action the run waits on. The agent is told ``note`` and carries on."""
        waiting = self._tool_calls(revision)
        action = self._only(waiting, "action")
        if not note.strip():
            raise ApprovalRefused(f"run {self.run_id!r}: denying an action needs a note saying why")
        denied = ToolDenied(note)
        return self._reply(waiting, {action.call_id: denied}, by=by, revision=revision)

    def _tool_calls(self, revision: int | None) -> Waiting:
        """The run's wait, when it can be answered at ``revision`` and is for tool calls."""
        waiting = self._open(revision)
        if waiting.kind != "tool-calls":
            raise ApprovalRefused(
                f"run {self.run_id!r}: it waits for {waiting.kind}; "
                "use run.approve, run.request_changes or run.reject"
            )
        return waiting

    def _only(self, waiting: Waiting, kind: Literal["question", "action"]) -> Any:
        """The one question, or the one action, the wait is for, or a refusal saying what to do."""
        questions, actions = waiting.questions, waiting.actions
        wanted = questions if kind == "question" else actions
        if len(wanted) == 1 and len(questions) + len(actions) == 1:
            return wanted[0]
        counted = [
            f"{len(found)} {name}{'' if len(found) == 1 else 's'}"
            for name, found in (("question", questions), ("action", actions))
            if found
        ]
        raise ApprovalRefused(
            f"run {self.run_id!r} waits on {' and '.join(counted)}; answer each one: "
            "run.reply({question: answer, action: True, ...}, by=...)"
        )

    def _reply(
        self, waiting: Waiting, answers: dict[str, Any], *, by: str, revision: int | None
    ) -> Reply:
        """Build Pydantic AI's results from ``answers``, check them, and wrap them as a reply."""
        actions = {action.call_id for action in waiting.actions}
        approvals: dict[str, Any] = {}
        calls: dict[str, Any] = {}
        for call_id, value in answers.items():
            if call_id not in actions:
                calls[call_id] = value
            elif isinstance(value, bool | ToolApproved | ToolDenied):
                approvals[call_id] = value
            else:
                raise ApprovalRefused(
                    f"run {self.run_id!r}: an action is allowed with True or denied with "
                    f"False, not {value!r}"
                )
        results = DeferredToolResults(
            calls=calls, approvals=approvals, answered_by=dict.fromkeys(answers, by)
        )
        if problem := reply_problem(waiting, results):
            raise ApprovalRefused(f"run {self.run_id!r}: {problem}")
        return self._answer(Reply, by=by, revision=revision, results=results)

    def _open(self, revision: int | None) -> Waiting:
        """The run's wait, or why an answer made at ``revision`` cannot be given."""
        if revision is not None and revision < self.revision:
            # A person answering a page they loaded earlier: say so, even when the run has
            # since stopped waiting, so a web page can tell them someone answered first.
            raise RunConflict(stale_reason(self.run_id, revision, self.revision))
        if revision is not None and revision > self.revision:
            raise ApprovalRefused(ahead_reason(self.run_id, revision, self.revision))
        if self.waiting is None:
            raise ApprovalRefused(
                f"run {self.run_id!r} is not waiting; its outcome is {self.outcome!r}"
            )
        return self.waiting

    def _answer(self, kind: type[_A], *, by: str, revision: int | None, **said: Any) -> _A:
        waiting = self._open(revision)
        try:
            return kind(
                run_id=self.run_id,
                revision=self.revision if revision is None else revision,
                station=waiting.station,
                waiting=waiting.kind,
                work=waiting.artifact,
                by=by,
                at=datetime.now(UTC),
                **said,
            )
        except ValueError as error:
            raise ApprovalRefused(f"run {self.run_id!r}: {error}") from error


def stale_reason(run_id: str, revision: int, now: int) -> str:
    """Why an answer made at an earlier revision of a run no longer fits it."""
    return (
        f"run {run_id!r} has moved on since revision {revision}: it is "
        f"at revision {now}; load it again with get_run"
    )


def ahead_reason(run_id: str, revision: int, now: int) -> str:
    """Why an answer that names a revision the run has not reached does not fit it."""
    return (
        f"run {run_id!r}: the answer names revision {revision}, but the run is only at "
        f"revision {now}"
    )


def _now() -> datetime:
    """Read the clock, in UTC. Every time on a run comes from here, so tests can patch it."""
    return datetime.now(UTC)


@dataclass
class _Progress:
    """Everything the runner needs to carry a run on. Rebuilt from a ``Run`` on resume."""

    factory: Factory
    store: Store
    deps: Any
    run_id: str
    incoming: Artifact[Any]
    goal: Goal | None
    goal_ref: ArtifactRef | None
    on_step: OnStep | None
    budget: Budget | None = None
    saved: Run | None = None
    steps: list[StationResult] = field(default_factory=lambda: [])
    answers: list[Answer] = field(default_factory=lambda: [])
    feedback_units: list[FeedbackUnit] = field(default_factory=lambda: [])
    reworked: Counter[str] = field(default_factory=lambda: Counter[str]())
    capability_hook: AgentCapabilityHook | None = None
    history_hook: AgentHistoryHook | None = None
    tenant: str | None = None
    tags: tuple[str, ...] = ()

    @property
    def usage(self) -> UsageSummary:
        total = UsageSummary()
        for step in self.steps:
            total = total + step.usage
        return total

    def attempts(self, station: str) -> int:
        return len({step.attempt for step in self.steps if step.station == station})

    def conversations(self, station: str) -> dict[str, ArtifactRef]:
        kept: dict[str, ArtifactRef] = {}
        for step in self.steps:
            if step.station == station:
                kept.update(step.conversations)
        return kept

    @property
    def goal_id(self) -> str | None:
        return None if self.goal is None else self.goal.id

    def record(
        self,
        outcome: RunOutcome,
        *,
        finished: bool = False,
        station: str | None = None,
        stopped_at: str | None = None,
        output: Artifact[Any] | None = None,
        waiting: Waiting | None = None,
    ) -> Run:
        """Make the run's next record. A waiting run is at the station where it stopped."""
        now = _now()
        return Run(
            run_id=self.run_id,
            schema_version=RUN_SCHEMA_VERSION if self.saved is None else self.saved.schema_version,
            factory=self.factory.name,
            factory_version=self.factory.version,
            factory_digest=self.factory.digest,
            revision=0 if self.saved is None else self.saved.revision + 1,
            outcome=outcome,
            finished=finished,
            station=stopped_at if outcome == "waiting" else station,
            stopped_at=stopped_at,
            input_ref=self.incoming.ref,
            output_ref=output.ref if output else None,
            output=output.payload if output else None,
            waiting=waiting,
            steps=tuple(self.steps),
            answers=tuple(self.answers),
            feedback_units=tuple(self.feedback_units),
            reworked=dict(self.reworked),
            usage=self.usage,
            goal_id=self.goal_id,
            goal_ref=self.goal_ref,
            tenant=self.tenant,
            tags=self.tags,
            created_at=now if self.saved is None else self.saved.created_at,
            updated_at=now,
        )

    async def save(self, run: Run) -> Run:
        run = await _emit_outcome(self.store, self.factory.name, self.goal, run)
        await self.store.put_run(run, replaces=self.saved)
        self.saved = run
        if self.on_step is not None:
            await self.on_step(run)
        return run


async def _emit_outcome(store: Store, factory: str, goal: Goal | None, run: Run) -> Run:
    """Store the outcome signal of a run that has ended, if intake made its goal."""
    goal_ref = run.goal_ref
    if (
        goal is None
        or goal_ref is None
        or not goal.signals
        or run.outcome in ("running", "waiting")
    ):
        return run
    outcome = Outcome(
        factory=factory,
        run_id=run.run_id,
        goal_id=goal.id,
        objective=goal.objective,
        goal_ref=goal_ref,
        outcome=run.outcome,
        finished=run.finished,
        output_ref=run.output_ref,
    )
    emitted = await store.put(signal_artifact(Signal(outcome, factory)))
    return run.model_copy(update={"outcome_signal": emitted})


def _trace_factory(factory: Factory, resumed: bool = False) -> AbstractContextManager[tracing.Span]:
    """Open the span for one call to ``Factory.run`` or ``Factory.resume``."""
    return tracing.span(
        f"factory {factory.name}",
        {
            "factory.name": factory.name,
            "factory.version": factory.version,
            "factory.resumed": True if resumed else None,
        },
    )


def _trace_goal(span: tracing.Span, run_id: str, goal: Goal | None) -> None:
    """Put the run's id and its goal on the factory's span, as soon as they are known."""
    tracing.annotate(
        span,
        {
            "factory.run.id": run_id,
            "factory.goal.id": goal.id if goal else None,
            "factory.goal.objective": goal.objective if goal else None,
        },
    )


def _trace_run(span: tracing.Span, run: Run) -> Run:
    """Put how the call left the run on the factory's span, and hand the run back."""
    waiting = run.waiting
    tracing.annotate(
        span,
        {
            "factory.outcome": run.outcome,
            "factory.finished": run.finished,
            # The run has ended when nothing more can happen to it: it is not still
            # running and not waiting for a person. A waiting run ends this call, and
            # this trace, but not the run.
            "factory.ended": run.outcome not in ("running", "waiting"),
            "factory.stopped_at": run.stopped_at,
            "factory.attempts": len({(step.station, step.attempt) for step in run.steps}),
            "factory.output": run.output_ref.digest if run.output_ref else None,
            "factory.waiting.kind": waiting.kind if waiting else None,
            "factory.waiting.artifact": (
                waiting.artifact.digest if waiting and waiting.artifact else None
            ),
        },
    )
    if run.outcome == "errored":
        tracing.mark_error(span, f"stopped at {run.stopped_at!r}: a station did not run")
    return run


# The names an answer has on a trace. They are the words of the span, not stored data.
_TRACED: dict[str, str] = {
    "approve": "approved",
    "changes": "changes_requested",
    "reject": "rejected",
    "reply": "answered",
}


def _trace_answer(run: Run, waiting: Waiting, answer: Answer) -> None:
    """Put the answer a person gave on the trace, as a span of its own.

    It records who answered, but never their note or the text of their reply.
    """
    decision = _TRACED[answer.kind]
    attributes: dict[str, object] = {"factory.answer.by": answer.by}
    if isinstance(answer, Reply):
        # Tool calls are answered as a whole; the answer is about the waiting conversation.
        attributes["factory.answer.artifact"] = (
            waiting.conversation.digest if waiting.conversation else None
        )
    else:
        attributes["factory.answer.artifact"] = answer.work.digest if answer.work else None
        attributes["factory.answer.overrode"] = isinstance(answer, Approve) and answer.overrode
    with tracing.span(
        f"answer {waiting.kind} {decision}",
        {
            "factory.answer.kind": waiting.kind,
            "factory.answer.decision": decision,
            **attributes,
            "factory.station.name": waiting.station,
            "factory.run.id": run.run_id,
        },
    ):
        pass  # an answer takes no time; the span puts it on the trace's timeline


async def run_factory(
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
    capability_hook: AgentCapabilityHook | None = None,
    history_hook: AgentHistoryHook | None = None,
) -> Run:
    """Do the work of :meth:`Factory.run`, traced as one span."""
    with _trace_factory(factory) as span:
        return _trace_run(
            span,
            await _run_factory(
                factory,
                input,
                store=store,
                deps=deps,
                run_id=run_id,
                on_step=on_step,
                budget=budget,
                tenant=tenant,
                tags=tags,
                capability_hook=capability_hook,
                history_hook=history_hook,
                span=span,
            ),
        )


async def _run_factory(
    factory: Factory,
    input: Any,
    *,
    store: Store,
    deps: Any,
    run_id: str | None,
    on_step: OnStep | None,
    budget: Budget | None,
    tenant: str | None,
    tags: Sequence[str],
    capability_hook: AgentCapabilityHook | None,
    history_hook: AgentHistoryHook | None,
    span: tracing.Span,
) -> Run:
    """Start a run: record its input and goal, then drive it."""
    first = factory.stations[0]
    given: object = input
    payload: object = cast("Artifact[Any]", given).payload if isinstance(given, Artifact) else given
    takes_text = first.input_type is str
    goal: Goal | None = None
    try:
        if isinstance(payload, Goal):
            goal = payload
        elif (
            isinstance(payload, str)
            and not isinstance(given, Artifact)
            and (first.input_type is Goal or takes_text)
        ):
            goal = Goal(payload)
        if goal is not None and not isinstance(given, Artifact):
            # A station that takes text is given the goal as its prompt.
            payload = goal.as_prompt() if takes_text else goal
        payload = coerce(first.input_type, payload)
    except ValueError as error:
        raise StationInputInvalid(f"factory {factory.name!r} {error}") from error
    identifier = uuid.uuid4().hex if run_id is None else run_id
    if problem := check_name(identifier):
        raise StationInputInvalid(f"factory {factory.name!r}: run_id {problem}")
    _trace_goal(span, identifier, goal)

    incoming: Artifact[Any]
    recorded: Artifact[Goal] | None = None
    if goal is not None:
        recorded = (
            cast("Artifact[Goal]", given)
            if isinstance(given, Artifact)
            else Artifact.create(goal, inputs=goal.signals, goal_id=goal.id)
        )
        await store.put(recorded)
    if isinstance(given, Artifact):
        incoming = cast("Artifact[Any]", given)
    elif recorded is not None and takes_text:
        incoming = Artifact.create(
            payload,
            payload_type=str,
            inputs=[recorded.ref],
            goal_id=recorded.payload.id,
        )
    elif recorded is not None:
        incoming = recorded
    else:
        incoming = Artifact.create(payload, payload_type=recorded_as(first.input_type, payload))
    await store.put(incoming)

    progress = _Progress(
        factory=factory,
        store=store,
        deps=deps,
        run_id=identifier,
        incoming=incoming,
        goal=goal,
        goal_ref=None if recorded is None else recorded.ref,
        on_step=on_step,
        budget=budget or factory.budget,
        capability_hook=capability_hook,
        history_hook=history_hook,
        tenant=tenant,
        tags=tuple(tags),
    )
    await progress.save(progress.record("running", station=first.name))
    return await _drive(progress, index=0, input=incoming)


async def resume_factory(
    factory: Factory,
    answer: Answer,
    *,
    store: Store,
    deps: Any = None,
    on_step: OnStep | None = None,
    budget: Budget | None = None,
    capability_hook: AgentCapabilityHook | None = None,
    history_hook: AgentHistoryHook | None = None,
) -> Run:
    """Do the work of :meth:`Factory.resume`, traced as one span of its own."""
    with _trace_factory(factory, resumed=True) as span:
        # The goal's objective is added once the goal is read from the store.
        tracing.annotate(span, {"factory.run.id": answer.run_id})
        return _trace_run(
            span,
            await _resume_factory(
                factory,
                answer,
                store=store,
                deps=deps,
                on_step=on_step,
                budget=budget,
                capability_hook=capability_hook,
                history_hook=history_hook,
                span=span,
            ),
        )


async def _resume_factory(
    factory: Factory,
    answer: Answer,
    *,
    store: Store,
    deps: Any,
    on_step: OnStep | None,
    budget: Budget | None,
    capability_hook: AgentCapabilityHook | None,
    history_hook: AgentHistoryHook | None,
    span: tracing.Span,
) -> Run:
    """Load the answer's run, check the answer fits it, then carry the run on."""
    run = await store.get_run(answer.run_id)
    tracing.annotate(span, {"factory.goal.id": run.goal_id})
    if problem := factory.check(run, answer):
        if problem.stale:
            raise RunConflict(problem.reason)
        raise ApprovalRefused(problem.reason)
    waiting = cast(Waiting, run.waiting)
    index = factory.index_of(waiting.station)
    station = factory.stations[index]
    step = run.steps[-1]
    first = factory.stations[0]
    incoming = await store.get(run.input_ref, first.input_type)
    progress = _Progress(
        factory=factory,
        store=store,
        deps=deps,
        run_id=run.run_id,
        incoming=incoming,
        goal=(None if run.goal_ref is None else (await store.get(run.goal_ref, Goal)).payload),
        goal_ref=run.goal_ref,
        on_step=on_step,
        budget=budget or factory.budget,
        saved=run,
        steps=list(run.steps),
        answers=list(run.answers),
        feedback_units=list(run.feedback_units),
        reworked=Counter(run.reworked),
        capability_hook=capability_hook,
        history_hook=history_hook,
        tenant=run.tenant,
        tags=run.tags,
    )
    _trace_goal(span, run.run_id, progress.goal)
    station_input = await store.get(step.input_ref, station.input_type)

    if isinstance(answer, Approve) and waiting.kind == "escalation":
        answer = answer.model_copy(update={"overrode": True})
    progress.answers.append(answer)
    if isinstance(answer, Approve | Changes | Reject):
        verdict: Literal["accepted", "changes_requested", "rejected"] = (
            "accepted"
            if isinstance(answer, Approve)
            else "changes_requested"
            if isinstance(answer, Changes)
            else "rejected"
        )
        evidence_refs = (answer.work,) if answer.work is not None else ()
        progress.feedback_units.append(
            FeedbackUnit(
                run_id=run.run_id,
                goal_id=progress.goal.id if progress.goal is not None else None,
                verdict=verdict,
                note=answer.note or "",
                evidence_refs=evidence_refs,
                reviewer=answer.by,
                created_at=answer.at,
            )
        )
    _trace_answer(run, waiting, answer)

    if isinstance(answer, Reply):
        await _claim(progress, station.name)
        return await _drive(
            progress, index=index, input=station_input, resume=step, answer=answer.results
        )
    if isinstance(answer, Reject):
        return await progress.save(progress.record("failed", stopped_at=station.name))
    if isinstance(answer, Changes):
        feedback = Feedback(reasons=(answer.note,), by=answer.by)
        await _claim(progress, station.name)
        return await _drive(progress, index=index, input=station_input, feedback=feedback)
    # check has made sure an approval has work to accept.
    accepted = await store.get(cast(ArtifactRef, answer.work), station.output_type)
    next_index = await _resolve_route(factory, store, index, accepted, step)
    if next_index is None:
        return await progress.save(progress.record("errored", stopped_at=station.name))
    # The work moves on to the next station, or, after the last one, stays to finish there.
    after = factory.stations[next_index] if next_index < len(factory.stations) else station
    await _claim(progress, after.name)
    return await _drive(progress, index=next_index, input=accepted)


async def abandon_run(factory: Factory, run: Run, *, reason: str, by: str, store: Store) -> Run:
    """Do the work of :meth:`Factory.abandon`."""
    # A waiting run made by this factory under another shape: nobody can answer it here.
    stranded = (
        run.outcome == "waiting"
        and run.factory == factory.name
        and run.factory_digest != factory.digest
    )
    if run.outcome != "running" and not stranded:
        raise CannotAbandon(
            f"run {run.run_id!r} is not running, so it cannot be abandoned; "
            f"its outcome is {run.outcome!r}"
        )
    try:
        abandoned = Abandoned(reason=reason, by=by, at=_now())
        ended = Run.model_validate(
            {
                **dict(run),
                "revision": run.revision + 1,
                "outcome": "errored",
                "station": None,
                "stopped_at": run.station,
                "waiting": None,
                "abandoned": abandoned,
                "updated_at": abandoned.at,
            }
        )
    except ValueError as error:
        raise CannotAbandon(f"run {run.run_id!r}: {error}") from error
    goal = None if run.goal_ref is None else (await store.get(run.goal_ref, Goal))
    ended = await _emit_outcome(store, run.factory, None if goal is None else goal.payload, ended)
    # A compare-and-swap on the revision that was read, as for every save. A worker still
    # driving the run saves with the old revision afterwards, and gets RunConflict.
    await store.put_run(ended, replaces=run)
    return ended


async def recover_factory(
    factory: Factory,
    run_id: str,
    *,
    store: Store,
    deps: Any = None,
    on_step: OnStep | None = None,
    budget: Budget | None = None,
    capability_hook: AgentCapabilityHook | None = None,
    history_hook: AgentHistoryHook | None = None,
) -> Run:
    """Resume a ``"running"`` run after an unexpected process crash from its saved station."""
    with _trace_factory(factory, resumed=True) as span:
        tracing.annotate(span, {"factory.run.id": run_id})
        return _trace_run(
            span,
            await _recover_factory(
                factory,
                run_id,
                store=store,
                deps=deps,
                on_step=on_step,
                budget=budget,
                capability_hook=capability_hook,
                history_hook=history_hook,
                span=span,
            ),
        )


async def _recover_factory(
    factory: Factory,
    run_id: str,
    *,
    store: Store,
    deps: Any,
    on_step: OnStep | None,
    budget: Budget | None,
    capability_hook: AgentCapabilityHook | None,
    history_hook: AgentHistoryHook | None,
    span: tracing.Span,
) -> Run:
    run = await store.get_run(run_id)
    tracing.annotate(span, {"factory.goal.id": run.goal_id})
    if run.outcome != "running" or run.station is None:
        raise CannotRecover(
            f"run {run.run_id!r} is not running, so it cannot be recovered; "
            f"its outcome is {run.outcome!r}"
        )
    if run.factory != factory.name:
        raise CannotRecover(
            f"run {run.run_id!r} belongs to factory {run.factory!r}, not {factory.name!r}"
        )
    if run.factory_digest != factory.digest:
        raise CannotRecover(
            f"run {run.run_id!r} was started under a different shape of factory {factory.name!r}"
        )
    index = factory.index_of(run.station)
    station = factory.stations[index]
    first = factory.stations[0]
    incoming = await store.get(run.input_ref, first.input_type)
    progress = _Progress(
        factory=factory,
        store=store,
        deps=deps,
        run_id=run.run_id,
        incoming=incoming,
        goal=(None if run.goal_ref is None else (await store.get(run.goal_ref, Goal)).payload),
        goal_ref=run.goal_ref,
        on_step=on_step,
        budget=budget or factory.budget,
        saved=run,
        steps=list(run.steps),
        answers=list(run.answers),
        feedback_units=list(run.feedback_units),
        reworked=Counter(run.reworked),
        capability_hook=capability_hook,
        history_hook=history_hook,
        tenant=run.tenant,
        tags=run.tags,
    )
    feedback: Feedback | None = None
    resume_step: StationResult | None = None
    deferred_answer: DeferredToolResults | None = None
    if not run.steps:
        station_input = incoming
    else:
        last = run.steps[-1]
        if (
            last.outcome == "waiting"
            and last.station == station.name
            and last.waiting is not None
            and last.waiting.kind == "tool-calls"
            and run.answers
            and isinstance(run.answers[-1], Reply)
            and run.answers[-1].station == station.name
            and run.answers[-1].waiting == last.waiting.kind
        ):
            station_input = await store.get(last.input_ref, station.input_type)
            resume_step = last
            deferred_answer = run.answers[-1].results
        elif (
            last.outcome == "waiting"
            and last.station == station.name
            and run.answers
            and isinstance(run.answers[-1], Changes)
            and run.answers[-1].station == station.name
        ):
            station_input = await store.get(last.input_ref, station.input_type)
            feedback = Feedback(reasons=(run.answers[-1].note,), by=run.answers[-1].by)
        elif last.outcome == "failed":
            rule = factory.rework_for(last.station)
            if rule is not None and rule.target.name == station.name:
                progress.reworked[last.station] += 1
                try:
                    target_input_ref = _input_of(progress, index)
                except StopIteration as error:
                    raise CannotRecover(
                        f"run {run.run_id!r} has no saved input artifact "
                        f"for station {station.name!r}"
                    ) from error
                station_input = await store.get(target_input_ref, station.input_type)
                if last.decision is not None and last.decision.reasons:
                    feedback = Feedback(reasons=last.decision.reasons, by=last.station)
            elif last.station == station.name:
                station_input = await store.get(last.input_ref, station.input_type)
                if last.decision is not None and last.decision.reasons:
                    feedback = Feedback(reasons=last.decision.reasons, by=last.station)
            elif last.output_ref is not None:
                station_input = await store.get(last.output_ref, station.input_type)
            elif index == 0:
                station_input = incoming
            else:
                raise CannotRecover(
                    f"run {run.run_id!r} has no saved input artifact for station {station.name!r}"
                )
        elif last.output_ref is not None:
            last_index = factory.index_of(last.station)
            last_station = factory.stations[last_index]
            last_output = await store.get(last.output_ref, last_station.output_type)
            routed_index = await _resolve_route(factory, store, last_index, last_output, last)
            if routed_index is None:
                raise CannotRecover(
                    f"run {run.run_id!r} could not resolve the route after station {last.station!r}"
                )
            index = routed_index
            station_input = last_output
        elif index == 0:
            station_input = incoming
        else:
            prior = next(
                (step for step in reversed(run.steps) if step.output_ref is not None), None
            )
            if prior is None or prior.output_ref is None:
                raise CannotRecover(
                    f"run {run.run_id!r} has no saved input artifact for station {station.name!r}"
                )
            station_input = await store.get(prior.output_ref, station.input_type)

    _trace_goal(span, run.run_id, progress.goal)
    return await _drive(
        progress,
        index=index,
        input=station_input,
        feedback=feedback,
        resume=resume_step,
        answer=deferred_answer,
    )


async def _claim(progress: _Progress, station: str) -> None:
    """Save the answer, and the run as running at ``station``, before any resumed work starts.

    The save is a compare-and-swap on the revision that was waiting, so of two answers
    to the same run only one gets here: the other raises :class:`RunConflict` and runs
    nothing.
    """
    await progress.save(progress.record("running", station=station))


async def _drive(
    progress: _Progress,
    *,
    index: int,
    input: Artifact[Any],
    feedback: Feedback | None = None,
    resume: StationResult | None = None,
    answer: DeferredToolResults | None = None,
) -> Run:
    """Run stations from ``index`` until the work finishes or has to stop."""
    factory, store = progress.factory, progress.store
    current = input
    while index < len(factory.stations):
        station = factory.stations[index]
        attempt = resume.attempt if resume is not None else progress.attempts(station.name) + 1
        result = await station.run(
            current,
            store=store,
            deps=progress.deps,
            run_id=progress.run_id,
            attempt=attempt,
            goal_id=progress.goal_id,
            feedback=resume.feedback if resume is not None else feedback,
            conversations=progress.conversations(station.name) if resume is None else None,
            resume=resume,
            answer=answer,
            budget=progress.budget,
            prior_usage=progress.usage,
            capability_hook=progress.capability_hook,
            history_hook=progress.history_hook,
        )
        feedback, resume, answer = None, None, None
        progress.steps.append(result)

        if result.outcome == "did_not_run":
            return await progress.save(progress.record("errored", stopped_at=station.name))
        if result.outcome == "waiting":
            return await progress.save(
                progress.record("waiting", stopped_at=station.name, waiting=result.waiting)
            )
        # Saved before the next attempt starts, so the run names the station it goes to.
        await progress.save(
            progress.record("running", station=_next_station(progress, index, result))
        )

        if result.outcome == "failed":
            rule = factory.rework_for(station.name)
            if (
                rule is not None
                and rule.identical_failure_limit is not None
                and _identical_failures(progress, station.name) >= rule.identical_failure_limit
            ):
                failed_output = (
                    await store.get(result.output_ref, station.output_type)
                    if result.output_ref
                    else None
                )
                reasons = result.decision.reasons if result.decision else ()
                return await progress.save(
                    progress.record(
                        "waiting",
                        stopped_at=station.name,
                        waiting=Waiting(
                            kind="escalation",
                            station=station.name,
                            artifact=failed_output.ref if failed_output else None,
                            output=failed_output.payload if failed_output else None,
                            reasons=("circuit breaker: identical gate failure repeated", *reasons),
                        ),
                    )
                )
            if rule is not None and progress.reworked[station.name] < rule.limit:
                progress.reworked[station.name] += 1
                # The target is the very next station to run, so it alone gets the reasons.
                if result.decision is not None:
                    feedback = Feedback(reasons=result.decision.reasons)
                target_index = factory.index_of(rule.target.name)
                try:
                    target_input_ref = _input_of(progress, target_index)
                except StopIteration:
                    return await progress.save(progress.record("errored", stopped_at=station.name))
                index = target_index
                current = await store.get(target_input_ref, rule.target.input_type)
                continue
            if rule is not None and rule.on_limit == "escalate" and result.output_ref:
                failed_output = await store.get(result.output_ref, station.output_type)
                reasons = result.decision.reasons if result.decision else ()
                return await progress.save(
                    progress.record(
                        "waiting",
                        stopped_at=station.name,
                        waiting=Waiting(
                            kind="escalation",
                            station=station.name,
                            artifact=failed_output.ref,
                            output=failed_output.payload,
                            reasons=("rework ran out", *reasons),
                        ),
                    )
                )
            if rule is None or rule.on_limit != "continue":
                return await progress.save(progress.record("failed", stopped_at=station.name))

        if result.output_ref is None:  # cannot happen: a station that ran has an output
            return await progress.save(progress.record("errored", stopped_at=station.name))
        current = await store.get(result.output_ref, station.output_type)
        next_index = await _resolve_route(factory, store, index, current, result)
        if next_index is None:
            return await progress.save(progress.record("errored", stopped_at=station.name))
        index = next_index

    return await progress.save(
        progress.record(
            "failed" if _any_failed(progress) else "passed", finished=True, output=current
        )
    )


async def _resolve_route(
    factory: Factory,
    store: Store,
    index: int,
    output: Artifact[Any],
    step: StationResult,
) -> int | None:
    """Return the next station index after ``index`` completes, or ``None`` if routing failed."""
    station = factory.stations[index]
    route = factory.route_for(station.name)
    if route is None:
        return index + 1
    evidence_items: list[Artifact[Any]] = [await store.get(ref, object) for ref in step.evidence]
    try:
        chosen = route.choose(output, Evidence(evidence_items))
    except Exception:
        return None
    if chosen is None:
        return len(factory.stations) if route.allow_end else None
    if not any(chosen is target for target in route.targets):
        return None
    return factory.index_of(chosen.name)


def _next_station(progress: _Progress, index: int, result: StationResult) -> str:
    """Where the work goes after the station at ``index`` gave ``result``.

    Failed work goes back to its rework target while the limit allows. Failed work that
    halts or escalates stays where it is, and so does work that has passed the last
    station, until the run ends.
    """
    factory = progress.factory
    station = factory.stations[index]
    if result.outcome == "failed":
        rule = factory.rework_for(station.name)
        if rule is not None and progress.reworked[station.name] < rule.limit:
            return rule.target.name
        if rule is None or rule.on_limit != "continue":
            return station.name
    if index + 1 < len(factory.stations):
        return factory.stations[index + 1].name
    return station.name


def _input_of(progress: _Progress, index: int) -> ArtifactRef:
    """The input the station at ``index`` last received."""
    name = progress.factory.stations[index].name
    step = next(step for step in reversed(progress.steps) if step.station == name)
    return step.input_ref


def _identical_failures(progress: _Progress, station: str) -> int:
    """Count consecutive trailing failed attempts at ``station`` with identical reasons."""
    station_steps = [step for step in progress.steps if step.station == station]
    if not station_steps or station_steps[-1].outcome != "failed":
        return 0
    latest = station_steps[-1].decision.reasons if station_steps[-1].decision else ()
    count = 0
    for step in reversed(station_steps):
        reasons = step.decision.reasons if step.decision else ()
        if step.outcome == "failed" and reasons == latest:
            count += 1
        else:
            break
    return count


def _any_failed(progress: _Progress) -> bool:
    """Whether any station's last attempt failed and no person accepted it anyway.

    The run fails then, even though the work carried on to the end.
    """
    last = {step.station: step for step in progress.steps}
    accepted = {
        (answer.station, answer.work) for answer in progress.answers if isinstance(answer, Approve)
    }
    return any(
        step.outcome == "failed" and (name, step.output_ref) not in accepted
        for name, step in last.items()
    )
