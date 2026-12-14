"""SystematicDebugging methodology: four-phase root-cause debugging before any fix."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from pydantic import Field
from pydantic_ai import DeferredToolRequests, ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability, OutputContext
from pydantic_ai.toolsets import FunctionToolset

from pydantic_ai_factory import Artifact, Evidence, Methodology, Verdict, failed, passed
from pydantic_ai_factory.contracts import Record
from pydantic_ai_factory.methodologies import (
    apply_with_skills,
    attach_skills,
    toolset_with_skills,
    visit_and_replace_skills,
)

from ._validation import bundled_software_skill


class DebuggingHypothesis(Record):
    """One falsifiable hypothesis tested during systematic debugging."""

    hypothesis: str = Field(min_length=1, description="Explicit falsifiable cause hypothesis.")
    experiment: str = Field(min_length=1, description="Single-variable probe or test executed.")
    observed: str = Field(min_length=1, description="Concrete result observed from the probe.")
    confirmed: bool = Field(description="True when the observation confirmed this hypothesis.")


class DebuggingReport(Record):
    """Structured four-phase debugging evidence recorded by :class:`SystematicDebugging`."""

    reproduction: str = Field(
        default="", description="Exact command or steps that reliably reproduce the failure."
    )
    root_cause: str = Field(
        default="", description="Confirmed underlying cause traced from observed evidence."
    )
    hypotheses: tuple[DebuggingHypothesis, ...] = Field(
        default=(), description="Ordered hypotheses tested before writing the fix."
    )
    regression_test: str = Field(
        default="", description="Failing-then-passing regression test locking in the fix."
    )
    fix_summary: str = Field(default="", description="Minimal change applied to address the cause.")
    escalate_architecture: bool = Field(
        default=False,
        description="True when repeated failed hypotheses indicate a deeper architectural issue.",
    )


@dataclass
class SystematicDebugging(Methodology):
    """Enforce four-phase root-cause investigation before applying any bug fix.

    Phases: (1) reliable reproduction and error tracing, (2) pattern comparison,
    (3) single-variable falsifiable hypotheses with an escalation threshold after
    ``max_failed_hypotheses`` consecutive misses, and (4) failing regression test
    plus minimal root-cause fix.
    """

    name: ClassVar[str] = "systematic_debugging"
    version: ClassVar[str] = "1"
    evidence: ClassVar[tuple[type[Any], ...]] = (DebuggingReport,)
    output_retries: ClassVar[int] = 1

    require_regression_test: bool = True
    """When True, the gate requires a recorded regression test locking in the fix."""

    max_failed_hypotheses: int = 3
    """Threshold of failed hypotheses that triggers architectural escalation."""

    max_retries: int = 1
    """Maximum ``ModelRetry`` prompts issued when required debugging evidence is missing."""

    skills_dir: str | Path | Sequence[str | Path] | None = None
    """Optional override directory (or directories) layered over the bundled skill."""

    id: str | None = "systematic_debugging"
    """Stable capability ID."""

    _report: DebuggingReport | None = field(default=None, init=False, repr=False, compare=False)
    _retries_used: int = field(default=0, init=False, repr=False, compare=False)
    _skills: AbstractCapability[Any] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.max_failed_hypotheses < 1:
            raise ValueError("max_failed_hypotheses must be at least 1")
        if self.max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        self._skills = bundled_software_skill("systematic-debugging", self.skills_dir)

    def apply(self, visitor: Callable[[AbstractCapability[Any]], None]) -> None:
        apply_with_skills(self, self._skills, visitor)

    def visit_and_replace(
        self, visitor: Callable[[AbstractCapability[Any]], AbstractCapability[Any] | None]
    ) -> AbstractCapability[Any] | None:
        return visit_and_replace_skills(self, self._skills, visitor)

    async def for_run(self, ctx: RunContext[Any]) -> AbstractCapability[Any]:
        fresh = type(self)(
            require_regression_test=self.require_regression_test,
            max_failed_hypotheses=self.max_failed_hypotheses,
            max_retries=self.max_retries,
            skills_dir=self.skills_dir,
            id=self.id,
        )
        fresh._skills = None
        return await attach_skills(fresh, self._skills, ctx)

    def get_instructions(self) -> Any:
        return (
            f"SystematicDebugging escalation threshold: if {self.max_failed_hypotheses} "
            "hypotheses fail before a root cause is confirmed, stop patching and set "
            "`escalate_architecture=True` in `record_debugging_report`."
        )

    def get_toolset(self) -> Any:
        toolset: FunctionToolset[Any] = FunctionToolset(id="systematic-debugging")

        @toolset.tool
        async def record_debugging_report(
            ctx: RunContext[Any],
            report: DebuggingReport,
        ) -> str:
            """Record the four-phase debugging evidence: reproduction, hypotheses, cause, fix."""
            failed_count = sum(1 for h in report.hypotheses if not h.confirmed)
            has_confirmed = any(h.confirmed for h in report.hypotheses)
            failed_before_confirm = 0
            for hypothesis in report.hypotheses:
                if hypothesis.confirmed:
                    break
                failed_before_confirm += 1
            escalate = report.escalate_architecture or (
                failed_before_confirm >= self.max_failed_hypotheses
            )
            normalised = report.model_copy(update={"escalate_architecture": escalate})
            self._report = normalised
            await self.record(ctx, normalised)
            if escalate:
                return (
                    f"Recorded debugging report with {failed_count} failed hypothesis(es); "
                    "architectural escalation flagged."
                )
            return (
                f"Recorded debugging report ({len(normalised.hypotheses)} hypothesis(es), "
                f"confirmed={has_confirmed})."
            )

        return toolset_with_skills(toolset, self._skills)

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
        if self._report is None:
            if self._retries_used < self.max_retries:
                self._retries_used += 1
                raise ModelRetry(
                    "SystematicDebugging requires calling `record_debugging_report` with "
                    "reproduction steps, tested hypotheses, confirmed root cause, and "
                    "regression test before finishing."
                )
            await self.record(ctx, DebuggingReport())
            return output
        if (
            self.require_regression_test
            and not self._report.regression_test.strip()
            and not self._report.escalate_architecture
            and self._retries_used < self.max_retries
        ):
            self._retries_used += 1
            raise ModelRetry(
                "SystematicDebugging requires a regression test locking in the fix. "
                "Add the test, run it, and update `record_debugging_report`."
            )
        return output

    def judge(self, output: Artifact[Any], evidence: Evidence) -> Verdict:
        """Plain-code gate verifying root-cause evidence before accepting a fix."""
        del output
        reports = evidence.of(DebuggingReport)
        if not reports:
            return failed("no DebuggingReport was recorded")
        latest = reports[-1].payload
        if not latest.reproduction.strip():
            return failed("DebuggingReport is missing reliable reproduction steps")
        if latest.escalate_architecture:
            return failed(
                f"debugging hit architectural escalation after "
                f"{sum(1 for h in latest.hypotheses if not h.confirmed)} failed hypothesis(es)"
            )
        if not latest.root_cause.strip():
            return failed("DebuggingReport is missing a confirmed root cause")
        if not any(h.confirmed for h in latest.hypotheses):
            return failed("DebuggingReport has no confirmed hypothesis")
        if self.require_regression_test and not latest.regression_test.strip():
            return failed("DebuggingReport is missing a regression test")
        return passed(
            f"root cause confirmed across {len(latest.hypotheses)} hypothesis(es) "
            f"with regression test"
        )


def systematic_debugging(
    *,
    require_regression_test: bool = True,
    max_failed_hypotheses: int = 3,
    skills_dir: str | Path | Sequence[str | Path] | None = None,
) -> SystematicDebugging:
    """Build a zero-config :class:`SystematicDebugging` methodology."""
    return SystematicDebugging(
        require_regression_test=require_regression_test,
        max_failed_hypotheses=max_failed_hypotheses,
        skills_dir=skills_dir,
    )


__all__ = [
    "DebuggingHypothesis",
    "DebuggingReport",
    "SystematicDebugging",
    "systematic_debugging",
]
