"""VerificationBeforeCompletion: enforces fresh verification evidence before completion."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from pydantic import Field
from pydantic_ai import DeferredToolRequests, ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability, OutputContext, ValidatedToolArgs
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from ..._methodology import Methodology
from ...artifacts import Artifact
from ...contracts import Record
from ...gates import Evidence, Verdict, failed, passed
from .._resources import (
    apply_with_skills,
    attach_skills,
    load_layered_skills,
    toolset_with_skills,
    visit_and_replace_skills,
)

DEFAULT_MUTATING_TOOL_PATTERNS: tuple[str, ...] = (
    r"\bwrite\b",
    r"\bedit\b",
    r"\bdelete\b",
    r"\bremove\b",
    r"\bupdate\b",
    r"\bcreate\b",
    r"\bput\b",
    r"\bpatch\b",
    r"\bmodify\b",
    r"\bshell\b",
    r"\bexec\b",
    r"\bbash\b",
)
"""Regex patterns recognising tool names that mutate state and invalidate prior verification."""


class VerificationCheckRecord(Record):
    """One freshly observed verification check supporting a completion claim."""

    claim: str = Field(min_length=1, description="What completion claim this check proves.")
    check: str = Field(min_length=1, description="Exact check or procedure that was executed.")
    observed: str = Field(
        min_length=1, description="Concrete observed outcome from running the check."
    )
    passed: bool = Field(description="True when the observed outcome satisfied the claim.")


class VerificationReport(Record):
    """Evidence recorded by :class:`VerificationBeforeCompletion`."""

    checks: tuple[VerificationCheckRecord, ...] = Field(
        default=(), description="Verification checks recorded during the run."
    )
    stale: bool = Field(
        default=False,
        description="True when a state-changing tool ran after the most recent verification.",
    )
    all_passed: bool = Field(
        default=False,
        description="True when at least one check was recorded and every check passed.",
    )


def _is_mutating_tool(tool_name: str, patterns: Sequence[str]) -> bool:
    if tool_name == "record_verification":
        return False
    normalised = tool_name.replace("_", " ").replace("-", " ")
    return any(re.search(pattern, normalised, re.IGNORECASE) for pattern in patterns)


@dataclass
class VerificationBeforeCompletion(Methodology):
    """Require fresh, concrete verification evidence before an agent may claim completion.

    Tracks state-changing tool calls during a run: if a mutating tool executes after the
    last ``record_verification`` call, the recorded evidence is marked stale and the agent
    must re-verify before returning its final output.
    """

    name: ClassVar[str] = "verification_before_completion"
    version: ClassVar[str] = "1"
    evidence: ClassVar[tuple[type[Any], ...]] = (VerificationReport,)
    output_retries: ClassVar[int] = 1

    require_verification: bool = True
    """When True, block completion unless at least one fresh passing check was recorded."""

    mutating_tool_patterns: tuple[str, ...] = DEFAULT_MUTATING_TOOL_PATTERNS
    """Regex patterns on tool names that mark previously recorded verification as stale."""

    max_retries: int = 2
    """Maximum ``ModelRetry`` prompts issued before allowing final output through to the gate."""

    skills_dir: str | Path | Sequence[str | Path] | None = None
    """Optional override directory (or directories) layered over the bundled skill."""

    id: str | None = "verification_before_completion"
    """Stable capability ID."""

    _checks: list[VerificationCheckRecord] = field(
        default_factory=lambda: [], init=False, repr=False, compare=False
    )
    _stale: bool = field(default=False, init=False, repr=False, compare=False)
    _retries_used: int = field(default=0, init=False, repr=False, compare=False)
    _skills: AbstractCapability[Any] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        self._skills = load_layered_skills(
            "pydantic_ai_factory.methodologies._verification_before_completion",
            subdir="skills",
            include=("verification-before-completion",),
            skills_dir=self.skills_dir,
            duplicate_names="keep_first",
            read_files=True,
        )

    def apply(self, visitor: Callable[[AbstractCapability[Any]], None]) -> None:
        apply_with_skills(self, self._skills, visitor)

    def visit_and_replace(
        self, visitor: Callable[[AbstractCapability[Any]], AbstractCapability[Any] | None]
    ) -> AbstractCapability[Any] | None:
        return visit_and_replace_skills(self, self._skills, visitor)

    async def for_run(self, ctx: RunContext[Any]) -> AbstractCapability[Any]:
        fresh = type(self)(
            require_verification=self.require_verification,
            mutating_tool_patterns=self.mutating_tool_patterns,
            max_retries=self.max_retries,
            skills_dir=self.skills_dir,
            id=self.id,
        )
        fresh._skills = None
        return await attach_skills(fresh, self._skills, ctx)

    def get_toolset(self) -> Any:
        toolset: FunctionToolset[Any] = FunctionToolset(id="verification-before-completion")

        @toolset.tool
        async def record_verification(
            ctx: RunContext[Any],
            checks: list[VerificationCheckRecord],
        ) -> str:
            """Record fresh verification checks observed after your final change."""
            self._checks = list(checks)
            self._stale = False
            report = self._build_report()
            await self.record(ctx, report)
            passed_count = sum(1 for item in report.checks if item.passed)
            return f"Recorded {passed_count}/{len(report.checks)} passing verification check(s)."

        return toolset_with_skills(toolset, self._skills)

    async def after_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: ValidatedToolArgs,
        result: Any,
    ) -> Any:
        del tool_def, args
        if self._checks and _is_mutating_tool(call.tool_name, self.mutating_tool_patterns):
            self._stale = True
            await self.record(ctx, self._build_report())
        return result

    def _build_report(self) -> VerificationReport:
        checks = tuple(self._checks)
        all_passed = bool(checks) and all(item.passed for item in checks)
        return VerificationReport(checks=checks, stale=self._stale, all_passed=all_passed)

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
        report = self._build_report()
        await self.record(ctx, report)
        if not self.require_verification:
            return output
        if report.checks and report.all_passed and not report.stale:
            return output
        if self._retries_used >= self.max_retries:
            return output
        self._retries_used += 1
        if not report.checks:
            raise ModelRetry(
                "No verification evidence recorded. Execute your verification checks now and "
                "call record_verification with the observed outcomes before completing."
            )
        if report.stale:
            raise ModelRetry(
                "A state-changing action ran after your last verification. Re-run your checks "
                "and call record_verification with fresh outcomes before completing."
            )
        failed_claims = ", ".join(item.claim for item in report.checks if not item.passed)
        raise ModelRetry(
            f"Verification checks failed for: {failed_claims}. Fix the issues, re-run "
            "verification, and call record_verification before completing."
        )

    def judge(self, output: Artifact[Any], evidence: Evidence) -> Verdict:
        """Plain-code gate verifying fresh, passing verification evidence was recorded."""
        del output
        reports = evidence.of(VerificationReport)
        if not reports:
            return (
                failed("no verification report recorded")
                if self.require_verification
                else passed("verification not required")
            )
        report = reports[-1].payload
        if not self.require_verification:
            return passed(f"{len(report.checks)} verification check(s) recorded")
        if not report.checks:
            return failed("no verification checks recorded")
        if report.stale:
            return failed("verification evidence is stale after a subsequent change")
        if not report.all_passed:
            failing = [item.claim for item in report.checks if not item.passed]
            return failed(f"failed verification check(s): {', '.join(failing)}")
        return passed(f"all {len(report.checks)} fresh verification check(s) passed")


def verification_before_completion(
    *,
    require_verification: bool = True,
    max_retries: int = 2,
    skills_dir: str | Path | Sequence[str | Path] | None = None,
) -> VerificationBeforeCompletion:
    """Build a zero-config :class:`VerificationBeforeCompletion` methodology."""
    return VerificationBeforeCompletion(
        require_verification=require_verification,
        max_retries=max_retries,
        skills_dir=skills_dir,
    )
