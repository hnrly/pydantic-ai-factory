"""HoldoutVerification: hidden acceptance scenarios executed outside the worker's context.

The producer agent never sees the holdout scenarios, their descriptions, or raw assertion
internals. Scenarios execute deterministically after the agent submits its output, record
a :class:`HoldoutReport` as evidence, and are judged in plain code.
"""

from __future__ import annotations

import inspect
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from pydantic import Field
from pydantic_ai import DeferredToolRequests, ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.output import OutputContext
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


class HoldoutScenarioOutcome(Record):
    """Structured return value for a holdout scenario verifier callable."""

    passed: bool = Field(description="True when the scenario passed.")
    detail: str = Field(
        default="",
        description="Audit-only detail recorded in HoldoutReport; never shown to the worker.",
    )


HoldoutScenarioCheck = Callable[
    [Any, RunContext[Any] | None],
    bool | HoldoutScenarioOutcome | Awaitable[bool | HoldoutScenarioOutcome],
]
"""Deterministic verifier taking ``(output, ctx)`` and returning a bool or outcome."""


@dataclass(frozen=True)
class HoldoutScenario:
    """One hidden verification scenario held outside the worker agent's context."""

    name: str
    check: HoldoutScenarioCheck
    description: str = ""
    public_hint: str = ""

    def __post_init__(self) -> None:
        problems: list[str] = []
        if not isinstance(self.name, str):  # pyright: ignore[reportUnnecessaryIsInstance]
            problems.append("scenario name must be a string")
        elif problem := check_name(self.name):
            problems.append(f"scenario name {problem}")
        if not callable(self.check):
            problems.append("scenario check must be callable")
        if problems:
            raise MethodologyDefinitionError(f"holdout scenario {self.name!r}", problems)


class HoldoutScenarioResult(Record):
    """Execution result for a single hidden holdout scenario."""

    name: str = Field(min_length=1, description="Scenario identifier.")
    passed: bool = Field(description="True when the scenario passed.")
    attempts: int = Field(default=1, ge=1, description="Attempts executed for this scenario.")
    flaky: bool = Field(
        default=False,
        description="True when the scenario failed at least once before passing on retry.",
    )
    detail: str = Field(default="", description="Audit-only diagnostic detail.")
    duration_ms: int = Field(default=0, ge=0, description="Wall-clock runtime in milliseconds.")


class HoldoutReport(Record):
    """Aggregated evidence recorded by :class:`HoldoutVerification`."""

    results: tuple[HoldoutScenarioResult, ...] = Field(
        default=(), description="Results for every executed holdout scenario."
    )
    round_number: int = Field(
        default=1, ge=1, description="Verification round number within the run."
    )

    @property
    def all_passed(self) -> bool:
        """True when every executed scenario passed."""
        return all(item.passed for item in self.results)

    @property
    def failed_scenarios(self) -> tuple[HoldoutScenarioResult, ...]:
        """Scenarios that failed."""
        return tuple(item for item in self.results if not item.passed)

    @property
    def flaky_scenarios(self) -> tuple[HoldoutScenarioResult, ...]:
        """Scenarios that passed only after a retry."""
        return tuple(item for item in self.results if item.flaky)


def _bundled_holdout_skill(skills_dir: str | Path | None = None) -> Skills[Any]:
    return load_layered_skills(
        "pydantic_ai_factory.methodologies._holdout_verification",
        subdir="skills",
        include=("holdout-verification",),
        skills_dir=skills_dir,
        duplicate_names="keep_first",
        read_files=True,
    )


async def _evaluate_once(
    scenario: HoldoutScenario,
    output: Any,
    ctx: RunContext[Any] | None,
) -> HoldoutScenarioOutcome:
    try:
        raw = scenario.check(output, ctx)
        if inspect.isawaitable(raw):
            raw = await raw
    except Exception as exc:
        return HoldoutScenarioOutcome(passed=False, detail=f"{type(exc).__name__}: {exc}")
    if isinstance(raw, HoldoutScenarioOutcome):
        return raw
    return HoldoutScenarioOutcome(passed=bool(raw))


