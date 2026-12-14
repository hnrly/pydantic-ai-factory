"""CodeSimplification methodology: behaviour-preserving post-build simplification pass."""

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

from pydantic_ai_factory import Artifact, Evidence, Methodology, Verdict, failed, passed
from pydantic_ai_factory.contracts import Record
from pydantic_ai_factory.methodologies import (
    apply_with_skills,
    attach_skills,
    toolset_with_skills,
    visit_and_replace_skills,
)

from ._validation import bundled_software_skill

_MUTATING_TOOL_PATTERNS: tuple[str, ...] = (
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


def _is_mutating_tool(tool_name: str) -> bool:
    if tool_name == "record_simplification_report":
        return False
    normalised = tool_name.replace("_", " ").replace("-", " ")
    return any(re.search(pattern, normalised, re.IGNORECASE) for pattern in _MUTATING_TOOL_PATTERNS)


class SimplificationChange(Record):
    """One behaviour-preserving simplification applied to a recently changed file."""

    path: str = Field(min_length=1, description="Relative file path that was simplified.")
    kind: str = Field(
        min_length=1,
        description="Category such as 'dead_code', 'flatten_nesting', 'deduplicate', or 'naming'.",
    )
    before_summary: str = Field(min_length=1, description="What was unnecessarily complex.")
    after_summary: str = Field(min_length=1, description="How it was simplified.")
    behaviour_preserved: bool = Field(
        default=True,
        description="True when observable behaviour and public APIs remained identical.",
    )


class CodeSimplificationReport(Record):
    """Evidence recorded by :class:`CodeSimplification` after reviewing recently modified code."""

    reviewed_files: tuple[str, ...] = Field(
        default=(), description="Recently modified files inspected during the simplification pass."
    )
    changes: tuple[SimplificationChange, ...] = Field(
        default=(), description="Behaviour-preserving simplifications applied (may be empty)."
    )
    verification_command: str = Field(
        default="", description="Command run after simplification to prove behaviour is preserved."
    )
    verification_passed: bool = Field(
        default=False, description="True when the post-simplification verification command passed."
    )
    stale: bool = Field(
        default=False,
        description="True when a mutating tool ran after the most recent simplification report.",
    )


@dataclass
class CodeSimplification(Methodology):
    """Run a focused, behaviour-preserving simplification pass over recently changed code.

    Removes dead code, redundant nesting, speculative abstractions, and copy-pasted
    branches without touching unrelated files or altering observable behaviour, verified
    by re-running tests after every edit.
    """

    name: ClassVar[str] = "code_simplification"
    version: ClassVar[str] = "1"
    evidence: ClassVar[tuple[type[Any], ...]] = (CodeSimplificationReport,)
    output_retries: ClassVar[int] = 1

    require_verification: bool = True
    """When True, the gate requires a passing verification run after simplification."""

    max_retries: int = 1
    """Maximum ``ModelRetry`` prompts issued when no simplification report is recorded."""

    skills_dir: str | Path | Sequence[str | Path] | None = None
    """Optional override directory (or directories) layered over the bundled skill."""

    id: str | None = "code_simplification"
    """Stable capability ID."""

    _report: CodeSimplificationReport | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _retries_used: int = field(default=0, init=False, repr=False, compare=False)
    _skills: AbstractCapability[Any] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        self._skills = bundled_software_skill("code-simplification", self.skills_dir)

    def apply(self, visitor: Callable[[AbstractCapability[Any]], None]) -> None:
        apply_with_skills(self, self._skills, visitor)

    def visit_and_replace(
        self, visitor: Callable[[AbstractCapability[Any]], AbstractCapability[Any] | None]
    ) -> AbstractCapability[Any] | None:
        return visit_and_replace_skills(self, self._skills, visitor)

    async def for_run(self, ctx: RunContext[Any]) -> AbstractCapability[Any]:
        fresh = type(self)(
            require_verification=self.require_verification,
            max_retries=self.max_retries,
            skills_dir=self.skills_dir,
            id=self.id,
        )
        fresh._skills = None
        return await attach_skills(fresh, self._skills, ctx)

    def get_toolset(self) -> Any:
        toolset: FunctionToolset[Any] = FunctionToolset(id="code-simplification")

        @toolset.tool
        async def record_simplification_report(
            ctx: RunContext[Any],
            report: CodeSimplificationReport,
        ) -> str:
            """Record reviewed files, simplifications applied, and post-edit verification."""
            fresh_report = report.model_copy(update={"stale": False})
            self._report = fresh_report
            await self.record(ctx, fresh_report)
            return (
                f"Recorded simplification pass over {len(fresh_report.reviewed_files)} file(s) "
                f"with {len(fresh_report.changes)} change(s) "
                f"(verified={fresh_report.verification_passed})."
            )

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
        if self._report is not None and _is_mutating_tool(call.tool_name):
            self._report = self._report.model_copy(update={"stale": True})
            await self.record(ctx, self._report)
        return result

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
                    "CodeSimplification requires calling `record_simplification_report` after "
                    "reviewing modified files and verifying tests still pass."
                )
            await self.record(ctx, CodeSimplificationReport())
            return output
        if (
            self.require_verification
            and (
                self._report.stale
                or not self._report.verification_passed
                or not self._report.verification_command.strip()
            )
            and self._retries_used < self.max_retries
        ):
            self._retries_used += 1
            raise ModelRetry(
                "Post-simplification verification is missing, stale, or failed. Run your test "
                "suite after the final edit, confirm all checks pass, and update "
                "`record_simplification_report` with the exact `verification_command`."
            )
        return output

    def judge(self, output: Artifact[Any], evidence: Evidence) -> Verdict:
        """Plain-code gate verifying behaviour preservation and post-edit verification."""
        del output
        reports = evidence.of(CodeSimplificationReport)
        if not reports:
            return failed("no CodeSimplificationReport was recorded")
        latest = reports[-1].payload
        if not latest.reviewed_files:
            return failed("CodeSimplificationReport reviewed zero files")
        broken = [c.path for c in latest.changes if not c.behaviour_preserved]
        if broken:
            return failed("simplification altered behaviour in: " + ", ".join(broken))
        if self.require_verification:
            if latest.stale:
                return failed(
                    "post-simplification verification is stale (edits occurred after report)"
                )
            if not latest.verification_command.strip():
                return failed("CodeSimplificationReport is missing a verification_command")
            if not latest.verification_passed:
                return failed("post-simplification verification did not pass")
        return passed(
            f"reviewed {len(latest.reviewed_files)} file(s), applied {len(latest.changes)} "
            f"behaviour-preserving simplification(s)"
        )


def code_simplification(
    *,
    require_verification: bool = True,
    skills_dir: str | Path | Sequence[str | Path] | None = None,
) -> CodeSimplification:
    """Build a zero-config :class:`CodeSimplification` methodology."""
    return CodeSimplification(
        require_verification=require_verification,
        skills_dir=skills_dir,
    )


__all__ = [
    "CodeSimplification",
    "CodeSimplificationReport",
    "SimplificationChange",
    "code_simplification",
]
