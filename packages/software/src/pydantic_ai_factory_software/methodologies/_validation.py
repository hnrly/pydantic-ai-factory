"""InnerLoopValidation methodology: uValidate-style fast checks + bounded auto-fix."""

from __future__ import annotations

import copy
import time
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, cast

import yaml
from pydantic import Field
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability, CombinedCapability, OutputContext
from pydantic_ai.workspaces import Workspace
from pydantic_ai_harness.skills import Skills

from pydantic_ai_factory import Artifact, Evidence, Methodology, Verdict, failed, passed
from pydantic_ai_factory.contracts import Record
from pydantic_ai_factory.methodologies import load_packaged_skills

from .._build import CheckResult, ValidationReport

VALIDATION_CONFIG_PATHS: tuple[str, ...] = (
    ".factory/validation.yaml",
    ".factory/validation.yml",
)
"""Repository-relative paths checked when discovering validation config automatically."""

_MAX_OUTPUT_CHARS = 4000
_CURRENT_VALIDATION_REPORT: ContextVar[ValidationReport | None] = ContextVar(
    "pydantic_ai_factory_software_current_validation_report",
    default=None,
)


def current_validation_report() -> ValidationReport | None:
    """Return the latest :class:`ValidationReport` recorded in the current async task."""
    return _CURRENT_VALIDATION_REPORT.get()


def reset_validation_report() -> None:
    """Clear any task-local :class:`ValidationReport` left by an earlier run."""
    _CURRENT_VALIDATION_REPORT.set(None)


class ValidationCheck(Record):
    """One deterministic command executed during inner-loop validation."""

    name: str = Field(min_length=1, description="Short identifier such as 'ruff' or 'pytest'.")
    command: str = Field(min_length=1, description="Shell command to execute in the workspace.")
    timeout_seconds: float = Field(default=120.0, gt=0, description="Per-check timeout in seconds.")
    working_dir: str | None = Field(
        default=None, description="Optional subdirectory relative to the workspace root."
    )


class ValidationConfig(Record):
    """Parsed `.factory/validation.yaml` configuration."""

    checks: tuple[ValidationCheck, ...] = Field(
        default=(), description="Ordered deterministic checks to run."
    )
    max_retries: int = Field(
        default=3, ge=0, description="Maximum auto-fix retries via ModelRetry."
    )


def parse_validation_yaml(content: str) -> ValidationConfig:
    """Parse a `.factory/validation.yaml` document into a :class:`ValidationConfig`."""
    raw: Any = yaml.safe_load(content)
    if raw is None:
        return ValidationConfig()
    if not isinstance(raw, dict):
        raise ValueError("validation.yaml root must be a YAML mapping")
    mapping = cast("dict[str, Any]", raw)
    checks_raw: Any = mapping.get("checks", [])
    if checks_raw is None:
        checks_raw = []
    if not isinstance(checks_raw, list):
        raise ValueError("validation.yaml 'checks' must be a list")
    items = cast("list[Any]", checks_raw)
    checks: list[ValidationCheck] = []
    for index, entry in enumerate(items):
        if isinstance(entry, str):
            checks.append(ValidationCheck(name=f"check-{index + 1}", command=entry))
        elif isinstance(entry, dict):
            checks.append(ValidationCheck.model_validate(entry))
        else:
            raise ValueError(f"validation.yaml check #{index + 1} must be a mapping or command str")
    max_retries_raw: Any = mapping.get("max_retries", 3)
    return ValidationConfig(checks=tuple(checks), max_retries=int(max_retries_raw))


def discover_validation_config(root: Path | str) -> ValidationConfig | None:
    """Discover and parse `.factory/validation.yaml` (or `.yml`) under ``root``."""
    base = Path(root)
    for rel in VALIDATION_CONFIG_PATHS:
        candidate = base / rel
        if candidate.is_file():
            return parse_validation_yaml(candidate.read_text(encoding="utf-8"))
    return None


def bundled_software_skill(skill_name: str, skills_dir: str | Path | None = None) -> Skills[Any]:
    """Load a bundled software methodology skill via ``importlib.resources``."""
    if skills_dir is not None:
        return Skills(
            [str(Path(skills_dir))],
            missing_directories="skip",
            duplicate_names="keep_first",
        )
    return load_packaged_skills(
        "pydantic_ai_factory_software",
        subdir="skills",
        include=(skill_name,),
        duplicate_names="keep_first",
    )


