"""TestDriven methodology: enforces Red-Green-Refactor order with plain-code evidence."""

from __future__ import annotations

import copy
import json
import re
import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, cast

from pydantic import Field
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.capabilities import (
    AbstractCapability,
    CombinedCapability,
    OutputContext,
    ValidatedToolArgs,
)
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.tools import ToolDefinition

from pydantic_ai_factory import Artifact, Evidence, Methodology, Verdict, failed, passed
from pydantic_ai_factory.contracts import Record

from ._validation import bundled_software_skill

DEFAULT_TEST_COMMAND_PATTERNS: tuple[str, ...] = (
    r"\bpytest\b",
    r"\bunittest\b",
    r"\bvitest\b",
    r"\bjest\b",
    r"\bgo\s+test\b",
    r"\bcargo\s+test\b",
    r"\bnpm\s+test\b",
    r"\bpnpm\s+test\b",
    r"\bbun\s+test\b",
)
"""Regex patterns recognising test-runner commands executed via the ``shell`` tool."""

_EXIT_CODE_RE = re.compile(
    r'(?:"exit_code"|exit[_\s]?code|exited with(?: code)?)\s*[:=]?\s*(-?\d+)',
    re.I,
)


class TestRunObservation(Record):
    """One observed test-suite execution during a build."""

    __test__: ClassVar[bool] = False

    command: str = Field(description="Shell command executed.")
    exit_code: int = Field(description="Observed exit code (0 = green, non-zero = red).")
    passed: bool = Field(description="True when exit_code == 0.")


class TestDrivenReport(Record):
    """Evidence recorded by :class:`TestDriven` proving Red → Green → Refactor order."""

    __test__: ClassVar[bool] = False

    runs: tuple[TestRunObservation, ...] = Field(
        default=(), description="Observed test runs in chronological order."
    )
    saw_red: bool = Field(default=False, description="At least one failing test run occurred.")
    saw_green: bool = Field(default=False, description="At least one passing test run occurred.")
    red_before_green: bool = Field(
        default=False,
        description="A failing (red) test run occurred before a subsequent passing (green) run.",
    )


_SHELL_SPLIT_RE = re.compile(r"\s*(?:&&|\|\||[;|\n])\s*")
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")


def _command_invocation(segment: str) -> str:
    """Return the invoked runner prefix of a single shell command segment."""
    try:
        tokens = shlex.split(segment)
    except ValueError:
        tokens = segment.split()
    index = 0
    while index < len(tokens) and _ENV_ASSIGN_RE.match(tokens[index]):
        index += 1
    while index < len(tokens):
        head = Path(tokens[index]).name
        if head == "env":
            index += 1
            while index < len(tokens) and _ENV_ASSIGN_RE.match(tokens[index]):
                index += 1
            continue
        if (
            head in {"uv", "poetry", "pdm", "hatch", "pipenv"}
            and index + 1 < len(tokens)
            and tokens[index + 1] == "run"
        ):
            index += 2
            continue
        if head in {"npx", "bunx"}:
            index += 1
            continue
        if head.startswith("python"):
            # Look for `-m <module>` after optional flags like `-B`, `-u`.
            cursor = index + 1
            while (
                cursor < len(tokens) and tokens[cursor].startswith("-") and tokens[cursor] != "-m"
            ):
                cursor += 1
            if cursor + 1 < len(tokens) and tokens[cursor] == "-m":
                index = cursor + 1
                continue
        break
    remaining = tokens[index:]
    if not remaining:
        return ""
    executable = Path(remaining[0]).name
    if len(remaining) >= 2:
        return f"{executable} {remaining[1]}"
    return executable


def _is_test_command(command: str, patterns: Sequence[str]) -> bool:
    for segment in _SHELL_SPLIT_RE.split(command):
        invocation = _command_invocation(segment)
        if invocation and any(re.search(pattern, invocation) for pattern in patterns):
            return True
    return False


def _extract_exit_code(result: Any) -> int | None:
    if isinstance(result, dict):
        mapping = cast("dict[str, Any]", result)
        code: Any = mapping.get("exit_code")
        if isinstance(code, int) and not isinstance(code, bool):
            return code
    else:
        attr: Any = getattr(result, "exit_code", None)
        if isinstance(attr, int) and not isinstance(attr, bool):
            return attr
    if isinstance(result, str):
        stripped = result.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed: Any = json.loads(stripped)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                parsed_map = cast("dict[str, Any]", parsed)
                code_val: Any = parsed_map.get("exit_code")
                if isinstance(code_val, int) and not isinstance(code_val, bool):
                    return code_val
                if parsed_map.get("status") in {"running", "pending", "in_progress"}:
                    return None
    text = str(cast("object", result))
    match = _EXIT_CODE_RE.search(text)
    if match:
        return int(match.group(1))
    if re.search(r"\bFAILED\b|\bERROR\b|AssertionError", text):
        return 1
    return None


