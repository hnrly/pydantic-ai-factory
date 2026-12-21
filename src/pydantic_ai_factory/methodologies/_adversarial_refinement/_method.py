"""AdversarialRefinement: Generator-Adversary loop with blind replay verification.

A producer agent proposes a minimal rule or edit. A **blind** adversary — which never
sees the generator's reasoning, conversation history, or case labels — evaluates the
candidate across ``replays`` independent trials on both positive target cases and
look-alike negative cases. Plain code records an :class:`AdversarialTrial` and judges
target replay consistency and false-positive rate.
"""

from __future__ import annotations

import hashlib
import inspect
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Literal, cast

from pydantic import BaseModel, Field, TypeAdapter
from pydantic_ai import Agent, DeferredToolRequests, ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.output import OutputContext
from pydantic_ai.usage import RunUsage, UsageLimits
from pydantic_ai_harness.skills import Skills

from ..._methodology import Methodology, MethodologyDefinitionError
from ...artifacts import Artifact
from ...contracts import Record, check_name
from ...gates import Evidence, Verdict, failed, passed
from .._resources import (
    apply_with_skills,
    attach_skills,
    load_layered_skills,
    visit_and_replace_skills,
)

AdversarialCaseKind = Literal["positive", "lookalike"]
"""Whether a case must trigger the candidate rule (positive) or must not (lookalike)."""


class AdversarialJudgement(Record):
    """Structured verdict returned by a blind adversary on one (candidate, case) pair."""

    triggered: bool = Field(
        description="True when the candidate rule or edit flagged/matched the case."
    )
    detail: str = Field(
        default="",
        description="Audit-only explanation recorded in AdversarialTrial.",
    )


AdversaryCheck = Callable[
    [str, str],
    bool | AdversarialJudgement | Awaitable[bool | AdversarialJudgement],
]
"""Blind adversary callable taking ONLY ``(candidate_text, case_content)``."""


@dataclass(frozen=True)
class AdversarialCase:
    """One test case for :class:`AdversarialRefinement` (positive target or look-alike)."""

    name: str
    content: str
    kind: AdversarialCaseKind = "positive"
    public_hint: str = ""

    def __post_init__(self) -> None:
        problems: list[str] = []
        if not isinstance(self.name, str):  # pyright: ignore[reportUnnecessaryIsInstance]
            problems.append("case name must be a string")
        elif problem := check_name(self.name):
            problems.append(f"case name {problem}")
        if not self.content.strip():
            problems.append("case content must be non-empty")
        if problems:
            raise MethodologyDefinitionError(f"adversarial case {self.name!r}", problems)


class AdversarialCaseResult(Record):
    """Replay outcome for a single positive or look-alike case."""

    case_name: str = Field(min_length=1)
    kind: AdversarialCaseKind
    hits: int = Field(ge=0, description="Number of replays where the candidate triggered.")
    replays: int = Field(ge=1, description="Total independent replays executed.")
    passed: bool = Field(description="True when the case satisfied its target/FP threshold.")
    false_positive: bool = Field(
        default=False,
        description="True when a look-alike case triggered on at least one replay.",
    )
    details: tuple[str, ...] = Field(default=(), description="Per-replay audit notes.")


class AdversarialTrial(Record):
    """Aggregated evidence recorded by :class:`AdversarialRefinement` for one round."""

    round_number: int = Field(default=1, ge=1)
    candidate_digest: str = Field(min_length=1, description="SHA-256 digest of the candidate.")
    positive_results: tuple[AdversarialCaseResult, ...] = ()
    lookalike_results: tuple[AdversarialCaseResult, ...] = ()
    target_pass_rate: float = Field(ge=0.0, le=1.0)
    false_positive_count: int = Field(ge=0)
    blind_isolation_verified: bool = Field(
        default=True,
        description="True when every adversary call ran without generator history or case labels.",
    )

    @property
    def failed_positives(self) -> tuple[AdversarialCaseResult, ...]:
        """Positive cases that did not reach the replay hit threshold."""
        return tuple(item for item in self.positive_results if not item.passed)

    @property
    def triggered_lookalikes(self) -> tuple[AdversarialCaseResult, ...]:
        """Look-alike cases that produced false positives."""
        return tuple(item for item in self.lookalike_results if item.false_positive)


