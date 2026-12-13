"""Paper-cut collector for human-approved self-improvement loops.

Scans completed :class:`~pydantic_ai_factory.Run` records for recurring friction
(``did_not_run`` station errors, ``errored`` runs, budget/timeout exhaustion, repeated
gate failures, and escalations). Once at least ``min_samples`` occurrences share a
normalised fingerprint, :class:`PaperCutCollector` drafts a generalised
:class:`ImprovementProposal`.

Core invariant: proposals **always** carry ``requires_human_approval = True``. The
collector never modifies a factory, prompt, skill, or file on its own.
"""

from __future__ import annotations

import hashlib
import inspect
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent


class _EvalRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class _DecisionLike(Protocol):
    @property
    def reasons(self) -> Sequence[str]: ...


class _WaitingLike(Protocol):
    @property
    def kind(self) -> str: ...
    @property
    def reasons(self) -> Sequence[str]: ...


class _StepLike(Protocol):
    @property
    def station(self) -> str: ...
    @property
    def outcome(self) -> str: ...
    @property
    def reason(self) -> str | None: ...
    @property
    def error_type(self) -> str | None: ...
    @property
    def decision(self) -> _DecisionLike | None: ...
    @property
    def waiting(self) -> _WaitingLike | None: ...


class _AbandonedLike(Protocol):
    @property
    def reason(self) -> str: ...


class PaperCutRun(Protocol):
    """Structural contract for any completed run inspected by :class:`PaperCutCollector`."""

    @property
    def run_id(self) -> str: ...
    @property
    def factory(self) -> str: ...
    @property
    def outcome(self) -> str: ...
    @property
    def stopped_at(self) -> str | None: ...
    @property
    def abandoned(self) -> _AbandonedLike | None: ...
    @property
    def steps(self) -> Sequence[_StepLike]: ...


PaperCutCategory = Literal[
    "station_error",
    "run_errored",
    "gate_failure",
    "escalation",
    "timeout_or_budget",
]
"""Kind of recurring operational friction captured from completed factory runs."""

_HEX_OR_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8,}\b")
_DIGITS_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_SPACE_RE = re.compile(r"\s+")


def _normalise_message(text: str) -> str:
    cleaned = _HEX_OR_UUID_RE.sub("<id>", text.strip().lower())
    cleaned = _DIGITS_RE.sub("<n>", cleaned)
    cleaned = _SPACE_RE.sub(" ", cleaned)
    return cleaned[:200]


def _fingerprint(
    factory: str,
    category: PaperCutCategory,
    station: str,
    normalised: str,
) -> str:
    raw = f"{factory}:{category}:{station}:{normalised}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


class PaperCutEvent(_EvalRecord):
    """One friction observation extracted from a single :class:`~pydantic_ai_factory.Run`."""

    run_id: str = Field(min_length=1)
    factory: str = Field(min_length=1)
    station: str = Field(default="<factory>")
    category: PaperCutCategory
    fingerprint: str = Field(min_length=1)
    message: str = Field(min_length=1)


class PaperCutPattern(_EvalRecord):
    """A cluster of recurring friction events sharing the same normalised fingerprint."""

    fingerprint: str = Field(min_length=1)
    factory: str = Field(min_length=1)
    category: PaperCutCategory
    station: str = Field(min_length=1)
    count: int = Field(ge=1)
    sample_run_ids: tuple[str, ...] = ()
    summary: str = Field(min_length=1)
    examples: tuple[str, ...] = ()


class ImprovementProposal(_EvalRecord):
    """Human-approved improvement proposal drafted from a recurring :class:`PaperCutPattern`."""

    proposal_id: str = Field(min_length=1)
    pattern: PaperCutPattern
    title: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    suggested_change: str = Field(min_length=1)
    requires_human_approval: Literal[True] = Field(
        default=True,
        description="Always True: factories never self-modify without human approval.",
    )


ProposalDrafter = Callable[[PaperCutPattern], str | Awaitable[str]]
"""Optional callable drafting ``suggested_change`` text for one :class:`PaperCutPattern`."""


def _classify_reason(text: str, default: PaperCutCategory) -> PaperCutCategory:
    lowered = text.lower()
    if any(token in lowered for token in ("timeout", "timed out", "budget", "spending cap")):
        return "timeout_or_budget"
    if "escalat" in lowered:
        return "escalation"
    return default