def _build_tdd_report(runs: Sequence[TestRunObservation]) -> TestDrivenReport:
    saw_red = any(not r.passed for r in runs)
    saw_green = any(r.passed for r in runs)
    red_seen = False
    red_before_green = False
    for run in runs:
        if not run.passed:
            red_seen = True
        elif red_seen and run.passed:
            red_before_green = True
    return TestDrivenReport(
        runs=tuple(runs),
        saw_red=saw_red,
        saw_green=saw_green,
        red_before_green=red_before_green,
    )


@dataclass
class TestDriven(Methodology):
    """Enforce Red-Green-Refactor discipline with bundled ``SKILL.md`` and plain-code gate.

    Observes test commands executed through the agent's ``shell`` tool (or any tool whose
    arguments include a ``command`` field), records :class:`TestDrivenReport` evidence, and
    verifies Red → Green order in plain code.
    """

    __test__: ClassVar[bool] = False

    name: ClassVar[str] = "test_driven"
    version: ClassVar[str] = "1"
    evidence: ClassVar[tuple[type[Any], ...]] = (TestDrivenReport,)
    output_retries: ClassVar[int] = 2

    require_red_before_green: bool = True
    """When ``True``, require an observed failing (Red) test run before a passing (Green) run."""

    test_command_patterns: tuple[str, ...] = DEFAULT_TEST_COMMAND_PATTERNS
    """Regex patterns identifying test commands."""

    skills_dir: str | Path | None = None
    """Optional override directory for custom team skills; ``None`` uses bundled skills."""

    id: str | None = "test_driven"
    """Stable capability ID."""

    _observations: list[TestRunObservation] = field(
        default_factory=lambda: [], init=False, repr=False, compare=False
    )
    _retries_used: int = field(default=0, init=False, repr=False, compare=False)
    _skills: AbstractCapability[Any] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        self._skills = bundled_software_skill("test-driven", self.skills_dir)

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
            require_red_before_green=self.require_red_before_green,
            test_command_patterns=self.test_command_patterns,
            skills_dir=self.skills_dir,
            id=self.id,
        )
        fresh._skills = None
        if self._skills is None:
            return fresh
        loaded_skills = await self._skills.for_run(ctx)
        return CombinedCapability([fresh, loaded_skills])

    async def after_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: ValidatedToolArgs,
        result: Any,
    ) -> Any:
        del ctx, call, tool_def
        command: Any = args.get("command")
        if isinstance(command, str) and _is_test_command(command, self.test_command_patterns):
            exit_code = _extract_exit_code(result)
            if exit_code is not None:
                self._observations.append(
                    TestRunObservation(command=command, exit_code=exit_code, passed=exit_code == 0)
                )
        return result

    async def after_output_validate(
        self,
        ctx: RunContext[Any],
        *,
        output_context: OutputContext,
        output: Any,
    ) -> Any:
        del output_context
        report = _build_tdd_report(self._observations)
        await self.record(ctx, report)

        if self.require_red_before_green and not report.red_before_green:
            if self._retries_used < self.output_retries:
                self._retries_used += 1
                raise ModelRetry(
                    "TestDriven requires observing a failing test (Red) followed by a passing "
                    "test (Green). Run your tests to confirm Red, then Green, before finishing."
                )
        elif not report.saw_green and self._retries_used < self.output_retries:
            self._retries_used += 1
            raise ModelRetry(
                "TestDriven requires at least one passing test run (Green) before finishing."
            )
        return output

    def judge(self, output: Artifact[Any], evidence: Evidence) -> Verdict:
        del output
        reports = evidence.of(TestDrivenReport)
        if not reports:
            return failed("no TestDrivenReport was recorded")
        latest = reports[-1].payload
        if self.require_red_before_green:
            if latest.red_before_green:
                return passed(
                    f"observed Red -> Green sequence across {len(latest.runs)} test run(s)"
                )
            return failed(
                "TestDriven did not observe a failing test (Red) followed by a passing test (Green)"
            )
        if latest.saw_green:
            return passed(f"observed passing test run across {len(latest.runs)} test run(s)")
        return failed("TestDriven did not observe any passing test run")


__all__ = [
    "DEFAULT_TEST_COMMAND_PATTERNS",
    "TestDriven",
    "TestDrivenReport",
    "TestRunObservation",
]