def _truncate_tail(text: str, limit: int = _MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return "...(truncated)\n" + text[-limit:]


@dataclass
class InnerLoopValidation(Methodology):
    """Run deterministic checks inside the workspace and auto-fix failures via ``ModelRetry``.

    Zero-config by default: bundles its ``SKILL.md`` via ``importlib.resources`` and
    automatically discovers ``.factory/validation.yaml`` (or ``.yml``) in the run's
    workspace when ``checks`` is not passed explicitly.
    """

    name: ClassVar[str] = "inner_loop_validation"
    version: ClassVar[str] = "1"
    evidence: ClassVar[tuple[type[Any], ...]] = (ValidationReport,)
    output_retries: ClassVar[int] = 3

    checks: tuple[ValidationCheck, ...] = ()
    """Explicit checks to run; when empty, discovered from ``.factory/validation.yaml``."""

    max_retries: int = 3
    """Maximum inner-loop auto-fix retries raised via ``ModelRetry``."""

    skills_dir: str | Path | None = None
    """Optional override directory for custom team skills; ``None`` uses bundled skills."""

    id: str | None = "inner_loop_validation"
    """Stable capability ID."""

    _attempts: int = field(default=0, init=False, repr=False, compare=False)
    _last_report: ValidationReport | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _skills: AbstractCapability[Any] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        self._skills = bundled_software_skill("inner-loop-validation", self.skills_dir)

    @property
    def last_report(self) -> ValidationReport | None:
        """Most recent :class:`ValidationReport` produced during this run."""
        return self._last_report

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
        reset_validation_report()
        fresh = type(self)(
            checks=self.checks,
            max_retries=self.max_retries,
            skills_dir=self.skills_dir,
            id=self.id,
        )
        fresh._skills = None
        if self._skills is None:
            return fresh
        loaded_skills = await self._skills.for_run(ctx)
        return CombinedCapability([fresh, loaded_skills])

    async def _resolve_config(self, workspace: Workspace) -> ValidationConfig:
        if self.checks:
            return ValidationConfig(checks=self.checks, max_retries=self.max_retries)
        for rel in VALIDATION_CONFIG_PATHS:
            if await workspace.exists(rel):
                text = await workspace.read_text(rel)
                return parse_validation_yaml(text)
        return ValidationConfig(checks=(), max_retries=self.max_retries)

    async def _run_checks(
        self, workspace: Workspace, checks: Sequence[ValidationCheck]
    ) -> list[CheckResult]:
        results: list[CheckResult] = []
        for check in checks:
            start = time.monotonic()
            proc = await workspace.run(
                check.command,
                shell=True,
                cwd=check.working_dir,
                timeout=check.timeout_seconds,
            )
            elapsed_ms = int((time.monotonic() - start) * 1000)
            combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part).strip()
            results.append(
                CheckResult(
                    name=check.name,
                    command=check.command,
                    exit_code=proc.exit_code,
                    passed=proc.exit_code == 0,
                    output=_truncate_tail(combined),
                    duration_ms=max(0, elapsed_ms),
                )
            )
        return results

    async def after_output_validate(
        self,
        ctx: RunContext[Any],
        *,
        output_context: OutputContext,
        output: Any,
    ) -> Any:
        del output_context
        try:
            workspace = ctx.workspace
        except LookupError:
            report = ValidationReport(checks=(), attempts=max(1, self._attempts + 1))
            self._last_report = report
            await self.record(ctx, report)
            return output

        config = await self._resolve_config(workspace)
        self._attempts += 1
        check_results = await self._run_checks(workspace, config.checks)
        report = ValidationReport(checks=tuple(check_results), attempts=self._attempts)
        self._last_report = report
        _CURRENT_VALIDATION_REPORT.set(report)
        await self.record(ctx, report)

        if not report.all_passed and self._attempts <= config.max_retries:
            lines = ["Inner-loop validation failed; fix these checks before finishing:"]
            for item in report.failed_checks:
                lines.append(f"- {item.name} (`{item.command}`, exit {item.exit_code}):")
                if item.output:
                    lines.append(f"  {item.output}")
            raise ModelRetry("\n".join(lines))

        return output

    def judge(self, output: Artifact[Any], evidence: Evidence) -> Verdict:
        del output
        reports = evidence.of(ValidationReport)
        if not reports:
            return failed("no ValidationReport was recorded by InnerLoopValidation")
        latest = reports[-1].payload
        if latest.all_passed:
            return passed(
                f"all {len(latest.checks)} inner-loop validation check(s) passed "
                f"in {latest.attempts} attempt(s)"
            )
        names = ", ".join(c.name for c in latest.failed_checks)
        return failed(f"inner-loop validation failed: {names}")


def inner_loop_validation(
    *,
    checks: Sequence[ValidationCheck] = (),
    max_retries: int = 3,
    skills_dir: str | Path | None = None,
) -> AbstractCapability[Any]:
    """Convenience constructor for a zero-config :class:`InnerLoopValidation` methodology."""
    return InnerLoopValidation(
        checks=tuple(checks),
        max_retries=max_retries,
        skills_dir=skills_dir,
    )


__all__ = [
    "VALIDATION_CONFIG_PATHS",
    "InnerLoopValidation",
    "ValidationCheck",
    "ValidationConfig",
    "discover_validation_config",
    "inner_loop_validation",
    "parse_validation_yaml",
]
