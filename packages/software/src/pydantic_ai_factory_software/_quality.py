"""The Quality station: parallel clean-room checks, review, holdout, and Green Lane."""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import inspect
import os
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import anyio
from pydantic import Field
from pydantic_ai import Agent
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage, UsageLimits

from pydantic_ai_factory import (
    Artifact,
    Budget,
    Checkpoint,
    Evidence,
    FactoryDefinitionError,
    Gate,
    Station,
    StationContext,
    Verdict,
    failed,
    gate,
    passed,
    station,
)
from pydantic_ai_factory.contracts import Record
from pydantic_ai_factory.methodologies import (
    DEFAULT_BLOCKING_SEVERITIES,
    CompartmentalizedReview,
    HoldoutReport,
    HoldoutScenario,
    HoldoutVerification,
    ReviewFinding,
    ReviewSeverity,
    ReviewStageReport,
)
from pydantic_ai_factory.stations import UsageSummary

from ._build import BuildBundle, CheckResult, ValidationReport, render_build_markdown

DEFAULT_HIGH_RISK_PATTERNS: tuple[str, ...] = (
    "*auth*",
    "*security*",
    "*migration*",
    "*migrations*",
    "*billing*",
    "*payment*",
    "*crypto*",
    "pyproject.toml",
    "uv.lock",
    ".github/workflows/*",
    "Dockerfile*",
)
"""Glob patterns for paths that elevate risk and require human sign-off."""

_MAX_CHECK_OUTPUT_CHARS = 4000
_UNSET: Any = object()


def _count_patch_changed_lines(git_patch: str) -> int:
    """Count added and removed lines in a unified git patch."""
    count = 0
    for line in git_patch.splitlines():
        if line.startswith(("+++", "---", "diff --git", "@@")):
            continue
        if line.startswith(("+", "-")):
            count += 1
    return count


def _matches_any(path: str, patterns: Sequence[str]) -> str | None:
    normalised = path.replace("\\", "/")
    while normalised.startswith("./"):
        normalised = normalised[2:]
    basename = normalised.rsplit("/", 1)[-1]
    for pattern in patterns:
        if fnmatch.fnmatch(normalised, pattern) or fnmatch.fnmatch(basename, pattern):
            return pattern
    return None


@dataclass(frozen=True)
class RiskPolicy:
    """Deterministic risk policy controlling the Quality station's Green Lane checkpoint.

    Changes whose assessed ``risk_score`` is at or below ``green_lane_threshold`` (and
    whose verification checks all passed) travel the Green Lane without pausing for a
    person. Higher-risk changes pause at a :class:`~pydantic_ai_factory.Checkpoint`.
    """

    high_risk_patterns: tuple[str, ...] = DEFAULT_HIGH_RISK_PATTERNS
    max_green_lane_files: int = 10
    max_green_lane_changed_lines: int = 300
    green_lane_threshold: float = 0.4
    high_risk_path_weight: float = 0.5
    large_diff_weight: float = 0.35
    many_files_weight: float = 0.25
    medium_finding_weight: float = 0.15

    def __post_init__(self) -> None:
        problems: list[str] = []
        if not 0.0 <= self.green_lane_threshold <= 1.0:
            problems.append("green_lane_threshold must be between 0.0 and 1.0")
        if self.max_green_lane_files < 1:
            problems.append("max_green_lane_files must be at least 1")
        if self.max_green_lane_changed_lines < 1:
            problems.append("max_green_lane_changed_lines must be at least 1")
        if problems:
            raise FactoryDefinitionError("RiskPolicy", problems)

    def assess(
        self,
        bundle: BuildBundle,
        review: ReviewStageReport | None = None,
    ) -> tuple[float, tuple[str, ...]]:
        """Return ``(risk_score, reasons)`` deterministically for a build and review."""
        score = 0.0
        reasons: list[str] = []

        matched_paths: list[str] = []
        for path in bundle.changed_files:
            pattern = _matches_any(path, self.high_risk_patterns)
            if pattern is not None:
                matched_paths.append(f"{path} ({pattern})")
        if matched_paths:
            score += self.high_risk_path_weight
            sample = ", ".join(matched_paths[:3])
            reasons.append(f"touches high-risk path(s): {sample}")

        if len(bundle.changed_files) > self.max_green_lane_files:
            score += self.many_files_weight
            reasons.append(
                f"touches {len(bundle.changed_files)} files (limit {self.max_green_lane_files})"
            )

        changed_lines = _count_patch_changed_lines(bundle.git_patch)
        if changed_lines > self.max_green_lane_changed_lines:
            score += self.large_diff_weight
            reasons.append(
                f"modifies {changed_lines} lines (limit {self.max_green_lane_changed_lines})"
            )

        if review is not None:
            medium_count = sum(
                1 for item in review.findings if item.severity == "medium" and not item.addressed
            )
            if medium_count > 0:
                score += min(0.45, medium_count * self.medium_finding_weight)
                reasons.append(f"{medium_count} unaddressed medium-severity review finding(s)")

        bounded = round(min(1.0, max(0.0, score)), 4)
        return bounded, tuple(reasons)


