"""Warp-OFS-style Bug Factory: bug signal -> root-cause fix -> regression review -> lessons."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model

from pydantic_ai_factory import Declined, Goal, Signal
from pydantic_ai_factory_software import Forge, SoftwareFactory, bug_fix, compound


class BugReport(BaseModel):
    """Structured bug report payload arriving as a factory signal."""

    issue_id: str
    summary: str
    repro: str


def accept_bug_report(signals: Sequence[Signal[Any]]) -> Goal | Declined:
    """Turn a ``BugReport`` signal into a factory ``Goal``."""
    bugs = [s.payload for s in signals if isinstance(s.payload, BugReport)]
    if not bugs:
        return Declined("expected at least one BugReport signal")
    bug = bugs[0]
    return Goal(
        objective=f"Fix {bug.issue_id}: {bug.summary}\n\nReproduction:\n{bug.repro}",
        criteria=(
            "Root cause is proven before editing code.",
            "A regression test fails before the fix and passes after.",
        ),
        scope_key=f"bug:{bug.issue_id}",
    )


def build_bug_factory(
    model: Model | str,
    *,
    workspace: AbstractCapability[Any],
    checks: Sequence[tuple[str, str]] = (("pytest", "pytest -q"),),
    lessons_dir: str | Path | None = None,
    forge: Forge | None = None,
) -> SoftwareFactory:
    """Create a bug-fix factory composing ``bug_fix() | compound()``."""
    return SoftwareFactory(
        model,
        workspace=workspace,
        methodologies=bug_fix(model=model) | compound(lessons_dir=lessons_dir),
        checks=checks,
        forge=forge,
        accept=accept_bug_report,
    )
