"""Warp-OFS-style Spec Kit Factory: constitution-governed, delta-mode spec delivery."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model

from pydantic_ai_factory_software import (
    Forge,
    SoftwareFactory,
    spec_kit,
)

DEFAULT_CONSTITUTION: tuple[str, ...] = (
    "Every public function has explicit type annotations and a one-line docstring.",
    "No library module uses bare assert for runtime control flow.",
    "Every behaviour change ships with an offline deterministic test.",
)


def build_spec_kit_factory(
    model: Model | str,
    *,
    workspace: AbstractCapability[Any],
    constitution: str | Path | Sequence[str] = DEFAULT_CONSTITUTION,
    delta_mode: bool = True,
    checks: Sequence[tuple[str, str]] = (
        ("pyright", "pyright"),
        ("pytest", "pytest -q"),
    ),
    forge: Forge | None = None,
) -> SoftwareFactory:
    """Create a constitution-governed spec-driven software factory.

    Uses ``spec_kit(constitution=..., delta_mode=...)`` so Build enforces the
    specification and constitution rules before Quality runs clean-room checks
    and 3-stage compartmentalised review.
    """
    return SoftwareFactory(
        model,
        workspace=workspace,
        methodologies=spec_kit(
            constitution=constitution,
            delta_mode=delta_mode,
            model=model,
        ),
        checks=checks,
        forge=forge,
    )
