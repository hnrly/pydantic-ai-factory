"""Warp-OFS-style Feature Factory: superpowers TDD + compound learning -> PR release."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model

from pydantic_ai_factory_software import (
    Forge,
    RiskPolicy,
    SoftwareFactory,
    compound,
    superpowers,
)


def build_feature_factory(
    model: Model | str,
    *,
    workspace: AbstractCapability[Any],
    checks: Sequence[tuple[str, str]] = (
        ("ruff", "ruff check ."),
        ("pytest", "pytest -q"),
    ),
    lessons_dir: str | Path | None = None,
    forge: Forge | None = None,
    base_branch: str = "main",
) -> SoftwareFactory:
    """Create a full feature-delivery factory using ``superpowers() | compound()``.

    - **Design**: 2-round Elephant Goldfish grounded in the repository.
    - **Build**: ``TestDriven`` + ``SystematicDebugging`` + ``CodeSimplification`` +
      ``InnerLoopValidation`` + ``VerificationBeforeCompletion``.
    - **Quality**: clean-room checks + 3-stage ``CompartmentalizedReview`` +
      ``CompoundLearning`` + Green Lane ``RiskPolicy`` checkpoint.
    - **Release**: opens a PR with check evidence when ``forge`` is provided.
    """
    return SoftwareFactory(
        model,
        workspace=workspace,
        methodologies=superpowers(model=model) | compound(lessons_dir=lessons_dir),
        checks=checks,
        forge=forge,
        base_branch=base_branch,
        risk_policy=RiskPolicy(green_lane_threshold=0.35),
    )