@dataclass
class HoldoutVerification(Methodology):
    """Execute hidden verification scenarios outside the worker agent's context.

    Zero-config by default: bundles its ``SKILL.md`` via ``importlib.resources``.
    Scenario names, descriptions, and failure details are recorded strictly in audit
    evidence (:class:`HoldoutReport`) and are never exposed to the worker agent.
    """

    name: ClassVar[str] = "holdout_verification"
    version: ClassVar[str] = "1"
    evidence: ClassVar[tuple[type[Any], ...]] = (HoldoutReport,)
    output_retries: ClassVar[int] = 1

    scenarios: tuple[HoldoutScenario, ...] = ()
    """Hidden scenarios evaluated after the agent produces its output."""

    scenario_retries: int = 0
    """Per-scenario retries used to detect flakiness; passing only on retry marks ``flaky=True``."""

    fail_on_flaky: bool = True
    """When True, the plain-code gate rejects scenarios that only passed after a retry."""

    require_scenarios: bool = False
    """When True, the plain-code gate fails if zero scenarios were executed."""

    max_model_retries: int = 0
    """Optional ``ModelRetry`` rounds on failure using sanitised feedback (no scenario leakage)."""

    skills_dir: str | Path | None = None
    """Optional override directory for custom skills; ``None`` uses bundled ``SKILL.md``."""

    id: str | None = "holdout_verification"
    """Stable capability ID."""

    _round: int = field(default=0, init=False, repr=False, compare=False)
    _retries: int = field(default=0, init=False, repr=False, compare=False)
    _skills: AbstractCapability[Any] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        problems: list[str] = []
        scenario_tuple = tuple(self.scenarios)
        seen: set[str] = set()
        for scenario in scenario_tuple:
            if not isinstance(scenario, HoldoutScenario):  # pyright: ignore[reportUnnecessaryIsInstance]
                problems.append(f"every scenario must be a HoldoutScenario, not {scenario!r}")
                continue
            if scenario.name in seen:
                problems.append(f"duplicate holdout scenario name {scenario.name!r}")
            seen.add(scenario.name)
        if self.scenario_retries < 0:
            problems.append("scenario_retries must be 0 or more")
        if self.max_model_retries < 0:
            problems.append("max_model_retries must be 0 or more")
        if problems:
            raise MethodologyDefinitionError(f"methodology {self.name!r}", problems)
        self.scenarios = scenario_tuple
        setattr(self, "output_retries", self.max_model_retries)  # noqa: B010
        self._skills = _bundled_holdout_skill(self.skills_dir)

    def apply(self, visitor: Callable[[AbstractCapability[Any]], None]) -> None:
        apply_with_skills(self, self._skills, visitor)

    def visit_and_replace(
        self, visitor: Callable[[AbstractCapability[Any]], AbstractCapability[Any] | None]
    ) -> AbstractCapability[Any] | None:
        return visit_and_replace_skills(self, self._skills, visitor)

    async def for_run(self, ctx: RunContext[Any]) -> AbstractCapability[Any]:
        fresh = type(self)(
            scenarios=self.scenarios,
            scenario_retries=self.scenario_retries,
            fail_on_flaky=self.fail_on_flaky,
            require_scenarios=self.require_scenarios,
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

    async def run_scenarios(
        self,
        output: Any,
        ctx: RunContext[Any] | None = None,
        *,
        round_number: int = 1,
    ) -> HoldoutReport:
        """Execute every configured hidden scenario and return a :class:`HoldoutReport`."""
        results: list[HoldoutScenarioResult] = []
        max_attempts = 1 + self.scenario_retries
        for scenario in self.scenarios:
            started = time.monotonic()
            attempts = 0
            outcome = HoldoutScenarioOutcome(passed=False)
            for attempt in range(1, max_attempts + 1):
                attempts = attempt
                outcome = await _evaluate_once(scenario, output, ctx)
                if outcome.passed:
                    break
            elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
            flaky = outcome.passed and attempts > 1
            results.append(
                HoldoutScenarioResult(
                    name=scenario.name,
                    passed=outcome.passed,
                    attempts=attempts,
                    flaky=flaky,
                    detail=outcome.detail,
                    duration_ms=elapsed_ms,
                )
            )
        return HoldoutReport(results=tuple(results), round_number=round_number)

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
        report = await self.run_scenarios(output, ctx, round_number=self._round)
        await self.record(ctx, report)

        failed_items = report.failed_scenarios
        if failed_items and self._retries < self.max_model_retries:
            self._retries += 1
            hints = [
                scenario.public_hint
                for scenario in self.scenarios
                if scenario.public_hint and any(item.name == scenario.name for item in failed_items)
            ]
            hint_suffix = f" Hints: {'; '.join(hints)}" if hints else ""
            raise ModelRetry(
                f"Holdout verification failed on {len(failed_items)} hidden scenario(s). "
                f"Review edge cases and specification requirements without over-fitting."
                f"{hint_suffix}"
            )
        return output

    def judge(self, output: Artifact[Any], evidence: Evidence) -> Verdict:
        """Plain-code gate: all holdout scenarios passed cleanly with no disallowed flakiness."""
        del output
        reports = evidence.of(HoldoutReport)
        if not reports:
            return failed("no holdout verification report recorded")
        latest = reports[-1].payload
        if self.require_scenarios and not latest.results:
            return failed("no holdout scenarios were executed")

        reasons: list[str] = []
        if latest.failed_scenarios:
            reasons.append(
                f"{len(latest.failed_scenarios)} of {len(latest.results)} "
                f"hidden holdout scenario(s) failed"
            )
        if self.fail_on_flaky and latest.flaky_scenarios:
            reasons.append(
                f"{len(latest.flaky_scenarios)} hidden holdout scenario(s) "
                f"passed only on retry (flaky)"
            )

        if reasons:
            return failed("; ".join(reasons))
        return passed(f"{len(latest.results)}/{len(latest.results)} holdout scenario(s) passed")


def holdout_verification(
    scenarios: Sequence[HoldoutScenario] = (),
    **kwargs: Any,
) -> HoldoutVerification:
    """Build a zero-config :class:`HoldoutVerification` methodology."""
    return HoldoutVerification(scenarios=tuple(scenarios), **kwargs)