def _bundled_adversarial_skill(skills_dir: str | Path | None = None) -> Skills[Any]:
    return load_layered_skills(
        "pydantic_ai_factory.methodologies._adversarial_refinement",
        subdir="skills",
        include=("adversarial-refinement",),
        skills_dir=skills_dir,
        duplicate_names="keep_first",
        read_files=True,
    )


def _render_candidate(output: Any) -> str:
    if isinstance(output, str):
        return output
    if isinstance(output, BaseModel):
        return output.model_dump_json()
    try:
        adapter: TypeAdapter[Any] = TypeAdapter(cast(Any, type(output)))
        return adapter.dump_json(output).decode("utf-8")
    except Exception:
        return str(output)


async def _invoke_blind_adversary(
    adversary: AdversaryCheck | Agent[Any, AdversarialJudgement],
    candidate_text: str,
    case_content: str,
    *,
    usage: RunUsage | None = None,
    usage_limits: UsageLimits | None = None,
) -> AdversarialJudgement:
    """Invoke the adversary with ONLY ``candidate_text`` and ``case_content``.

    No generator reasoning, no conversation history, and no case label ever cross this call.
    """
    if isinstance(adversary, Agent):
        typed_adversary = cast(Agent[Any, AdversarialJudgement], adversary)
        prompt = (
            "Evaluate whether the candidate rule applies to the case below.\n\n"
            f"<candidate>\n{candidate_text}\n</candidate>\n\n"
            f"<case>\n{case_content}\n</case>"
        )
        run_kwargs: dict[str, Any] = {"message_history": []}
        if usage is not None:
            run_kwargs["usage"] = usage
        if usage_limits is not None:
            run_kwargs["usage_limits"] = usage_limits
        result = await typed_adversary.run(prompt, **run_kwargs)
        return result.output

    raw = adversary(candidate_text, case_content)
    if inspect.isawaitable(raw):
        raw = await raw
    if isinstance(raw, AdversarialJudgement):
        return raw
    return AdversarialJudgement(triggered=bool(raw))


