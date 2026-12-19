"""SpecDriven methodology: verifies Design acceptance criteria, constitution, and spec deltas."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Literal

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

DeltaOperation = Literal["ADDED", "MODIFIED", "REMOVED"]
"""What a spec delta does to a requirement: adds, modifies or removes it."""


class SpecCriterionStatus(Record):
    """Verification status for a single acceptance criterion from the approved Design."""

    criterion: str = Field(min_length=1, description="Acceptance criterion text or identifier.")
    satisfied: bool = Field(description="True when the criterion is implemented and verified.")
    evidence: str = Field(default="", description="Concrete test, command, or file proving it.")


class ConstitutionCheck(Record):
    """Compliance status against a project constitution principle (GitHub Spec Kit style)."""

    principle: str = Field(min_length=1, description="Constitution rule or invariant checked.")
    respected: bool = Field(description="True when the implementation honours the principle.")
    evidence: str = Field(default="", description="How compliance was verified.")


class SpecDeltaEntry(Record):
    """Brownfield spec delta entry (OpenSpec style: ADDED / MODIFIED / REMOVED)."""

    operation: DeltaOperation = Field(
        description="Whether the requirement was ADDED, MODIFIED, or REMOVED."
    )
    requirement: str = Field(
        min_length=1, description="Requirement statement affected by this change."
    )
    rationale: str = Field(default="", description="Why this delta was introduced.")


class SpecCoverageReport(Record):
    """Criterion, constitution, and delta coverage recorded by :class:`SpecDriven`."""

    criteria: tuple[SpecCriterionStatus, ...] = Field(
        default=(), description="Verification status for each acceptance criterion."
    )
    constitution_checks: tuple[ConstitutionCheck, ...] = Field(
        default=(), description="Compliance checks against configured constitution principles."
    )
    deltas: tuple[SpecDeltaEntry, ...] = Field(
        default=(), description="Explicit ADDED/MODIFIED/REMOVED spec deltas in delta_mode."
    )

    @property
    def all_satisfied(self) -> bool:
        """True when at least one criterion was recorded and all are satisfied."""
        return bool(self.criteria) and all(item.satisfied for item in self.criteria)

    @property
    def constitution_respected(self) -> bool:
        """True when every recorded constitution check is respected."""
        return all(item.respected for item in self.constitution_checks)


def _resolve_constitution_rules(
    constitution: str | Path | Sequence[str] | None,
) -> tuple[str, ...]:
    if constitution is None:
        return ()
    if isinstance(constitution, Path):
        if not constitution.is_file():
            raise FileNotFoundError(f"constitution file not found: {constitution}")
        text = constitution.read_text(encoding="utf-8")
        return _parse_constitution_lines(text)
    if isinstance(constitution, str):
        candidate = Path(constitution)
        if "\n" not in constitution and candidate.is_file():
            return _parse_constitution_lines(candidate.read_text(encoding="utf-8"))
        return _parse_constitution_lines(constitution)
    return tuple(rule.strip() for rule in constitution if rule.strip())


def _parse_constitution_lines(text: str) -> tuple[str, ...]:
    rules: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("- ", "* ")):
            line = line[2:].strip()
        if line:
            rules.append(line)
    return tuple(rules)


@dataclass
class SpecDriven(Methodology):
    """Guide implementation against an approved ``Design`` and verify criterion coverage.

    Supports optional GitHub Spec Kit-style ``constitution`` principles (inline rules or a
    Markdown file) and OpenSpec-style ``delta_mode`` (requiring explicit ``ADDED`` /
    ``MODIFIED`` / ``REMOVED`` spec deltas for brownfield changes).
    """

    name: ClassVar[str] = "spec_driven"
    version: ClassVar[str] = "1"
    evidence: ClassVar[tuple[type[Any], ...]] = (SpecCoverageReport,)
    output_retries: ClassVar[int] = 1

    expected_criteria: tuple[str, ...] = ()
    """Optional acceptance criteria that must all appear as satisfied in the coverage report."""

    constitution: str | Path | Sequence[str] | None = None
    """Optional project constitution (rules tuple, multiline text, or path to a Markdown file)."""

    delta_mode: bool = False
    """When True, require explicit ADDED/MODIFIED/REMOVED spec deltas for brownfield changes."""

    skills_dir: str | Path | Sequence[str | Path] | None = None
    """Optional override directory (or directories) layered over bundled skills."""

    id: str | None = "spec_driven"
    """Stable capability ID."""

    _constitution_rules: tuple[str, ...] = field(default=(), init=False, repr=False, compare=False)
    _report: SpecCoverageReport | None = field(default=None, init=False, repr=False, compare=False)
    _retries_used: int = field(default=0, init=False, repr=False, compare=False)
    _skills: AbstractCapability[Any] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        self._constitution_rules = _resolve_constitution_rules(self.constitution)
        self._skills = bundled_software_skill("spec-driven", self.skills_dir)

    def apply(self, visitor: Callable[[AbstractCapability[Any]], None]) -> None:
        apply_with_skills(self, self._skills, visitor)

    def visit_and_replace(
        self, visitor: Callable[[AbstractCapability[Any]], AbstractCapability[Any] | None]
    ) -> AbstractCapability[Any] | None:
        return visit_and_replace_skills(self, self._skills, visitor)

    def get_instructions(self) -> str | None:
        sections: list[str] = []
        if self._constitution_rules:
            bullet_list = "\n".join(f"- {rule}" for rule in self._constitution_rules)
            sections.append(
                "## Project Constitution (Non-Negotiable)\n\n"
                "Honour every principle below and record compliance in `constitution_checks` "
                "when calling `record_spec_coverage`:\n"
                f"{bullet_list}"
            )
        if self.delta_mode:
            sections.append(
                "## Spec Delta Mode (OpenSpec)\n\n"
                "This is a brownfield change against an existing specification. "
                "Include explicit `deltas` entries (operation: `ADDED`, `MODIFIED`, or `REMOVED`) "
                "when calling `record_spec_coverage`."
            )
        return "\n\n".join(sections) if sections else None

    async def for_run(self, ctx: RunContext[Any]) -> AbstractCapability[Any]:
        fresh = type(self)(
            expected_criteria=self.expected_criteria,
            constitution=self.constitution,
            delta_mode=self.delta_mode,
            skills_dir=self.skills_dir,
            id=self.id,
        )
        fresh._skills = None
        return await attach_skills(fresh, self._skills, ctx)

    def get_toolset(self) -> Any:
        toolset: FunctionToolset[Any] = FunctionToolset(id="spec-driven")

        @toolset.tool
        async def record_spec_coverage(
            ctx: RunContext[Any],
            criteria: list[SpecCriterionStatus],
            constitution_checks: list[ConstitutionCheck] | None = None,
            deltas: list[SpecDeltaEntry] | None = None,
        ) -> str:
            """Record verification status for acceptance criteria, constitution, and spec deltas."""
            report = SpecCoverageReport(
                criteria=tuple(criteria),
                constitution_checks=tuple(constitution_checks or ()),
                deltas=tuple(deltas or ()),
            )
            self._report = report
            await self.record(ctx, report)
            satisfied_count = sum(1 for item in report.criteria if item.satisfied)
            return (
                f"Recorded coverage for {satisfied_count}/{len(report.criteria)} criterion(a), "
                f"{len(report.constitution_checks)} constitution check(s), "
                f"{len(report.deltas)} delta(s)."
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
        if (
            self._constitution_rules
            and (not self._report.constitution_checks or not self._report.constitution_respected)
            and self._retries_used < self.output_retries
        ):
            self._retries_used += 1
            raise ModelRetry(
                "SpecDriven requires recording respected `constitution_checks` for the project "
                "constitution before finishing."
            )
        if self.delta_mode and not self._report.deltas and self._retries_used < self.output_retries:
            self._retries_used += 1
            raise ModelRetry(
                "SpecDriven delta_mode=True requires recording explicit ADDED/MODIFIED/REMOVED "
                "`deltas` via `record_spec_coverage` before finishing."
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
        if self._constitution_rules:
            if not latest.constitution_checks:
                return failed("constitution is configured but no constitution_checks were recorded")
            checked = {c.principle.strip().lower() for c in latest.constitution_checks}
            missing_rules = [
                rule for rule in self._constitution_rules if rule.strip().lower() not in checked
            ]
            if missing_rules:
                return failed(
                    "missing constitution principle check(s): " + ", ".join(missing_rules)
                )
            violated = [c.principle for c in latest.constitution_checks if not c.respected]
            if violated:
                return failed("violated constitution principle(s): " + ", ".join(violated))
        if self.delta_mode and not latest.deltas:
            return failed("delta_mode=True requires at least one ADDED/MODIFIED/REMOVED spec delta")
        return passed(f"all {len(latest.criteria)} acceptance criterion(a) verified")


def spec_driven(
    *,
    expected_criteria: tuple[str, ...] = (),
    constitution: str | Path | Sequence[str] | None = None,
    delta_mode: bool = False,
    skills_dir: str | Path | Sequence[str | Path] | None = None,
) -> SpecDriven:
    """Build a zero-config :class:`SpecDriven` methodology."""
    return SpecDriven(
        expected_criteria=expected_criteria,
        constitution=constitution,
        delta_mode=delta_mode,
        skills_dir=skills_dir,
    )


__all__ = [
    "ConstitutionCheck",
    "DeltaOperation",
    "SpecCoverageReport",
    "SpecCriterionStatus",
    "SpecDeltaEntry",
    "SpecDriven",
    "spec_driven",
]