class QualityReport(Record):
    """Immutable quality verdict and evidence bundle handed from Quality to Release."""

    bundle: BuildBundle = Field(description="The immutable BuildBundle that was verified.")
    clean_room: ValidationReport = Field(
        default_factory=ValidationReport,
        description="Deterministic checks run in a clean-room copy of the build.",
    )
    review: ReviewStageReport | None = Field(
        default=None,
        description="Three-stage compartmentalized review report, when enabled.",
    )
    holdout: HoldoutReport | None = Field(
        default=None,
        description="Hidden holdout verification report, when configured.",
    )
    risk_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Deterministic risk score in [0.0, 1.0].",
    )
    risk_reasons: tuple[str, ...] = Field(
        default=(),
        description="Plain-English factors that contributed to risk_score.",
    )
    green_lane: bool = Field(
        default=False,
        description="True when all verification checks passed within the Green Lane risk limit.",
    )
    blocking_severities: tuple[ReviewSeverity, ...] = Field(
        default=DEFAULT_BLOCKING_SEVERITIES,
        description="Review severities that count as blocking for this quality report.",
    )
    fail_on_flaky: bool = Field(
        default=True,
        description="Whether flaky holdout scenarios fail this quality report.",
    )

    @property
    def all_passed(self) -> bool:
        """True when clean-room checks, review (if enabled), and holdout (if enabled) passed."""
        if not self.clean_room.all_passed:
            return False
        if self.review is not None:
            if not self.review.stages or any(
                stage.status != "completed" for stage in self.review.stages
            ):
                return False
            if self.review.blocking_findings(self.blocking_severities):
                return False
        return not (
            self.holdout is not None
            and (
                not self.holdout.all_passed
                or (self.fail_on_flaky and bool(self.holdout.flaky_scenarios))
            )
        )


def render_quality_markdown(report: QualityReport) -> str:
    """Render a :class:`QualityReport` as a concise Markdown summary."""
    lane = "Green Lane (auto-proceed)" if report.green_lane else "Human review required"
    lines = [
        "# Quality Report",
        "",
        f"- **Risk score:** `{report.risk_score:.2f}` ({lane})",
        f"- **Changed files:** {len(report.bundle.changed_files)}",
    ]
    if report.risk_reasons:
        lines.append(f"- **Risk factors:** {'; '.join(report.risk_reasons)}")

    lines.extend(["", "## Clean-room checks", ""])
    if report.clean_room.checks:
        for check in report.clean_room.checks:
            mark = "PASS" if check.passed else f"FAIL (exit {check.exit_code})"
            lines.append(f"- **{check.name}** (`{check.command}`): {mark}")
    else:
        lines.append("- None configured.")

    if report.review is not None:
        lines.extend(["", "## Compartmentalized review", ""])
        for stage in report.review.stages:
            lines.append(f"- **{stage.stage}**: {stage.status} ({len(stage.findings)} raw)")
        if report.review.findings:
            lines.append("")
            for finding in report.review.findings:
                loc = f" (`{finding.location}`)" if finding.location else ""
                lines.append(f"- [{finding.severity.upper()}]{loc} {finding.message}")
        else:
            lines.append("- No findings after post-filtering.")

    if report.holdout is not None:
        lines.extend(["", "## Holdout verification", ""])
        passed_count = sum(1 for item in report.holdout.results if item.passed)
        total = len(report.holdout.results)
        lines.append(f"- Scenarios passed: {passed_count}/{total}")
        if report.holdout.flaky_scenarios:
            names = ", ".join(item.name for item in report.holdout.flaky_scenarios)
            lines.append(f"- Flaky scenarios: {names}")

    return "\n".join(lines)