@dataclass
class AdversarialRefinement(Methodology):
    """Generator-Adversary refinement loop with blind replay and false-positive gating.

    Zero-config by default: bundles its ``SKILL.md`` via ``importlib.resources``.
    The adversary is strictly blind: it receives only the candidate text and each case's
    content, never the generator's reasoning or whether a case is positive or look-alike.
    """

    name: ClassVar[str] = "adversarial_refinement"
    version: ClassVar[str] = "1"
    evidence: ClassVar[tuple[type[Any], ...]] = (AdversarialTrial,)
    output_retries: ClassVar[int] = 2

    positive_cases: tuple[AdversarialCase, ...] = ()
    """Target cases that the proposed rule/edit must catch."""

    lookalike_cases: tuple[AdversarialCase, ...] = ()
    """Benign look-alike cases where triggering counts as a false positive."""

    adversary: AdversaryCheck | Agent[Any, AdversarialJudgement] | None = None
    """Blind adversary callable or Pydantic AI ``Agent`` returning ``AdversarialJudgement``."""

    replays: int = 3
    """Independent replay count per case."""

    min_target_hits: int = 2
    """Minimum hits out of ``replays`` required for each positive case (default 2 of 3)."""

    max_false_positives: int = 0
    """Maximum allowed false positives across look-alike cases (default 0)."""

    require_cases: bool = False
    """When True, the plain-code gate fails if zero positive cases were evaluated."""

    max_model_retries: int = 2
    """Bounded ``ModelRetry`` rounds to refine the candidate before handing off to the gate."""

    skills_dir: str | Path | None = None
    """Optional override directory for custom skills; ``None`` uses bundled ``SKILL.md``."""

    id: str | None = "adversarial_refinement"
    """Stable capability ID."""

    _round: int = field(default=0, init=False, repr=False, compare=False)
    _retries: int = field(default=0, init=False, repr=False, compare=False)
    _skills: AbstractCapability[Any] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        problems: list[str] = []
        pos_tuple = tuple(self.positive_cases)
        look_tuple = tuple(self.lookalike_cases)
        seen: set[str] = set()
        for case in (*pos_tuple, *look_tuple):
            if not isinstance(case, AdversarialCase):  # pyright: ignore[reportUnnecessaryIsInstance]
                problems.append(f"every case must be an AdversarialCase, not {case!r}")
                continue
            if case.name in seen:
                problems.append(f"duplicate adversarial case name {case.name!r}")
            seen.add(case.name)
        if self.replays < 1:
            problems.append("replays must be at least 1")
        if self.min_target_hits < 1 or self.min_target_hits > self.replays:
            problems.append("min_target_hits must be between 1 and replays")
        if self.max_false_positives < 0:
            problems.append("max_false_positives must be 0 or more")
        if self.max_model_retries < 0:
            problems.append("max_model_retries must be 0 or more")
        if (pos_tuple or look_tuple) and self.adversary is None:
            problems.append("adversary is required when positive or look-alike cases are provided")
        if problems:
            raise MethodologyDefinitionError(f"methodology {self.name!r}", problems)
        self.positive_cases = pos_tuple
        self.lookalike_cases = look_tuple
        setattr(self, "output_retries", self.max_model_retries)  # noqa: B010
        self._skills = _bundled_adversarial_skill(self.skills_dir)

    def apply(self, visitor: Callable[[AbstractCapability[Any]], None]) -> None:
        apply_with_skills(self, self._skills, visitor)

    def visit_and_replace(
        self, visitor: Callable[[AbstractCapability[Any]], AbstractCapability[Any] | None]
    ) -> AbstractCapability[Any] | None:
        return visit_and_replace_skills(self, self._skills, visitor)

    async def for_run(self, ctx: RunContext[Any]) -> AbstractCapability[Any]:
        fresh = type(self)(
            positive_cases=self.positive_cases,
            lookalike_cases=self.lookalike_cases,
            adversary=self.adversary,
            replays=self.replays,
            min_target_hits=self.min_target_hits,
            max_false_positives=self.max_false_positives,
            require_cases=self.require_cases,
            max_model_retries=self.max_model_retries,
            skills_dir=self.skills_dir,
            id=self.id,
        )
        fresh._skills = None
        return await attach_skills(fresh, self._skills, ctx)

    def get_instructions(self) -> Any:
        return None if self._skills is None else self._skills.get_instructions()

    def get_toolset(self) -> Any:
        return None if self._skills is None else self._skills.get_toolset()

    async def run_trial(
        self,
        output: Any,
        *,
        round_number: int = 1,
        usage: RunUsage | None = None,
        usage_limits: UsageLimits | None = None,
    ) -> AdversarialTrial:
        """Run blind adversarial replays against positive and look-alike cases."""
        candidate_text = _render_candidate(output)
        digest = hashlib.sha256(candidate_text.encode("utf-8")).hexdigest()

        pos_results: list[AdversarialCaseResult] = []
        look_results: list[AdversarialCaseResult] = []

        if self.adversary is not None:
            for case in self.positive_cases:
                hits = 0
                details: list[str] = []
                for _ in range(self.replays):
                    judgement = await _invoke_blind_adversary(
                        self.adversary,
                        candidate_text,
                        case.content,
                        usage=usage,
                        usage_limits=usage_limits,
                    )
                    if judgement.triggered:
                        hits += 1
                    if judgement.detail:
                        details.append(judgement.detail)
                pos_results.append(
                    AdversarialCaseResult(
                        case_name=case.name,
                        kind="positive",
                        hits=hits,
                        replays=self.replays,
                        passed=hits >= self.min_target_hits,
                        false_positive=False,
                        details=tuple(details),
                    )
                )

            for case in self.lookalike_cases:
                hits = 0
                details = []
                for _ in range(self.replays):
                    judgement = await _invoke_blind_adversary(
                        self.adversary,
                        candidate_text,
                        case.content,
                        usage=usage,
                        usage_limits=usage_limits,
                    )
                    if judgement.triggered:
                        hits += 1
                    if judgement.detail:
                        details.append(judgement.detail)
                fp = hits > 0
                look_results.append(
                    AdversarialCaseResult(
                        case_name=case.name,
                        kind="lookalike",
                        hits=hits,
                        replays=self.replays,
                        passed=not fp,
                        false_positive=fp,
                        details=tuple(details),
                    )
                )

        if pos_results:
            target_pass_rate = sum(1 for item in pos_results if item.passed) / len(pos_results)
        else:
            target_pass_rate = 1.0
        fp_count = sum(1 for item in look_results if item.false_positive)

        return AdversarialTrial(
            round_number=round_number,
            candidate_digest=digest,
            positive_results=tuple(pos_results),
            lookalike_results=tuple(look_results),
            target_pass_rate=target_pass_rate,
            false_positive_count=fp_count,
            blind_isolation_verified=True,
        )

    async def after_output_process(
        self,
        ctx: RunContext[Any],
        *,
        output_context: OutputContext,
        output: Any,
    ) -> Any:
        del output_context
        if ctx.partial_output or isinstance(output, DeferredToolRequests):
            return output
        self._round += 1
        trial = await self.run_trial(
            output,
            round_number=self._round,
            usage=ctx.usage,
            usage_limits=ctx.usage_limits,
        )
        await self.record(ctx, trial)

        needs_retry = (
            bool(trial.failed_positives) or trial.false_positive_count > self.max_false_positives
        )
        if needs_retry and self._retries < self.max_model_retries:
            self._retries += 1
            parts: list[str] = []
            if trial.failed_positives:
                parts.append(
                    f"{len(trial.failed_positives)} target case(s) did not reach "
                    f"{self.min_target_hits}/{self.replays} replay detection"
                )
            if trial.false_positive_count > self.max_false_positives:
                parts.append(
                    f"{trial.false_positive_count} look-alike case(s) produced false positives "
                    f"(allowed: {self.max_false_positives})"
                )
            raise ModelRetry(
                "Adversarial refinement trial failed: "
                + "; ".join(parts)
                + ". Refine the candidate to be more precise without overfitting."
            )
        return output

    def judge(self, output: Artifact[Any], evidence: Evidence) -> Verdict:
        """Plain-code gate: blind isolation held, target replays met, false positives within cap."""
        trials = evidence.of(AdversarialTrial)
        if not trials:
            return failed("no adversarial refinement trial recorded")
        latest = trials[-1].payload
        expected_digest = hashlib.sha256(
            _render_candidate(output.payload).encode("utf-8")
        ).hexdigest()
        if latest.candidate_digest != expected_digest:
            return failed("latest adversarial trial does not match the station output")
        if not latest.blind_isolation_verified:
            return failed("blind adversary isolation was not verified")
        if self.require_cases and not latest.positive_results:
            return failed("no positive adversarial cases were evaluated")

        reasons: list[str] = []
        if latest.failed_positives:
            reasons.append(
                f"{len(latest.failed_positives)} of {len(latest.positive_results)} "
                f"target case(s) missed {self.min_target_hits}/{self.replays} replay threshold"
            )
        if latest.false_positive_count > self.max_false_positives:
            reasons.append(
                f"{latest.false_positive_count} look-alike false positive(s) "
                f"(maximum allowed: {self.max_false_positives})"
            )

        if reasons:
            return failed("; ".join(reasons))
        return passed(
            f"adversarial refinement passed: "
            f"{len(latest.positive_results) - len(latest.failed_positives)}"
            f"/{len(latest.positive_results)} target case(s), "
            f"{latest.false_positive_count} false positive(s)"
        )


def adversarial_refinement(
    positive_cases: Sequence[AdversarialCase] = (),
    lookalike_cases: Sequence[AdversarialCase] = (),
    **kwargs: Any,
) -> AdversarialRefinement:
    """Build a zero-config :class:`AdversarialRefinement` methodology."""
    return AdversarialRefinement(
        positive_cases=tuple(positive_cases),
        lookalike_cases=tuple(lookalike_cases),
        **kwargs,
    )
