"""SpecDriven methodology: verifies every Design acceptance criterion before finishing."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from pydantic import Field
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability, CombinedCapability, OutputContext
from pydantic_ai.toolsets import FunctionToolset

from pydantic_ai_factory import Artifact, Evidence, Methodology, Verdict, failed, passed
from pydantic_ai_factory.contracts import Record

from ._validation import bundled_software_skill


class SpecCriterionStatus(Record):
    """Verification status for a single acceptance criterion from the approved Design."""

    criterion: str = Field(min_length=1, description="Acceptance criterion text or identifier.")
    satisfied: bool = Field(description="True when the criterion is implemented and verified.")
    evidence: str = Field(default="", description="Concrete test, command, or file proving it.")


class SpecCoverageReport(Record):
    """Criterion-by-criterion verification coverage recorded by :class:`SpecDriven`."""

    criteria: tuple[SpecCriterionStatus, ...] = Field(
        default=(), description="Verification status for each acceptance criterion."
    )

    @property
    def all_satisfied(self) -> bool:
        """True when at least one criterion was recorded and all are satisfied."""
        return bool(self.criteria) and all(item.satisfied for item in self.criteria)


@dataclass
class SpecDriven(Methodology):
    """Guide implementation against an approved ``Design`` and verify criterion coverage.

    Zero-config by default: bundles its ``SKILL.md`` via ``importlib.resources`` and adds
    a ``record_spec_coverage`` tool so the builder records explicit verification evidence
    checked by a plain-code gate.
    """

    name: ClassVar[str] = "spec_driven"
    version: ClassVar[str] = "1"
    evidence: ClassVar[tuple[type[Any], ...]] = (SpecCoverageReport,)
    output_retries: ClassVar[int] = 1

    expected_criteria: tuple[str, ...] = ()
    """Optional acceptance criteria that must all appear as satisfied in the coverage report."""

    skills_dir: str | Path | None = None
    """Optional override directory for custom team skills; ``None`` uses bundled skills."""

    id: str | None = "spec_driven"
    """Stable capability ID."""

    _report: SpecCoverageReport | None = field(default=None, init=False, repr=False, compare=False)
    _retries_used: int = field(default=0, init=False, repr=False, compare=False)
    _skills: AbstractCapability[Any] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        self._skills = bundled_software_skill("spec-driven", self.skills_dir)

    def apply(self, visitor: Callable[[AbstractCapability[Any]], None]) -> None:
        visitor(self)
        if self._skills is not None:
            self._skills.apply(visitor)

    def visit_and_replace(
        self, visitor: Callable[[AbstractCapability[Any]], AbstractCapability[Any] | None]
    ) -> AbstractCapability[Any] | None:
        replaced = visitor(self)
        if replaced is not self:
            return replaced
        skills = self._skills.visit_and_replace(visitor) if self._skills is not None else None
        if skills is self._skills:
            return self
        changed = copy.copy(self)
        changed._skills = skills
        return changed

    async def for_run(self, ctx: RunContext[Any]) -> AbstractCapability[Any]:
        fresh = type(self)(
            expected_criteria=self.expected_criteria,
            skills_dir=self.skills_dir,
            id=self.id,
        )
        fresh._skills = None
        if self._skills is None:
            return fresh
        loaded_skills = await self._skills.for_run(ctx)
        return CombinedCapability([fresh, loaded_skills])

    def get_toolset(self) -> Any:
        toolset: FunctionToolset[Any] = FunctionToolset()

        @toolset.tool
        async def record_spec_coverage(
            ctx: RunContext[Any],
            criteria: list[SpecCriterionStatus],
        ) -> str:
            """Record verification status for every acceptance criterion in the Design."""
            report = SpecCoverageReport(criteria=tuple(criteria))
            self._report = report
            await self.record(ctx, report)
            satisfied_count = sum(1 for item in report.criteria if item.satisfied)
            return f"Recorded coverage for {satisfied_count}/{len(report.criteria)} criterion(a)."

        return toolset

    async def after_output_validate(
        self,
        ctx: RunContext[Any],
        *,
        output_context: OutputContext,
        output: Any,
    ) -> Any:
        del output_context
        if self._report is None:
            if self._retries_used < self.output_retries:
                self._retries_used += 1
                raise ModelRetry(
                    "SpecDriven requires calling `record_spec_coverage` with every acceptance "
                    "criterion and its verification evidence before finishing."
                )
            empty = SpecCoverageReport()
            await self.record(ctx, empty)
            return output

        if not self._report.all_satisfied and self._retries_used < self.output_retries:
            self._retries_used += 1
            unsatisfied = [c.criterion for c in self._report.criteria if not c.satisfied]
            raise ModelRetry(
                "SpecDriven cannot finish while criteria remain unsatisfied: "
                + ", ".join(unsatisfied)
            )
        return output

    def judge(self, output: Artifact[Any], evidence: Evidence) -> Verdict:
        del output
        reports = evidence.of(SpecCoverageReport)
        if not reports:
            return failed("no SpecCoverageReport was recorded")
        latest = reports[-1].payload
        if not latest.criteria:
            return failed("SpecCoverageReport recorded zero criteria")
        unsatisfied = [c.criterion for c in latest.criteria if not c.satisfied]
        if unsatisfied:
            return failed("unsatisfied acceptance criteria: " + ", ".join(unsatisfied))
        if self.expected_criteria:
            recorded = {c.criterion for c in latest.criteria}
            missing = [c for c in self.expected_criteria if c not in recorded]
            if missing:
                return failed("missing expected acceptance criteria: " + ", ".join(missing))
        return passed(f"all {len(latest.criteria)} acceptance criterion(a) verified")


__all__ = [
    "SpecCoverageReport",
    "SpecCriterionStatus",
    "SpecDriven",
]