CleanRoomRunner = Callable[
    [BuildBundle],
    ValidationReport | Awaitable[ValidationReport],
]
"""Callable executing deterministic clean-room checks against a :class:`BuildBundle`."""


def _run_clean_room_sync(
    bundle: BuildBundle,
    *,
    repo_path: Path | None,
    checks: tuple[tuple[str, str], ...],
    timeout_seconds: float,
) -> ValidationReport:
    if not checks:
        return ValidationReport(checks=(), attempts=1)
    if repo_path is None:
        results = tuple(
            CheckResult(
                name=check_name,
                command=cmd,
                exit_code=-1,
                passed=False,
                output="clean-room runner requires repo_path or clean_room_runner",
            )
            for check_name, cmd in checks
        )
        return ValidationReport(checks=results, attempts=1)

    tmp_root = Path(tempfile.mkdtemp(prefix="paf-clean-room-"))
    worktree_dir = tmp_root / "wt"
    ref = bundle.base_sha or "HEAD"
    created = False
    try:
        add_proc = subprocess.run(
            ["git", "-C", str(repo_path), "worktree", "add", "--detach", str(worktree_dir), ref],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        if add_proc.returncode != 0:
            err = (add_proc.stderr or add_proc.stdout).strip()[:_MAX_CHECK_OUTPUT_CHARS]
            return ValidationReport(
                checks=(
                    CheckResult(
                        name="clean_room_checkout",
                        command=f"git worktree add --detach {ref}",
                        exit_code=add_proc.returncode,
                        passed=False,
                        output=err,
                    ),
                ),
                attempts=1,
            )
        created = True

        if bundle.git_patch.strip():
            apply_proc = subprocess.run(
                ["git", "-C", str(worktree_dir), "apply", "--index", "--whitespace=nowarn", "-"],
                input=bundle.git_patch.encode("utf-8"),
                capture_output=True,
                timeout=timeout_seconds,
                check=False,
            )
            if apply_proc.returncode != 0:
                err_bytes = apply_proc.stderr or apply_proc.stdout
                err = err_bytes.decode("utf-8", errors="replace").strip()[:_MAX_CHECK_OUTPUT_CHARS]
                return ValidationReport(
                    checks=(
                        CheckResult(
                            name="clean_room_apply_patch",
                            command="git apply -",
                            exit_code=apply_proc.returncode,
                            passed=False,
                            output=err,
                        ),
                    ),
                    attempts=1,
                )

        check_results: list[CheckResult] = []
        for check_name, cmd in checks:
            started = time.monotonic()
            proc = subprocess.Popen(
                cmd,
                shell=True,
                cwd=str(worktree_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=(os.name != "nt"),
            )
            try:
                stdout, stderr = proc.communicate(timeout=timeout_seconds)
                elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
                combined = ((stdout or "") + "\n" + (stderr or "")).strip()
                check_results.append(
                    CheckResult(
                        name=check_name,
                        command=cmd,
                        exit_code=proc.returncode,
                        passed=proc.returncode == 0,
                        output=combined[:_MAX_CHECK_OUTPUT_CHARS],
                        duration_ms=elapsed_ms,
                    )
                )
            except subprocess.TimeoutExpired:
                if os.name != "nt":
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
                try:
                    proc.communicate(timeout=5.0)
                except subprocess.TimeoutExpired:
                    if proc.stdout is not None:
                        proc.stdout.close()
                    if proc.stderr is not None:
                        proc.stderr.close()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=5.0)
                elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
                check_results.append(
                    CheckResult(
                        name=check_name,
                        command=cmd,
                        exit_code=-1,
                        passed=False,
                        output=f"timed out after {timeout_seconds:.1f}s",
                        duration_ms=elapsed_ms,
                    )
                )
        return ValidationReport(checks=tuple(check_results), attempts=1)
    finally:
        if created:
            subprocess.run(
                ["git", "-C", str(repo_path), "worktree", "remove", "--force", str(worktree_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
        shutil.rmtree(tmp_root, ignore_errors=True)


def _normalise_diff_path(raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if cleaned.startswith(("a/", "b/")):
        cleaned = cleaned[2:]
    return cleaned


def _changed_files_scope_filter(changed_files: tuple[str, ...]) -> Callable[[ReviewFinding], bool]:
    """Keep general findings (no location) and findings referencing a changed file."""
    normalised = {_normalise_diff_path(path) for path in changed_files}

    def _in_scope(finding: ReviewFinding) -> bool:
        loc = finding.location.strip()
        if not loc:
            return True
        path_part = _normalise_diff_path(loc.split(":", 1)[0])
        return path_part in normalised

    return _in_scope


def _format_bundle_for_review(bundle: BuildBundle) -> str:
    sections = [
        render_build_markdown(bundle),
        "",
        "## Unified Diff",
        "",
        "```diff",
        bundle.git_patch.strip() or "(empty diff)",
        "```",
    ]
    return "\n".join(sections)


def make_quality_gate(
    *,
    blocking_severities: Sequence[ReviewSeverity] = DEFAULT_BLOCKING_SEVERITIES,
    fail_on_flaky: bool = True,
    name: str = "quality_is_verified",
) -> Gate[QualityReport]:
    """Return a plain-code gate verifying clean-room checks, review, and holdout results."""
    blocking_tuple = tuple(blocking_severities)

    @gate(name=name, version="1")
    def _verify(output: Artifact[QualityReport], evidence: Evidence) -> Verdict:
        del evidence
        report = output.payload
        problems: list[str] = []

        if not report.clean_room.all_passed:
            failed_names = ", ".join(
                f"{item.name} (exit {item.exit_code})" for item in report.clean_room.failed_checks
            )
            problems.append(f"clean-room checks failed: {failed_names}")

        if report.review is not None:
            incomplete = [
                f"{stage.stage} ({stage.status})"
                for stage in report.review.stages
                if stage.status != "completed"
            ]
            if incomplete:
                problems.append(f"review stages did not complete: {', '.join(incomplete)}")
            blocking = report.review.blocking_findings(blocking_tuple)
            if blocking:
                summary = "; ".join(f"[{item.severity}] {item.message}" for item in blocking[:5])
                problems.append(
                    f"{len(blocking)} blocking review finding(s) remain unaddressed: {summary}"
                )

        if report.holdout is not None:
            if not report.holdout.all_passed:
                problems.append(
                    f"{len(report.holdout.failed_scenarios)} of {len(report.holdout.results)} "
                    f"hidden holdout scenario(s) failed"
                )
            if fail_on_flaky and report.holdout.flaky_scenarios:
                problems.append(
                    f"{len(report.holdout.flaky_scenarios)} hidden holdout scenario(s) were flaky"
                )

        if problems:
            return failed("; ".join(problems))
        return passed("quality verified")

    return _verify


quality_is_verified = make_quality_gate()
"""Default plain-code gate for :func:`quality_station`."""


def quality_station(
    model: Model | str | None = None,
    *,
    name: str = "quality",
    repo_path: str | Path | None = None,
    checks: Sequence[tuple[str, str]] = (),
    clean_room_runner: CleanRoomRunner | None = None,
    clean_room_timeout_seconds: float = 120.0,
    review: CompartmentalizedReview | bool | None = _UNSET,
    changed_lines_only: bool = True,
    holdout: HoldoutVerification | Sequence[HoldoutScenario] | None = None,
    methods: Sequence[AbstractCapability[Any]] = (),
    risk_policy: RiskPolicy = RiskPolicy(),
    approval: bool | Checkpoint | None = None,
    approvers: Sequence[str] = (),
    budget: Budget | None = None,
    version: str = "1",
) -> Station[BuildBundle, QualityReport]:
    """Build the Quality station: parallel clean-room tests, review, holdout, and Green Lane.

    Takes an immutable :class:`BuildBundle` and runs up to three independent checks in
    parallel:

    1. **Clean-room runner**: checks out ``bundle.base_sha`` in a fresh temporary git
       worktree, applies ``bundle.git_patch``, and runs ``checks`` (or invokes
       ``clean_room_runner``).
    2. **Compartmentalized review**: runs :class:`CompartmentalizedReview` (read-only
       harness with fixed budget and severity filters) over the diff.
    3. **Holdout verification**: runs :class:`HoldoutVerification` over hidden scenarios
       held outside the builder's context.

    ``methods`` accepts any sequence of Pydantic AI ``AbstractCapability`` instances
    (uniform across all four software station builders): :class:`CompartmentalizedReview`
    and :class:`HoldoutVerification` configure the review and holdout branches, while
    additional capabilities (such as :class:`CompoundLearning`) run on a post-quality
    auditor agent over the rendered report.

    A deterministic :class:`RiskPolicy` scores the change and sets ``green_lane``. By
    default (``approval=None``), low-risk passing changes take the Green Lane without
    pausing, while high-risk changes pause at a :class:`Checkpoint` for human sign-off.
    """
    for item in methods:
        if not isinstance(item, AbstractCapability):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise FactoryDefinitionError(
                f"quality station {name!r}",
                [f"{item!r} is not a methodology capability; pass AbstractCapability instances"],
            )
    method_reviews = [m for m in methods if isinstance(m, CompartmentalizedReview)]
    method_holdouts = [m for m in methods if isinstance(m, HoldoutVerification)]
    extra_methods = [
        m for m in methods if not isinstance(m, (CompartmentalizedReview, HoldoutVerification))
    ]

    review_method: CompartmentalizedReview | None
    if review is _UNSET:
        if method_reviews:
            review_method = method_reviews[-1]
        elif not methods:
            review_method = CompartmentalizedReview(model=model)
        else:
            review_method = None
    elif review is True:
        review_method = CompartmentalizedReview(model=model)
    elif review is False or review is None:
        review_method = None
    elif isinstance(review, CompartmentalizedReview):  # pyright: ignore[reportUnnecessaryIsInstance]
        review_method = review
    else:
        raise FactoryDefinitionError(
            f"quality station {name!r}",
            [f"review must be a CompartmentalizedReview, bool, or None, not {review!r}"],
        )

    if review_method is not None and review_method.model is None and model is None:
        raise FactoryDefinitionError(
            f"quality station {name!r}",
            ["provide a model for quality_station when compartmentalized review is enabled"],
        )

    if extra_methods and model is None:
        raise FactoryDefinitionError(
            f"quality station {name!r}",
            ["provide a model for quality_station when extra methods are attached"],
        )

    holdout_method: HoldoutVerification | None
    if holdout is None:
        holdout_method = method_holdouts[-1] if method_holdouts else None
    elif isinstance(holdout, HoldoutVerification):
        holdout_method = holdout
    else:
        scenarios = tuple(holdout)
        holdout_method = HoldoutVerification(scenarios=scenarios) if scenarios else None

    quality_method_agent: Agent[None, str] | None = None
    if extra_methods and model is not None:
        quality_method_agent = Agent(
            model,
            name=f"{name}_methods",
            instructions=(
                "Apply the attached methodology capabilities to the quality report and "
                "record any required evidence."
            ),
            capabilities=extra_methods,
        )

    declared_agents: list[Agent[None, str]] = []
    if (review_method is not None or holdout_method is not None) and model is not None:
        declared_caps: list[AbstractCapability[Any]] = []
        if review_method is not None:
            declared_caps.append(review_method)
        if holdout_method is not None:
            declared_caps.append(holdout_method)
        declared_agents.append(
            Agent(
                model,
                name=f"{name}_verifier",
                instructions=(
                    "Verify code quality using compartmentalised review and holdout checks."
                ),
                capabilities=declared_caps,
            )
        )
    if quality_method_agent is not None:
        declared_agents.append(quality_method_agent)

    checks_tuple = tuple(checks)
    resolved_repo = Path(repo_path) if repo_path is not None else None
    blocking_severities = (
        review_method.blocking_severities
        if review_method is not None
        else DEFAULT_BLOCKING_SEVERITIES
    )
    fail_on_flaky = holdout_method.fail_on_flaky if holdout_method is not None else True

    station_gate = make_quality_gate(
        blocking_severities=blocking_severities,
        fail_on_flaky=fail_on_flaky,
    )

    resolved_approval: bool | Checkpoint
    if approval is None:
        resolved_approval = Checkpoint(
            when=lambda output, _ev: not output.payload.green_lane,
            approvers=tuple(approvers),
            reason="Risk policy requires human review before release.",
        )
    else:
        resolved_approval = approval

    @station(
        name=name,
        gate=station_gate,
        approval=resolved_approval,
        version=version,
        budget=budget,
        agents=declared_agents,
    )
    async def quality(ctx: StationContext[Any], bundle: BuildBundle) -> QualityReport:
        clean_room_result: ValidationReport = ValidationReport()
        review_result: ReviewStageReport | None = None
        holdout_result: HoldoutReport | None = None

        async def _run_clean_room_branch() -> None:
            nonlocal clean_room_result
            if clean_room_runner is not None:
                res = clean_room_runner(bundle)
                clean_room_result = await res if inspect.isawaitable(res) else res
            else:
                clean_room_result = await asyncio.to_thread(
                    _run_clean_room_sync,
                    bundle,
                    repo_path=resolved_repo,
                    checks=checks_tuple,
                    timeout_seconds=clean_room_timeout_seconds,
                )

        async def _run_review_branch() -> None:
            nonlocal review_result
            if review_method is None:
                return
            active_review = review_method
            if changed_lines_only and active_review.scope_filter is None and bundle.changed_files:
                active_review = replace(
                    active_review,
                    scope_filter=_changed_files_scope_filter(bundle.changed_files),
                )
            reviewer_model: Any = active_review.model if active_review.model is not None else model
            subject = _format_bundle_for_review(bundle)
            session = ctx._session  # pyright: ignore[reportPrivateUsage]
            active_budgets = session.budgets or (
                ((session.budget, session.prior_usage),) if session.budget is not None else ()
            )
            inherited_limits: UsageLimits | None = None
            if active_budgets:
                primary_budget, primary_prior = active_budgets[0]
                inherited_limits = primary_budget.to_usage_limits(
                    spent=primary_prior + session.usage,
                )
            review_usage = RunUsage()
            try:
                review_result = await active_review.run_review(
                    subject,
                    model=reviewer_model,
                    deps=ctx.deps,
                    usage=review_usage,
                    usage_limits=inherited_limits,
                )
            finally:
                session.usage = session.usage + UsageSummary.from_run_usage(review_usage)

        async def _run_holdout_branch() -> None:
            nonlocal holdout_result
            if holdout_method is None:
                return
            holdout_result = await holdout_method.run_scenarios(
                bundle, None, round_number=ctx.attempt
            )

        async with anyio.create_task_group() as tg:
            tg.start_soon(_run_clean_room_branch)
            if review_method is not None:
                tg.start_soon(_run_review_branch)
            if holdout_method is not None:
                tg.start_soon(_run_holdout_branch)

        await ctx.record(clean_room_result, type="CleanRoomValidation")
        if review_result is not None:
            await ctx.record(review_result)
        if holdout_result is not None:
            await ctx.record(holdout_result)

        risk_score, risk_reasons = risk_policy.assess(bundle, review_result)

        all_checks_ok = clean_room_result.all_passed
        if review_result is not None:
            stages_ok = bool(review_result.stages) and all(
                stage.status == "completed" for stage in review_result.stages
            )
            all_checks_ok = (
                all_checks_ok
                and stages_ok
                and not review_result.blocking_findings(blocking_severities)
            )
        if holdout_result is not None:
            all_checks_ok = (
                all_checks_ok
                and holdout_result.all_passed
                and not (fail_on_flaky and holdout_result.flaky_scenarios)
            )

        green_lane = all_checks_ok and risk_score <= risk_policy.green_lane_threshold

        report = QualityReport(
            bundle=bundle,
            clean_room=clean_room_result,
            review=review_result,
            holdout=holdout_result,
            risk_score=risk_score,
            risk_reasons=risk_reasons,
            green_lane=green_lane,
            blocking_severities=(
                review_method.blocking_severities
                if review_method is not None
                else DEFAULT_BLOCKING_SEVERITIES
            ),
            fail_on_flaky=holdout_method.fail_on_flaky if holdout_method is not None else True,
        )
        if quality_method_agent is not None:
            await ctx.run_agent(quality_method_agent, render_quality_markdown(report))
        return report

    return quality


__all__ = [
    "DEFAULT_HIGH_RISK_PATTERNS",
    "CleanRoomRunner",
    "QualityReport",
    "RiskPolicy",
    "make_quality_gate",
    "quality_is_verified",
    "quality_station",
    "render_quality_markdown",
]
