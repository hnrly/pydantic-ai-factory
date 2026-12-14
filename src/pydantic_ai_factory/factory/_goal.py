"""Goals, criteria, feedback units, signals, and the records intake and outcomes are made of."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import AwareDatetime, Field
from pydantic_ai_harness import Goal as HarnessGoal
from pydantic_ai_harness import GoalVerifier

from ..artifacts import Artifact, ArtifactRef
from ..contracts import FactoryError, Name, Record

PayloadT = TypeVar("PayloadT")


class IntakeError(FactoryError):
    """Intake could not decide: no signals, no accept function, or no decision came back."""


def new_goal_id() -> str:
    """Return a fresh goal id."""
    return f"goal-{uuid.uuid4().hex[:12]}"


class Criterion(Record):
    """One measurable acceptance criterion for a Goal."""

    id: Name
    description: str = Field(min_length=1)
    metric: str | None = None
    threshold: str | None = None
    check_type: Literal["deterministic", "judge", "human"] = "deterministic"
    severity: Literal["hard", "soft"] = "hard"


class Goal(Record):
    """What a factory commits to: an outcome, measurable criteria, constraints, and provenance.

    Build one with ``Goal(objective, criteria=..., constraints=..., out_of_scope=...)``.
    When a factory's first station takes a goal or a string, a plain string becomes one, and
    a station that takes a string is given :meth:`as_prompt`. Every artifact a run makes
    carries the goal's ``id``.

    ``scope_key`` correlates persistent / motion-scoped runs across signals (for example, an
    account, queue, or repository key). ``signals`` names the signals a goal came from. Only
    :meth:`Factory.intake` fills it in; a goal built by hand records none.
    """

    id: Name = Field(default_factory=new_goal_id)
    objective: str = Field(min_length=1)
    criteria: tuple[Criterion | str, ...] = ()
    constraints: tuple[str, ...] = ()
    out_of_scope: tuple[str, ...] = ()
    owner: Name | None = None
    scope_key: Name | None = None
    signals: tuple[ArtifactRef, ...] = ()

    def __init__(
        self,
        objective: str,
        *,
        criteria: Sequence[Criterion | str] = (),
        constraints: Sequence[str] = (),
        out_of_scope: Sequence[str] = (),
        owner: str | None = None,
        scope_key: str | None = None,
        id: str | None = None,
        signals: Sequence[ArtifactRef] = (),
    ) -> None:
        fields: dict[str, Any] = {
            "objective": objective,
            "criteria": tuple(criteria),
            "constraints": tuple(constraints),
            "out_of_scope": tuple(out_of_scope),
            "owner": owner,
            "scope_key": scope_key,
            "signals": tuple(signals),
        }
        if id is not None:
            fields["id"] = id
        super().__init__(**fields)

    def as_prompt(self) -> str:
        """Render the goal as text for an agent: objective, criteria, constraints, out-of-scope.

        A goal with only an objective is just the objective.
        """
        parts = [self.objective]
        if self.criteria:
            lines = [_format_criterion(c) for c in self.criteria]
            parts.append("Success criteria:\n" + "\n".join(lines))
        if self.constraints:
            parts.append("Constraints:\n" + "\n".join(f"- {c}" for c in self.constraints))
        if self.out_of_scope:
            parts.append("Out of scope:\n" + "\n".join(f"- {item}" for item in self.out_of_scope))
        return "\n\n".join(parts)

    def as_capability(
        self,
        *,
        verify: GoalVerifier[Any] | None = None,
        headless: bool = True,
        id: str = "goal",
    ) -> HarnessGoal[Any]:
        """Project this factory Goal into Pydantic AI Harness's native ``Goal`` capability."""
        return HarnessGoal(goal=self.as_prompt(), verify=verify, headless=headless, id=id)


class FeedbackUnit(Record):
    """One structured review finding tying a run and criterion to evidence and a reviewer."""

    run_id: Name
    goal_id: Name | None = None
    criterion_id: Name | None = None
    verdict: Literal["accepted", "changes_requested", "rejected"]
    note: str
    evidence_refs: tuple[ArtifactRef, ...] = ()
    reviewer: Name
    created_at: AwareDatetime


def _format_criterion(criterion: Criterion | str) -> str:
    if isinstance(criterion, str):
        return f"- {criterion}"
    meta: list[str] = []
    if criterion.metric is not None:
        meta.append(f"metric: {criterion.metric}")
    if criterion.threshold is not None:
        meta.append(f"threshold: {criterion.threshold}")
    if criterion.check_type != "deterministic":
        meta.append(f"check: {criterion.check_type}")
    if criterion.severity != "hard":
        meta.append(f"severity: {criterion.severity}")
    suffix = f" ({', '.join(meta)})" if meta else ""
    return f"- [{criterion.id}] {criterion.description}{suffix}"


class Signal(Record, Generic[PayloadT]):
    """A piece of data that arrives on its own, such as a bug report or a failing check.

    The payload may be any value Pydantic can serialise, and its type says what kind of
    signal it is. ``source`` says where it came from, if that matters.
    """

    payload: PayloadT
    source: Name | None = None
    received_at: AwareDatetime

    def __init__(
        self,
        payload: PayloadT,
        source: str | None = None,
        *,
        received_at: datetime | None = None,
    ) -> None:
        fields: dict[str, Any] = {
            "payload": payload,
            "source": source,
            "received_at": datetime.now(UTC) if received_at is None else received_at,
        }
        super().__init__(**fields)


class Declined(Record):
    """Intake's answer when the factory does not take the work on, with the reason.

    ``signals`` names the signals that were declined. :meth:`Factory.intake` fills it in.
    """

    reason: str = Field(min_length=1)
    signals: tuple[ArtifactRef, ...] = ()

    def __init__(self, reason: str, *, signals: Sequence[ArtifactRef] = ()) -> None:
        fields: dict[str, Any] = {"reason": reason, "signals": tuple(signals)}
        super().__init__(**fields)


class Outcome(Record):
    """How a run of a goal made by intake ended: the payload of its outcome signal.

    The library does not judge the goal's success criteria. Whoever reads this signal,
    such as the next intake, decides what the outcome means.
    """

    factory: Name
    run_id: Name
    goal_id: Name
    objective: str
    goal_ref: ArtifactRef
    outcome: Literal["passed", "failed", "errored"]
    finished: bool
    output_ref: ArtifactRef | None = None


Accept = Callable[[Sequence[Signal[Any]]], Goal | Declined | Awaitable[Goal | Declined]]
"""Reads signals and returns a goal to take on, or ``Declined``. May be async."""


def signal_artifact(received: Signal[Any]) -> Artifact[Any]:
    """Record a signal as an artifact, exactly as it arrived.

    The payload keeps its type, and the artifact's time is the time the signal was
    received, so storing the same signal twice gives the same artifact.
    """
    payload: Any = received.payload
    typed: Any = Signal[type(payload)]
    return Artifact.create(
        typed(payload, received.source, received_at=received.received_at),
        type="Signal",
        created_at=received.received_at,
    )
