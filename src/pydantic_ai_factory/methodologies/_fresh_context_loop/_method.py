"""FreshContextLoop: runs bounded iterations with fresh context and structured handoffs."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from pydantic import Field
from pydantic_ai import Agent, DeferredToolRequests, ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability, OutputContext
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


class HandoffNote(Record):
    """Structured state passed from one fresh-context iteration to the next."""

    summary: str = Field(min_length=1, description="Concise summary of progress made this round.")
    completed: tuple[str, ...] = Field(
        default=(), description="Concrete items completed up to this point."
    )
    remaining: tuple[str, ...] = Field(
        default=(), description="Concrete items still left to complete."
    )
    next_focus: str = Field(
        default="", description="Single highest-leverage focus for the next fresh iteration."
    )
    complete: bool = Field(
        default=False,
        description="True when every criterion is satisfied and no further rounds are needed.",
    )


class IterationRecord(Record):
    """Summary of one completed fresh-context iteration."""

    iteration: int = Field(ge=1, description="1-based iteration number.")
    output_summary: str = Field(description="Rendered summary of the iteration's output.")
    handoff: HandoffNote | None = Field(
        default=None, description="Structured handoff note recorded during the iteration."
    )
    done: bool = Field(
        default=False, description="True when this iteration satisfied completion criteria."
    )


class FreshContextLoopReport(Record):
    """Evidence recorded by :class:`FreshContextLoop` across one or more fresh iterations."""

    iterations: tuple[IterationRecord, ...] = Field(
        default=(), description="Ordered records of executed iterations."
    )
    completed: bool = Field(
        default=False, description="True when the loop satisfied its completion condition."
    )
    max_iterations: int = Field(ge=1, description="Configured upper bound on iterations.")


def _render_iteration_prompt(
    base_prompt: str,
    iteration: int,
    max_iterations: int,
    prior_handoff: HandoffNote | None,
) -> str:
    if prior_handoff is None:
        return (
            f"Fresh-context iteration {iteration} of {max_iterations}.\n\n"
            f"{base_prompt}\n\n"
            "Call record_handoff before finishing this iteration with your progress, "
            "remaining items, and whether the goal is complete."
        )
    completed_lines = "\n".join(f"- {item}" for item in prior_handoff.completed) or "- (none yet)"
    remaining_lines = "\n".join(f"- {item}" for item in prior_handoff.remaining) or "- (none)"
    return (
        f"Fresh-context iteration {iteration} of {max_iterations}.\n\n"
        f"Goal:\n{base_prompt}\n\n"
        f"Handoff from iteration {iteration - 1}:\n"
        f"Summary: {prior_handoff.summary}\n"
        f"Completed:\n{completed_lines}\n"
        f"Remaining:\n{remaining_lines}\n"
        f"Next focus: {prior_handoff.next_focus or 'Continue remaining items.'}\n\n"
        "Start fresh from this handoff—do not rely on prior conversation memory. "
        "Call record_handoff before finishing this iteration."
    )


_LOOP_HANDOFF_SINK: ContextVar[list[HandoffNote] | None] = ContextVar(
    "_fresh_context_loop_handoff_sink", default=None
)


def _has_fresh_context_loop(agent: Agent[Any, Any]) -> bool:
    found = False

    def _visit(cap: AbstractCapability[Any]) -> None:
        nonlocal found
        if isinstance(cap, FreshContextLoop):
            found = True

    agent.root_capability.apply(_visit)
    return found


class _IterationHandoffCapture(AbstractCapability[Any]):
    """Per-iteration capability that captures ``record_handoff`` calls during ``run_loop``."""

    id = "fresh_context_loop_capture"

    def __init__(
        self,
        iteration: int,
        sink: list[HandoffNote],
        *,
        require_handoff: bool = False,
        max_retries: int = 1,
    ) -> None:
        self._iteration = iteration
        self._sink = sink
        self._require_handoff = require_handoff
        self._max_retries = max_retries
        self._retries_used = 0

    def get_toolset(self) -> Any:
        ts: FunctionToolset[Any] = FunctionToolset(id="fresh-context-loop-iter")
        iteration = self._iteration
        sink = self._sink

        @ts.tool
        async def record_handoff(
            ctx: RunContext[Any],
            handoff: HandoffNote,
        ) -> str:
            """Record a structured handoff note for the next fresh iteration."""
            del ctx
            sink.append(handoff)
            return f"Recorded iteration {iteration} handoff."

        return ts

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
        if not self._require_handoff or self._sink:
            return output
        if self._retries_used >= self._max_retries or ctx.retry >= ctx.max_retries:
            return output
        self._retries_used += 1
        raise ModelRetry(
            f"Iteration {self._iteration} requires a handoff note. Call record_handoff with "
            "your summary, completed items, remaining items, and complete flag before finishing."
        )


@dataclass
class FreshContextLoop(Methodology):
    """Execute multi-step work in bounded iterations where each round starts with a fresh context.

    Rather than letting one long conversation accumulate noise and drift, each iteration
    receives only the original goal plus the structured :class:`HandoffNote` from the
    previous iteration. Use :meth:`run_loop` to orchestrate multi-iteration fresh-context
    execution directly, or attach as a station capability to require structured handoffs.
    """

    name: ClassVar[str] = "fresh_context_loop"
    version: ClassVar[str] = "1"
    evidence: ClassVar[tuple[type[Any], ...]] = (FreshContextLoopReport,)
    output_retries: ClassVar[int] = 1

    max_iterations: int = 5
    """Maximum number of fresh-context iterations before stopping."""

    require_handoff: bool = True
    """When True, require ``record_handoff`` to be called before finishing a run."""

    require_complete: bool = False
    """When True, the plain-code gate requires ``report.completed`` to be True."""

    max_retries: int = 1
    """Maximum ``ModelRetry`` prompts issued when ``require_handoff=True``."""

    skills_dir: str | Path | Sequence[str | Path] | None = None
    """Optional override directory (or directories) layered over the bundled skill."""

    id: str | None = "fresh_context_loop"
    """Stable capability ID."""

    _handoff: HandoffNote | None = field(default=None, init=False, repr=False, compare=False)
    _retries_used: int = field(default=0, init=False, repr=False, compare=False)
    _skills: AbstractCapability[Any] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.max_iterations < 1:
            raise ValueError("max_iterations must be at least 1")
        if self.max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        self._skills = load_layered_skills(
            "pydantic_ai_factory.methodologies._fresh_context_loop",
            subdir="skills",
            include=("fresh-context-loop",),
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
            max_iterations=self.max_iterations,
            require_handoff=self.require_handoff,
            require_complete=self.require_complete,
            max_retries=self.max_retries,
            skills_dir=self.skills_dir,
            id=self.id,
        )
        fresh._skills = None
        return await attach_skills(fresh, self._skills, ctx)

    def get_toolset(self) -> Any:
        toolset: FunctionToolset[Any] = FunctionToolset(id="fresh-context-loop")

        @toolset.tool
        async def record_handoff(
            ctx: RunContext[Any],
            handoff: HandoffNote,
        ) -> str:
            """Record a structured handoff note summarising progress and remaining work."""
            self._handoff = handoff
            sink = _LOOP_HANDOFF_SINK.get()
            if sink is not None:
                sink.append(handoff)
            report = FreshContextLoopReport(
                iterations=(
                    IterationRecord(
                        iteration=1,
                        output_summary=handoff.summary,
                        handoff=handoff,
                        done=handoff.complete,
                    ),
                ),
                completed=handoff.complete,
                max_iterations=self.max_iterations,
            )
            await self.record(ctx, report)
            status = "complete" if handoff.complete else "in progress"
            return f"Recorded handoff ({status}; {len(handoff.remaining)} remaining item(s))."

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
        handoff = self._handoff
        report = FreshContextLoopReport(
            iterations=(
                IterationRecord(
                    iteration=1,
                    output_summary=str(output),
                    handoff=handoff,
                    done=bool(handoff and handoff.complete),
                ),
            ),
            completed=bool(handoff and handoff.complete),
            max_iterations=self.max_iterations,
        )
        await self.record(ctx, report)
        if not self.require_handoff or handoff is not None:
            return output
        if self._retries_used >= self.max_retries or ctx.retry >= ctx.max_retries:
            return output
        self._retries_used += 1
        raise ModelRetry(
            "No handoff note recorded for this iteration. Call record_handoff with your "
            "summary, completed items, remaining items, and complete flag before finishing."
        )

    async def run_loop(
        self,
        agent: Agent[Any, Any],
        prompt: str,
        *,
        deps: Any = None,
        done_when: Callable[[Any], bool | Awaitable[bool]] | None = None,
    ) -> tuple[Any, FreshContextLoopReport]:
        """Run ``agent`` across up to ``max_iterations`` fresh-context runs.

        Each iteration starts with an empty message history and receives only ``prompt``
        plus the structured :class:`HandoffNote` from the preceding iteration. Stops early
        when ``done_when(output)`` returns True (when provided) or when the iteration's
        recorded handoff sets ``complete=True`` (when ``done_when`` is omitted).
        """
        records: list[IterationRecord] = []
        prior_handoff: HandoffNote | None = None
        last_output: Any = None
        completed = False

        for index in range(1, self.max_iterations + 1):
            iteration_prompt = _render_iteration_prompt(
                prompt, index, self.max_iterations, prior_handoff
            )
            captured_handoff: list[HandoffNote] = []
            if _has_fresh_context_loop(agent):
                token = _LOOP_HANDOFF_SINK.set(captured_handoff)
                try:
                    result = await agent.run(iteration_prompt, deps=deps)
                finally:
                    _LOOP_HANDOFF_SINK.reset(token)
            else:
                run_caps: list[AbstractCapability[Any]] = [
                    _IterationHandoffCapture(
                        index,
                        captured_handoff,
                        require_handoff=self.require_handoff,
                        max_retries=self.max_retries,
                    )
                ]
                if self._skills is not None:
                    run_caps.append(self._skills)
                result = await agent.run(iteration_prompt, deps=deps, capabilities=run_caps)

            last_output = result.output
            handoff = captured_handoff[-1] if captured_handoff else None
            if self.require_handoff and handoff is None:
                is_done = False
            elif done_when is not None:
                verdict = done_when(last_output)
                is_done = bool(await verdict if inspect.isawaitable(verdict) else verdict)
            else:
                is_done = bool(handoff is not None and handoff.complete)

            records.append(
                IterationRecord(
                    iteration=index,
                    output_summary=str(last_output),
                    handoff=handoff,
                    done=is_done,
                )
            )
            prior_handoff = handoff
            if is_done:
                completed = True
                break

        report = FreshContextLoopReport(
            iterations=tuple(records),
            completed=completed,
            max_iterations=self.max_iterations,
        )
        return last_output, report

    def judge(self, output: Artifact[Any], evidence: Evidence) -> Verdict:
        """Plain-code gate checking fresh-context loop progress and completion."""
        del output
        reports = evidence.of(FreshContextLoopReport)
        if not reports:
            return failed("no fresh-context loop report recorded")
        report = reports[-1].payload
        if self.require_handoff and not any(item.handoff is not None for item in report.iterations):
            return failed("no handoff note recorded")
        if self.require_complete and not report.completed:
            return failed(
                f"fresh-context loop did not complete within {report.max_iterations} iteration(s)"
            )
        return passed(
            f"fresh-context loop ran {len(report.iterations)} iteration(s) "
            f"(completed={report.completed})"
        )


def fresh_context_loop(
    *,
    max_iterations: int = 5,
    require_handoff: bool = True,
    require_complete: bool = False,
    skills_dir: str | Path | Sequence[str | Path] | None = None,
) -> FreshContextLoop:
    """Build a zero-config :class:`FreshContextLoop` methodology."""
    return FreshContextLoop(
        max_iterations=max_iterations,
        require_handoff=require_handoff,
        require_complete=require_complete,
        skills_dir=skills_dir,
    )