def extract_paper_cuts(run: PaperCutRun) -> tuple[PaperCutEvent, ...]:
    """Extract all friction events from one :class:`~pydantic_ai_factory.Run`."""
    events: list[PaperCutEvent] = []

    for step in run.steps:
        if step.outcome == "did_not_run":
            msg = step.reason or step.error_type or "station did not run"
            category = _classify_reason(msg, "station_error")
            norm = _normalise_message(msg)
            events.append(
                PaperCutEvent(
                    run_id=run.run_id,
                    factory=run.factory,
                    station=step.station,
                    category=category,
                    fingerprint=_fingerprint(run.factory, category, step.station, norm),
                    message=msg,
                )
            )
        elif step.outcome == "failed" and step.decision is not None:
            reasons = step.decision.reasons or ("gate failed",)
            for reason in reasons:
                category = _classify_reason(reason, "gate_failure")
                norm = _normalise_message(reason)
                events.append(
                    PaperCutEvent(
                        run_id=run.run_id,
                        factory=run.factory,
                        station=step.station,
                        category=category,
                        fingerprint=_fingerprint(run.factory, category, step.station, norm),
                        message=reason,
                    )
                )
        elif (
            step.outcome == "waiting"
            and step.waiting is not None
            and step.waiting.kind == "escalation"
        ):
            reasons = step.waiting.reasons or ("escalated to human",)
            for reason in reasons:
                lowered = reason.lower()
                category: PaperCutCategory = (
                    "timeout_or_budget"
                    if ("budget exceeded" in lowered or "spending cap" in lowered)
                    else "escalation"
                )
                norm = _normalise_message(reason)
                events.append(
                    PaperCutEvent(
                        run_id=run.run_id,
                        factory=run.factory,
                        station=step.station,
                        category=category,
                        fingerprint=_fingerprint(run.factory, category, step.station, norm),
                        message=reason,
                    )
                )

    if run.outcome == "errored" and not events:
        station_name = run.stopped_at or "<factory>"
        msg = (
            f"abandoned: {run.abandoned.reason}"
            if run.abandoned is not None and run.abandoned.reason
            else f"run errored at {station_name}"
        )
        category = _classify_reason(msg, "run_errored")
        norm = _normalise_message(msg)
        events.append(
            PaperCutEvent(
                run_id=run.run_id,
                factory=run.factory,
                station=station_name,
                category=category,
                fingerprint=_fingerprint(run.factory, category, station_name, norm),
                message=msg,
            )
        )

    return tuple(events)


def _default_suggested_change(pattern: PaperCutPattern) -> str:
    return (
        f"Review station {pattern.station!r} for recurring {pattern.category} "
        f"({pattern.count} runs): {pattern.summary}. "
        f"Add a targeted skill rule, input validation, or tool guard and verify with replay tests."
    )


@dataclass(frozen=True, kw_only=True)
class PaperCutCollector:
    """Clusters recurring factory friction and drafts human-approved improvement proposals."""

    min_samples: int = 5
    proposer: Agent[Any, str] | ProposalDrafter | None = None

    def __post_init__(self) -> None:
        if self.min_samples < 1:
            raise ValueError(f"min_samples must be >= 1, got {self.min_samples}")

    def collect(self, runs: Sequence[PaperCutRun]) -> tuple[PaperCutPattern, ...]:
        """Group recurring friction across ``runs`` into sorted :class:`PaperCutPattern`s."""
        grouped: dict[str, list[PaperCutEvent]] = {}
        for run in runs:
            for event in extract_paper_cuts(run):
                grouped.setdefault(event.fingerprint, []).append(event)

        patterns: list[PaperCutPattern] = []
        for fp, items in grouped.items():
            first = items[0]
            run_ids = tuple(dict.fromkeys(item.run_id for item in items))
            examples = tuple(dict.fromkeys(item.message for item in items))[:5]
            patterns.append(
                PaperCutPattern(
                    fingerprint=fp,
                    factory=first.factory,
                    category=first.category,
                    station=first.station,
                    count=len(items),
                    sample_run_ids=run_ids,
                    summary=first.message,
                    examples=examples,
                )
            )
        patterns.sort(key=lambda p: (-p.count, p.station, p.fingerprint))
        return tuple(patterns)

    async def propose(
        self,
        runs: Sequence[PaperCutRun],
    ) -> tuple[ImprovementProposal, ...]:
        """Draft human-approved :class:`ImprovementProposal`s for patterns >= ``min_samples``."""
        patterns = self.collect(runs)
        proposals: list[ImprovementProposal] = []
        for pattern in patterns:
            if pattern.count < self.min_samples:
                continue

            proposer = self.proposer
            if isinstance(proposer, Agent):
                typed_proposer = cast(Agent[Any, Any], proposer)
                prompt = (
                    "Draft a concise, generalised fix or SKILL.md update proposal for this "
                    f"recurring factory paper-cut ({pattern.count} occurrences):\n"
                    f"Station: {pattern.station}\n"
                    f"Category: {pattern.category}\n"
                    f"Summary: {pattern.summary}\n"
                    f"Examples: {list(pattern.examples)}"
                )
                result = await typed_proposer.run(prompt)
                suggested = str(result.output)
            elif proposer is not None:
                raw = proposer(pattern)
                suggested = str(await raw if inspect.isawaitable(raw) else raw)
            else:
                suggested = _default_suggested_change(pattern)

            proposals.append(
                ImprovementProposal(
                    proposal_id=f"proposal-{pattern.fingerprint}",
                    pattern=pattern,
                    title=f"Address recurring {pattern.category} in {pattern.station}",
                    rationale=(
                        f"Observed {pattern.count} times across "
                        f"{len(pattern.sample_run_ids)} run(s): {pattern.summary}"
                    ),
                    suggested_change=suggested,
                    requires_human_approval=True,
                )
            )
        return tuple(proposals)
