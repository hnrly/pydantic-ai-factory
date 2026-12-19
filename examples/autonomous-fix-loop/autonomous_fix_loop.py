"""Warp-OFS-style Autonomous Fix Loop: fresh-context iterations until checks pass."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model

from pydantic_ai_factory import Declined, Goal, Signal
from pydantic_ai_factory.methodologies import FreshContextLoop, VerificationBeforeCompletion
from pydantic_ai_factory_software import (
    Forge,
    RiskPolicy,
    SoftwareFactory,
    SoftwareMethodologies,
    bare,
)
from pydantic_ai_factory_software.methodologies import InnerLoopValidation


class CIFailure(BaseModel):
    """Structured CI failure signal payload."""

    run_id: str
    workflow: str
    failure_log: str


def accept_ci_failure(signals: Sequence[Signal[Any]]) -> Goal | Declined:
    """Accept a ``CIFailure`` signal into an autonomous repair goal."""
    failures = [s.payload for s in signals if isinstance(s.payload, CIFailure)]
    if not failures:
        return Declined("expected a CIFailure signal")
    failure = failures[0]
    return Goal(
        objective=(
            f"Repair failing workflow {failure.workflow} (run {failure.run_id}):\n"
            f"{failure.failure_log}"
        ),
        criteria=("All configured validation checks exit 0.",),
        scope_key=f"ci:{failure.workflow}:{failure.run_id}",
    )


def build_autonomous_fix_loop(
    model: Model | str,
    *,
    workspace: AbstractCapability[Any],
    checks: Sequence[tuple[str, str]] = (("pytest", "pytest -q"),),
    max_iterations: int = 5,
    forge: Forge | None = None,
) -> SoftwareFactory:
    """Create a Ralph-Wiggum-style autonomous CI fix loop starting from ``bare()``."""
    loop_pack = bare() | SoftwareMethodologies(
        build=(
            FreshContextLoop(
                max_iterations=max_iterations,
                require_handoff=True,
                require_complete=True,
            ),
            InnerLoopValidation(),
            VerificationBeforeCompletion(),
        ),
        risk_policy=RiskPolicy(green_lane_threshold=0.6),
    )
    return SoftwareFactory(
        model,
        workspace=workspace,
        methodologies=loop_pack,
        checks=checks,
        forge=forge,
        repairs=max(0, max_iterations - 1),
        accept=accept_ci_failure,
    )
