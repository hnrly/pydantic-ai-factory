"""CompoundLearning: captures structured lessons so each run compounds future runs."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from pydantic import Field
from pydantic_ai import DeferredToolRequests, ModelRetry, RunContext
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

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(title: str) -> str:
    slug = _SLUG_RE.sub("-", title.lower()).strip("-")
    return slug[:60] or "lesson"


class LearningEntry(Record):
    """One structured, reusable lesson captured from a completed task or obstacle."""

    title: str = Field(min_length=1, description="Short descriptive name for the lesson.")
    category: str = Field(
        default="pattern",
        min_length=1,
        description="Broad grouping such as 'pattern', 'pitfall', 'decision', or 'constraint'.",
    )
    symptom: str = Field(min_length=1, description="Observable problem or recurring situation.")
    root_cause: str = Field(min_length=1, description="Why the problem or pattern occurred.")
    prevention: str = Field(
        min_length=1,
        description="Concrete rule or checklist step future runs should follow.",
    )
    tags: tuple[str, ...] = Field(default=(), description="Short lookup keywords.")


class CompoundLearningReport(Record):
    """Evidence recorded by :class:`CompoundLearning`."""

    entries: tuple[LearningEntry, ...] = Field(
        default=(), description="Lessons recorded during this run."
    )
    saved_paths: tuple[str, ...] = Field(
        default=(), description="Markdown files written when lessons_dir is configured."
    )


def _render_lesson_markdown(entry: LearningEntry) -> str:
    tag_line = ", ".join(entry.tags) if entry.tags else "none"
    return (
        f"---\n"
        f"title: {entry.title}\n"
        f"category: {entry.category}\n"
        f"tags: [{tag_line}]\n"
        f"---\n\n"
        f"# {entry.title}\n\n"
        f"## Symptom\n\n{entry.symptom}\n\n"
        f"## Root Cause\n\n{entry.root_cause}\n\n"
        f"## Prevention\n\n{entry.prevention}\n"
    )


def _load_lesson_index(lessons_dir: Path, max_entries: int) -> tuple[str, ...]:
    if not lessons_dir.is_dir():
        return ()
    files = sorted(lessons_dir.glob("*.md"))[-max_entries:]
    summaries: list[str] = []
    for path in files:
        first_heading = path.stem
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                first_heading = line[2:].strip()
                break
        summaries.append(f"- `{path.name}`: {first_heading}")
    return tuple(summaries)


@dataclass
class CompoundLearning(Methodology):
    """Capture reusable lessons during a run and surface prior lessons to future runs.

    When ``lessons_dir`` is set, recorded lessons are written as self-contained Markdown
    notes and prior notes are indexed in the run's instructions so knowledge compounds
    across runs.
    """

    name: ClassVar[str] = "compound_learning"
    version: ClassVar[str] = "1"
    evidence: ClassVar[tuple[type[Any], ...]] = (CompoundLearningReport,)
    output_retries: ClassVar[int] = 1

    lessons_dir: str | Path | None = None
    """Optional directory where lessons are persisted as Markdown and loaded as an index."""

    require_learning: bool = False
    """When True, require at least one recorded lesson before completing."""

    max_index_entries: int = 20
    """Maximum prior lesson titles included in the run's instructions."""

    max_retries: int = 1
    """Maximum ``ModelRetry`` prompts issued when ``require_learning=True``."""

    skills_dir: str | Path | Sequence[str | Path] | None = None
    """Optional override directory (or directories) layered over the bundled skill."""

    id: str | None = "compound_learning"
    """Stable capability ID."""

    _entries: list[LearningEntry] = field(
        default_factory=lambda: [], init=False, repr=False, compare=False
    )
    _saved_paths: list[str] = field(
        default_factory=lambda: [], init=False, repr=False, compare=False
    )
    _retries_used: int = field(default=0, init=False, repr=False, compare=False)
    _skills: AbstractCapability[Any] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.max_index_entries < 0:
            raise ValueError("max_index_entries must be non-negative")
        if self.max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        self._skills = load_layered_skills(
            "pydantic_ai_factory.methodologies._compound_learning",
            subdir="skills",
            include=("compound-learning",),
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
            lessons_dir=self.lessons_dir,
            require_learning=self.require_learning,
            max_index_entries=self.max_index_entries,
            max_retries=self.max_retries,
            skills_dir=self.skills_dir,
            id=self.id,
        )
        fresh._skills = None
        return await attach_skills(fresh, self._skills, ctx)

    def get_instructions(self) -> str | None:
        if self.lessons_dir is None or self.max_index_entries == 0:
            return None
        index = _load_lesson_index(Path(self.lessons_dir), self.max_index_entries)
        if not index:
            return None
        return "Prior lessons available in the lessons archive:\n" + "\n".join(index)

    def _persist_entry(self, entry: LearningEntry) -> str | None:
        if self.lessons_dir is None:
            return None
        root = Path(self.lessons_dir)
        root.mkdir(parents=True, exist_ok=True)
        base = _slugify(entry.title)
        content = _render_lesson_markdown(entry)
        counter = 1
        while True:
            suffix = "" if counter == 1 else f"-{counter}"
            candidate = root / f"{base}{suffix}.md"
            try:
                with candidate.open("x", encoding="utf-8") as handle:
                    handle.write(content)
                return str(candidate)
            except FileExistsError:
                counter += 1

    def get_toolset(self) -> Any:
        toolset: FunctionToolset[Any] = FunctionToolset(id="compound-learning")

        @toolset.tool
        async def record_learning(
            ctx: RunContext[Any],
            entry: LearningEntry,
        ) -> str:
            """Record a reusable lesson (symptom, root cause, prevention) for future runs."""
            self._entries.append(entry)
            saved = self._persist_entry(entry)
            if saved is not None:
                self._saved_paths.append(saved)
            report = CompoundLearningReport(
                entries=tuple(self._entries),
                saved_paths=tuple(self._saved_paths),
            )
            await self.record(ctx, report)
            if saved is not None:
                return f"Recorded lesson '{entry.title}' and saved to {saved}."
            return f"Recorded lesson '{entry.title}'."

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
        report = CompoundLearningReport(
            entries=tuple(self._entries),
            saved_paths=tuple(self._saved_paths),
        )
        await self.record(ctx, report)
        if not self.require_learning or report.entries:
            return output
        if self._retries_used >= self.max_retries:
            return output
        self._retries_used += 1
        raise ModelRetry(
            "No reusable lesson recorded yet. Call record_learning with the key symptom, "
            "root cause, and prevention rule from this run before finishing."
        )

    def judge(self, output: Artifact[Any], evidence: Evidence) -> Verdict:
        """Plain-code gate checking recorded compound learning evidence."""
        del output
        reports = evidence.of(CompoundLearningReport)
        if not reports:
            return (
                failed("no compound learning report recorded")
                if self.require_learning
                else passed("compound learning optional")
            )
        report = reports[-1].payload
        if self.require_learning and not report.entries:
            return failed("require_learning=True but zero lessons were recorded")
        return passed(f"recorded {len(report.entries)} reusable lesson(s)")


def compound_learning(
    *,
    lessons_dir: str | Path | None = None,
    require_learning: bool = False,
    skills_dir: str | Path | Sequence[str | Path] | None = None,
) -> CompoundLearning:
    """Build a zero-config :class:`CompoundLearning` methodology."""
    return CompoundLearning(
        lessons_dir=lessons_dir,
        require_learning=require_learning,
        skills_dir=skills_dir,
    )
