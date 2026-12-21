"""CompartmentalizedReview: 3-stage read-only review harness with fixed budget and severity filters.

Each stage runs an isolated, read-only Pydantic AI reviewer agent with zero history from
previous stages, governed by core :class:`~pydantic_ai_factory.Budget` and
:class:`~pydantic_ai_factory.BudgetGuard` (``explore`` -> ``wrap_up`` -> ``submit_only``).
Findings across stages are passed through a deterministic post-filter (optional scope
filter, deduplication keeping highest severity, and severity ranking) and judged in plain
code.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, DeferredToolRequests, ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability, WrapperCapability
from pydantic_ai.models import Model
from pydantic_ai.output import OutputContext
from pydantic_ai.usage import RunUsage, UsageLimits
from pydantic_ai.workspaces import (
    ReadOnlyWorkspace,
    Workspace,
    WorkspaceBackend,
    WorkspaceRef,
)
from pydantic_ai_harness.skills import Skills

from ..._methodology import Methodology, MethodologyDefinitionError
from ...artifacts import Artifact, to_markdown
from ...contracts import Record, check_name
from ...gates import Evidence, Verdict, failed, passed
from ...stations._budget import Budget, BudgetGuard, BudgetPhase, UsageSummary
from .._resources import (
    apply_with_skills,
    attach_skills,
    load_layered_skills,
    visit_and_replace_skills,
)

ReviewSeverity = Literal["critical", "high", "medium", "low", "info"]
"""Severity rank for a finding emitted by a compartmentalized review stage."""

StageStatus = Literal["completed", "not_evaluated", "failed"]
"""Execution status of one isolated review stage."""

SEVERITY_ORDER: dict[ReviewSeverity, int] = {
    "critical": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
    "info": 4,
}
"""Deterministic sort key for :data:`ReviewSeverity` (lowest number is most severe)."""

DEFAULT_BLOCKING_SEVERITIES: tuple[ReviewSeverity, ...] = ("critical", "high")
"""Severities that fail the plain-code gate when unaddressed."""

DEFAULT_REVIEW_BUDGET = Budget(
    max_wall_seconds=480.0,
    wrap_up_at=0.75,
    submit_only_at=0.90,
    on_exceed="submit_best_effort",
)
"""Default 8-minute wall-clock budget with Explore -> Wrap-up -> Submit-only progression."""


class ReviewFinding(Record):
    """One structured finding reported by a compartmentalized review stage."""

    stage: str = Field(min_length=1, description="Name of the stage that reported this finding.")
    severity: ReviewSeverity = Field(description="Severity rank of the finding.")
    category: str = Field(default="general", description="Short category label for grouping.")
    location: str = Field(
        default="",
        description="Optional location reference within the reviewed work (section, path, field).",
    )
    message: str = Field(min_length=1, description="Concise statement of the defect.")
    suggestion: str = Field(default="", description="Optional concrete remediation hint.")
    addressed: bool = Field(
        default=False,
        description="Whether this finding has been addressed and verified.",
    )


class ReviewStageResult(Record):
    """Execution outcome and raw findings of one isolated review stage."""

    stage: str = Field(min_length=1, description="Stage name.")
    status: StageStatus = Field(description="Whether the stage completed, failed, or was skipped.")
    findings: tuple[ReviewFinding, ...] = Field(
        default=(), description="Raw findings emitted by this stage before cross-stage filtering."
    )
    budget_phase: BudgetPhase = Field(
        default="explore",
        description="Budget phase reached when this stage finished.",
    )
    wall_seconds: float = Field(default=0.0, ge=0.0, description="Wall-clock seconds spent.")
    reason: str = Field(default="", description="Optional note when a stage did not complete.")


class ReviewStageReport(Record):
    """Aggregated evidence recorded by :class:`CompartmentalizedReview`."""

    stages: tuple[ReviewStageResult, ...] = Field(
        default=(), description="Per-stage outcomes in execution order."
    )
    findings: tuple[ReviewFinding, ...] = Field(
        default=(),
        description="Post-filtered findings: scope-filtered, deduplicated, and severity-ranked.",
    )
    severity_counts: dict[str, int] = Field(
        default_factory=lambda: {level: 0 for level in SEVERITY_ORDER},
        description="Count of post-filtered findings by severity.",
    )
    deduplicated_count: int = Field(
        default=0, ge=0, description="Number of duplicate findings removed across stages."
    )
    filtered_out_count: int = Field(
        default=0, ge=0, description="Number of findings excluded by the scope filter."
    )
    budget_phase: BudgetPhase = Field(
        default="explore",
        description="Final budget phase across the review run.",
    )

    @property
    def all_completed(self) -> bool:
        """True when at least one stage ran and every stage completed."""
        return bool(self.stages) and all(stage.status == "completed" for stage in self.stages)

    def blocking_findings(
        self,
        severities: Sequence[ReviewSeverity] = DEFAULT_BLOCKING_SEVERITIES,
    ) -> tuple[ReviewFinding, ...]:
        """Return unaddressed findings whose severity is in ``severities``."""
        blocked = set(severities)
        return tuple(
            finding
            for finding in self.findings
            if not finding.addressed and finding.severity in blocked
        )


class _RawFinding(BaseModel):
    """Internal structured finding returned by a stage reviewer agent."""

    severity: ReviewSeverity
    category: str = "general"
    location: str = ""
    message: str = Field(min_length=1)
    suggestion: str = ""


class _StageReviewOutput(BaseModel):
    """Internal structured output returned by each isolated stage reviewer."""

    findings: list[_RawFinding] = Field(default_factory=list[_RawFinding])


ScopeFilter = Callable[[ReviewFinding], bool]
"""Optional deterministic predicate deciding whether a finding is in scope."""


@dataclass(frozen=True)
class ReviewStage:
    """One isolated stage of :class:`CompartmentalizedReview`."""

    name: str
    instructions: str
    rules: tuple[str, ...] = ()
    capabilities: tuple[AbstractCapability[Any], ...] = ()

    def __post_init__(self) -> None:
        problems: list[str] = []
        if not isinstance(self.name, str):  # pyright: ignore[reportUnnecessaryIsInstance]
            problems.append("stage name must be a string")
        elif problem := check_name(self.name):
            problems.append(f"stage name {problem}")
        if not isinstance(self.instructions, str) or not self.instructions.strip():  # pyright: ignore[reportUnnecessaryIsInstance]
            problems.append("stage instructions must be a non-empty string")
        if problems:
            raise MethodologyDefinitionError(f"review stage {self.name!r}", problems)
        object.__setattr__(self, "rules", tuple(self.rules))
        object.__setattr__(self, "capabilities", tuple(self.capabilities))


DEFAULT_STAGES: tuple[ReviewStage, ...] = (
    ReviewStage(
        name="general",
        instructions=(
            "Perform a read-only general review of the submitted work. Identify factual errors, "
            "logical contradictions, missing edge cases, or safety and correctness defects. "
            "Report only concrete, verifiable findings with accurate severity."
        ),
    ),
    ReviewStage(
        name="domain_skills",
        instructions=(
            "Perform a read-only review against applicable domain standards and global skills. "
            "Identify deviations from established practices, missing verification evidence, or "
            "structural weaknesses. Report only concrete findings."
        ),
    ),
    ReviewStage(
        name="team_rules",
        instructions=(
            "Perform a read-only review strictly against the supplied team rules and policies. "
            "Report only violations of the explicit team rules; if no team rules apply or none "
            "are violated, return an empty findings list."
        ),
    ),
)
"""Canonical three stages: general review, domain/global skills, and team rules."""


@dataclass
class _ReadOnlyWrapper(WrapperCapability[Any]):
    """Wraps any workspace capability so reviewer stages can never write or run shell commands."""

    def __post_init__(self) -> None:
        if self.id is None:
            self.id = f"review_ro_{self.wrapped.id}" if self.wrapped.id else "review_ro"

    def get_workspace(
        self, ctx: RunContext[Any], *, ref: WorkspaceRef | None
    ) -> WorkspaceBackend | None:
        backend = self.wrapped.get_workspace(ctx, ref=ref)
        if backend is None:
            return None
        ws = backend if isinstance(backend, Workspace) else Workspace(backend)
        return ws if ws.read_only else ReadOnlyWorkspace(ws)


def _as_read_only_capability(cap: AbstractCapability[Any]) -> AbstractCapability[Any]:
    """Ensure any workspace-providing capability is wrapped in :class:`ReadOnlyWorkspace`."""
    supplied: Any = getattr(type(cap), "get_workspace", None)
    provides_ws = supplied is not AbstractCapability[Any].get_workspace
    if provides_ws and not isinstance(cap, _ReadOnlyWrapper):
        return _ReadOnlyWrapper(cap)
    return cap


def _normalise_key(finding: ReviewFinding) -> tuple[str, str, str]:
    location = finding.location.strip().lower()
    category = finding.category.strip().lower()
    message = " ".join(finding.message.lower().split())
    return (location, category, message)


def post_filter_findings(
    findings: Sequence[ReviewFinding],
    *,
    scope_filter: ScopeFilter | None = None,
) -> tuple[tuple[ReviewFinding, ...], int, int]:
    """Deterministically scope-filter, deduplicate, and severity-rank findings.

    Returns ``(filtered_findings, deduplicated_count, filtered_out_count)``.
    When two stages report the same normalised ``(location, category, message)``, the
    higher-severity instance is kept.
    """
    filtered_out = 0
    in_scope: list[ReviewFinding] = []
    for finding in findings:
        if scope_filter is not None and not scope_filter(finding):
            filtered_out += 1
            continue
        in_scope.append(finding)

    deduped: dict[tuple[str, str, str], ReviewFinding] = {}
    duplicates = 0
    for finding in in_scope:
        key = _normalise_key(finding)
        existing = deduped.get(key)
        if existing is None:
            deduped[key] = finding
        else:
            duplicates += 1
            if SEVERITY_ORDER[finding.severity] < SEVERITY_ORDER[existing.severity]:
                deduped[key] = finding

    ranked = tuple(
        sorted(
            deduped.values(),
            key=lambda item: (
                SEVERITY_ORDER[item.severity],
                item.location,
                item.stage,
                item.message,
            ),
        )
    )
    return ranked, duplicates, filtered_out


def _load_rules_from_dir(rules_dir: str | Path) -> tuple[str, ...]:
    root = Path(rules_dir)
    if not root.is_dir():
        return ()
    loaded: list[str] = []
    for path in sorted(root.glob("*.md")):
        if path.is_file():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                loaded.append(f"### Rule: {path.stem}\n\n{text}")
    return tuple(loaded)


def _render_subject(output: Any, to_text: Callable[[Any], str] | None) -> str:
    if to_text is not None:
        return to_text(output)
    if isinstance(output, str):
        return output
    return to_markdown(output)


def _bundled_review_skill(skills_dir: str | Path | None = None) -> Skills[Any]:
    return load_layered_skills(
        "pydantic_ai_factory.methodologies._compartmentalized_review",
        subdir="skills",
        include=("compartmentalized-review",),
        skills_dir=skills_dir,
        duplicate_names="keep_first",
        read_files=True,
    )


@dataclass
class CompartmentalizedReview(Methodology):
    """Three-stage read-only review harness with fixed budget and deterministic post-filtering.

    Stages execute sequentially with fresh context per stage:
    1. ``general`` — general correctness, consistency, and edge-case review.
    2. ``domain_skills`` — review against domain/global standards and skills.
    3. ``team_rules`` — review against organisation-specific rules.

    Zero-config by default: bundles its ``SKILL.md`` via ``importlib.resources``.
    """

    name: ClassVar[str] = "compartmentalized_review"
    version: ClassVar[str] = "1"
    evidence: ClassVar[tuple[type[Any], ...]] = (ReviewStageReport,)
    output_retries: ClassVar[int] = 1

    model: Model | str | None = None
    """Model for the read-only stage reviewers; defaults to the wrapped agent's model."""

    stages: tuple[ReviewStage, ...] = DEFAULT_STAGES
    """Isolated review stages executed in order."""

    domain_rules: tuple[str, ...] = ()
    """Optional domain/global rules injected into the ``domain_skills`` stage."""

    team_rules: tuple[str, ...] = ()
    """Optional team rules injected into the ``team_rules`` stage."""

    team_rules_dir: str | Path | None = None
    """Optional directory of ``*.md`` team rule files loaded into the ``team_rules`` stage."""

    budget: Budget = field(default_factory=lambda: DEFAULT_REVIEW_BUDGET)
    """Wall-clock / token / cost budget enforced across stages via :class:`BudgetGuard`."""

    blocking_severities: tuple[ReviewSeverity, ...] = DEFAULT_BLOCKING_SEVERITIES
    """Unaddressed findings at these severities fail the plain-code gate."""

    scope_filter: ScopeFilter | None = None
    """Optional deterministic predicate keeping only in-scope findings."""

    to_text: Callable[[Any], str] | None = None
    """Optional formatter turning the reviewed output into Markdown/text for the reviewers."""

    capabilities: Sequence[AbstractCapability[Any]] = ()
    """Optional read-only capabilities (e.g. workspace + read-only file tools) for reviewers."""

    max_revisions: int = 0
    """Optional ``ModelRetry`` rounds asking the author agent to fix blocking findings."""

    skills_dir: str | Path | None = None
    """Optional override directory for custom skills; ``None`` uses bundled ``SKILL.md``."""

    id: str | None = "compartmentalized_review"
    """Stable capability ID."""

    _revisions: int = field(default=0, init=False, repr=False, compare=False)
    _skills: AbstractCapability[Any] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        problems: list[str] = []
        stage_tuple = tuple(self.stages)
        if not stage_tuple:
            problems.append("at least one ReviewStage is required")
        seen_names: set[str] = set()
        for stage in stage_tuple:
            if not isinstance(stage, ReviewStage):  # pyright: ignore[reportUnnecessaryIsInstance]
                problems.append(f"every stage must be a ReviewStage, not {stage!r}")
                continue
            if stage.name in seen_names:
                problems.append(f"duplicate review stage name {stage.name!r}")
            seen_names.add(stage.name)
        if not isinstance(self.budget, Budget):  # pyright: ignore[reportUnnecessaryIsInstance]
            problems.append("budget must be a Budget instance")
        if self.max_revisions < 0:
            problems.append("max_revisions must be 0 or more")
        if problems:
            raise MethodologyDefinitionError(f"methodology {self.name!r}", problems)
        self.stages = stage_tuple
        self.domain_rules = tuple(self.domain_rules)
        self.team_rules = tuple(self.team_rules)
        self.blocking_severities = tuple(self.blocking_severities)
        self.capabilities = tuple(self.capabilities)
        setattr(self, "output_retries", self.max_revisions)  # noqa: B010
        self._skills = _bundled_review_skill(self.skills_dir)

    def apply(self, visitor: Callable[[AbstractCapability[Any]], None]) -> None:
        apply_with_skills(self, self._skills, visitor)

    def visit_and_replace(
        self, visitor: Callable[[AbstractCapability[Any]], AbstractCapability[Any] | None]
    ) -> AbstractCapability[Any] | None:
        return visit_and_replace_skills(self, self._skills, visitor)

    async def for_run(self, ctx: RunContext[Any]) -> AbstractCapability[Any]:
        fresh = type(self)(
            model=self.model,
            stages=self.stages,
            domain_rules=self.domain_rules,
            team_rules=self.team_rules,
            team_rules_dir=self.team_rules_dir,
            budget=self.budget,
            blocking_severities=self.blocking_severities,
            scope_filter=self.scope_filter,
            to_text=self.to_text,
            capabilities=self.capabilities,
            max_revisions=self.max_revisions,
            skills_dir=self.skills_dir,
            id=self.id,
        )
        fresh._skills = None
        return await attach_skills(fresh, self._skills, ctx)

    def get_instructions(self) -> Any:
        return None if self._skills is None else self._skills.get_instructions()

    def get_toolset(self) -> Any:
        return None if self._skills is None else self._skills.get_toolset()

    def _effective_rules_for(self, stage: ReviewStage) -> tuple[str, ...]:
        extra: list[str] = list(stage.rules)
        if stage.name == "domain_skills":
            extra.extend(self.domain_rules)
        elif stage.name == "team_rules":
            extra.extend(self.team_rules)
            if self.team_rules_dir is not None:
                extra.extend(_load_rules_from_dir(self.team_rules_dir))
        return tuple(extra)

    async def run_review(
        self,
        subject_text: str,
        *,
        model: Any,
        deps: Any = None,
        usage: RunUsage | None = None,
        usage_limits: UsageLimits | None = None,
    ) -> ReviewStageReport:
        """Execute all configured read-only review stages sequentially and post-filter findings."""
        review_started = time.monotonic()
        shared_caps = [_as_read_only_capability(cap) for cap in self.capabilities]
        stage_results: list[ReviewStageResult] = []
        raw_findings: list[ReviewFinding] = []
        overall_phase: BudgetPhase = "explore"
        accumulated_usage = UsageSummary()

        for stage in self.stages:
            elapsed = time.monotonic() - review_started
            overall_phase = self.budget.phase(accumulated_usage, elapsed_seconds=elapsed)
            if self.budget.exceeded_reason(accumulated_usage, elapsed_seconds=elapsed) is not None:
                stage_results.append(
                    ReviewStageResult(
                        stage=stage.name,
                        status="not_evaluated",
                        budget_phase=overall_phase,
                        reason="review budget exhausted before stage started",
                    )
                )
                continue

            stage_start = time.monotonic()
            rules = self._effective_rules_for(stage)
            stage_prompt_parts = [f"## Review Stage: {stage.name}", "", stage.instructions]
            if rules:
                stage_prompt_parts.extend(["", "## Rules and Standards", "", *rules])
            stage_prompt_parts.extend(["", "## Work Under Review", "", subject_text])
            prompt = "\n".join(stage_prompt_parts)

            stage_caps: list[AbstractCapability[Any]] = [
                *shared_caps,
                *(_as_read_only_capability(cap) for cap in stage.capabilities),
                BudgetGuard(self.budget, prior_usage=accumulated_usage),
            ]
            reviewer = Agent(
                model,
                name=f"compartmentalized_review_{stage.name}",
                instructions=stage.instructions,
                output_type=_StageReviewOutput,
                capabilities=stage_caps,
            )

            effective_limits = usage_limits
            if usage_limits is not None and usage is not None:
                remaining_caller_reqs = (
                    max(0, usage_limits.request_limit - usage.requests)
                    if usage_limits.request_limit is not None
                    else None
                )
                remaining_caller_tools = (
                    max(0, usage_limits.tool_calls_limit - usage.tool_calls)
                    if usage_limits.tool_calls_limit is not None
                    else None
                )
                effective_limits = replace(
                    usage_limits,
                    request_limit=remaining_caller_reqs,
                    tool_calls_limit=remaining_caller_tools,
                )
            if self.budget.max_requests is not None:
                remaining_reqs = max(0, self.budget.max_requests - accumulated_usage.requests)
                if effective_limits is None:
                    effective_limits = UsageLimits(request_limit=remaining_reqs)
                else:
                    existing_limit = effective_limits.request_limit
                    merged_limit = (
                        remaining_reqs
                        if existing_limit is None
                        else min(existing_limit, remaining_reqs)
                    )
                    effective_limits = replace(effective_limits, request_limit=merged_limit)

            stage_run_usage = RunUsage()
            try:
                coro = reviewer.run(
                    prompt,
                    deps=deps,
                    usage=stage_run_usage,
                    usage_limits=effective_limits,
                )
                if self.budget.max_wall_seconds is not None:
                    remaining_wall = max(0.001, self.budget.max_wall_seconds - elapsed)
                    result = await asyncio.wait_for(coro, timeout=remaining_wall)
                else:
                    result = await coro
                stage_elapsed = time.monotonic() - stage_start
                stage_usage = UsageSummary.from_run_usage(
                    stage_run_usage, wall_seconds=stage_elapsed
                )
                accumulated_usage = accumulated_usage + stage_usage
                total_elapsed = time.monotonic() - review_started
                stage_phase = self.budget.phase(accumulated_usage, elapsed_seconds=total_elapsed)
                overall_phase = stage_phase
                converted = tuple(
                    ReviewFinding(
                        stage=stage.name,
                        severity=item.severity,
                        category=item.category,
                        location=item.location,
                        message=item.message,
                        suggestion=item.suggestion,
                    )
                    for item in result.output.findings
                )
                raw_findings.extend(converted)
                stage_results.append(
                    ReviewStageResult(
                        stage=stage.name,
                        status="completed",
                        findings=converted,
                        budget_phase=stage_phase,
                        wall_seconds=round(stage_elapsed, 4),
                    )
                )
            except Exception as exc:
                stage_elapsed = time.monotonic() - stage_start
                stage_usage = UsageSummary.from_run_usage(
                    stage_run_usage, wall_seconds=stage_elapsed
                )
                accumulated_usage = accumulated_usage + stage_usage
                total_elapsed = time.monotonic() - review_started
                overall_phase = self.budget.phase(accumulated_usage, elapsed_seconds=total_elapsed)
                stage_results.append(
                    ReviewStageResult(
                        stage=stage.name,
                        status="failed",
                        budget_phase=overall_phase,
                        wall_seconds=round(stage_elapsed, 4),
                        reason=f"{type(exc).__name__}: {exc}",
                    )
                )
            finally:
                if usage is not None:
                    usage.incr(stage_run_usage)

        filtered, dedup_count, scope_excluded = post_filter_findings(
            raw_findings, scope_filter=self.scope_filter
        )
        counts: dict[str, int] = {level: 0 for level in SEVERITY_ORDER}
        for finding in filtered:
            counts[finding.severity] = counts.get(finding.severity, 0) + 1

        return ReviewStageReport(
            stages=tuple(stage_results),
            findings=filtered,
            severity_counts=counts,
            deduplicated_count=dedup_count,
            filtered_out_count=scope_excluded,
            budget_phase=overall_phase,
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
        reviewer_model: Any = self.model if self.model is not None else ctx.model
        subject_text = _render_subject(output, self.to_text)
        report = await self.run_review(
            subject_text,
            model=reviewer_model,
            deps=ctx.deps,
            usage=ctx.usage,
            usage_limits=ctx.usage_limits,
        )
        await self.record(ctx, report)

        blocking = report.blocking_findings(self.blocking_severities)
        if blocking and self._revisions < self.max_revisions:
            self._revisions += 1
            summary = "\n".join(
                f"- [{f.severity}] ({f.stage}) {f.location + ': ' if f.location else ''}{f.message}"
                for f in blocking
            )
            raise ModelRetry(
                f"Compartmentalized review found {len(blocking)} blocking finding(s). "
                f"Address them and resubmit:\n{summary}"
            )
        return output

    def judge(self, output: Artifact[Any], evidence: Evidence) -> Verdict:
        """Plain-code gate: all stages completed and zero unaddressed blocking findings."""
        del output
        reports = evidence.of(ReviewStageReport)
        if not reports:
            return failed("no compartmentalized review report recorded")
        latest = reports[-1].payload
        reasons: list[str] = []
        incomplete = [stage for stage in latest.stages if stage.status != "completed"]
        if not latest.stages:
            reasons.append("review ran zero stages")
        elif incomplete:
            names = ", ".join(f"{s.stage} ({s.status})" for s in incomplete)
            reasons.append(f"review stages did not complete: {names}")

        blocking = latest.blocking_findings(self.blocking_severities)
        if blocking:
            details = "; ".join(f"[{f.severity}] {f.stage}: {f.message}" for f in blocking[:5])
            extra = f" (+{len(blocking) - 5} more)" if len(blocking) > 5 else ""
            reasons.append(f"{len(blocking)} blocking finding(s): {details}{extra}")

        if reasons:
            return failed("; ".join(reasons))
        return passed(
            f"{len(latest.stages)} review stage(s) completed, "
            f"0 blocking findings ({len(latest.findings)} total)"
        )


def compartmentalized_review(
    *, model: Model | str | None = None, **kwargs: Any
) -> CompartmentalizedReview:
    """Build a zero-config :class:`CompartmentalizedReview` methodology."""
    if model is not None:
        kwargs["model"] = model
    return CompartmentalizedReview(**kwargs)
