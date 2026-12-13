"""Pareto-front model selection and :class:`ModelPolicy` for factory routing.

Benchmarking arms across models, harnesses, and methodologies yields points in
(quality, cost_usd, latency_seconds) space. :func:`pareto_front` computes the exact
non-dominated frontier, and :class:`ModelPolicy` picks the best frontier model for a
caller's cost, latency, and quality constraints.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _EvalRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


PolicyPreference = Literal["quality", "cost", "latency", "balanced"]
"""Selection objective used by :meth:`ModelPolicy.select`."""


class NoEligibleModelError(ValueError):
    """Raised when no model on the Pareto frontier satisfies the requested constraints."""


class ModelPoint(_EvalRecord):
    """One measured (arm, model) outcome in quality/cost/latency space."""

    arm: str = Field(min_length=1, description="Benchmark arm identifier.")
    model: str = Field(min_length=1, description="Model identifier (e.g. provider:model).")
    quality: float = Field(ge=0.0, le=1.0, description="Primary quality score in [0.0, 1.0].")
    cost_usd: float = Field(ge=0.0, description="Mean spend per task in USD.")
    latency_seconds: float = Field(ge=0.0, description="Mean wall-clock latency in seconds.")
    pass_rate: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Optional binary pass rate in [0.0, 1.0].",
    )
    samples: int = Field(default=1, ge=1, description="Number of runs averaged into this point.")
    methodology: str = Field(default="", description="Optional methodology label for this arm.")
    metadata: dict[str, Any] = Field(default_factory=dict, description="Extra benchmark metadata.")


def _dominates(a: ModelPoint, b: ModelPoint) -> bool:
    """Return True when ``a`` Pareto-dominates ``b`` (higher quality, lower cost & latency)."""
    no_worse = (
        a.quality >= b.quality
        and a.cost_usd <= b.cost_usd
        and a.latency_seconds <= b.latency_seconds
    )
    strictly_better = (
        a.quality > b.quality or a.cost_usd < b.cost_usd or a.latency_seconds < b.latency_seconds
    )
    return no_worse and strictly_better


class ParetoFrontier(_EvalRecord):
    """Non-dominated Pareto frontier and dominated points from a benchmark matrix."""

    frontier: tuple[ModelPoint, ...] = Field(
        default=(),
        description="Non-dominated points ordered by descending quality, then ascending cost.",
    )
    dominated: tuple[ModelPoint, ...] = Field(
        default=(),
        description="Points strictly dominated by at least one point on the frontier.",
    )

    @property
    def all_points(self) -> tuple[ModelPoint, ...]:
        """Every point evaluated, frontier first."""
        return (*self.frontier, *self.dominated)

    def to_markdown_table(self) -> str:
        """Render the frontier and dominated points as a compact Markdown table."""
        lines = [
            "| Arm | Model | Methodology | Quality | Cost (USD) | Latency (s) | Pareto |",
            "|---|---|---|---|---|---|---|",
        ]
        for point in self.frontier:
            lines.append(
                f"| {point.arm} | {point.model} | {point.methodology or '-'} "
                f"| {point.quality:.3f} | ${point.cost_usd:.4f} "
                f"| {point.latency_seconds:.2f} | yes |"
            )
        for point in self.dominated:
            lines.append(
                f"| {point.arm} | {point.model} | {point.methodology or '-'} "
                f"| {point.quality:.3f} | ${point.cost_usd:.4f} "
                f"| {point.latency_seconds:.2f} | no |"
            )
        return "\n".join(lines)


def pareto_front(points: Sequence[ModelPoint]) -> ParetoFrontier:
    """Compute the exact 3-objective Pareto front (max quality, min cost, min latency)."""
    frontier: list[ModelPoint] = []
    dominated: list[ModelPoint] = []
    for i, candidate in enumerate(points):
        is_dominated = any(
            i != j and _dominates(other, candidate) for j, other in enumerate(points)
        )
        if is_dominated:
            dominated.append(candidate)
        else:
            frontier.append(candidate)

    frontier.sort(key=lambda p: (-p.quality, p.cost_usd, p.latency_seconds, p.arm, p.model))
    dominated.sort(key=lambda p: (-p.quality, p.cost_usd, p.latency_seconds, p.arm, p.model))
    return ParetoFrontier(frontier=tuple(frontier), dominated=tuple(dominated))


def _normalise(value: float, low: float, high: float, *, higher_is_better: bool) -> float:
    if high <= low:
        return 1.0
    ratio = (value - low) / (high - low)
    return ratio if higher_is_better else 1.0 - ratio


class ModelPolicy(_EvalRecord):
    """Selects a model from a benchmarked Pareto frontier under budget and latency bounds."""

    frontier: tuple[ModelPoint, ...] = Field(
        min_length=1,
        description="Pareto-optimal candidate points.",
    )
    default_preference: PolicyPreference = Field(
        default="balanced",
        description="Default selection objective when select() omits preference.",
    )
    max_cost_usd: float | None = Field(
        default=None,
        ge=0.0,
        description="Optional default per-task cost ceiling in USD.",
    )
    max_latency_seconds: float | None = Field(
        default=None,
        ge=0.0,
        description="Optional default latency ceiling in seconds.",
    )
    min_quality: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Optional default quality floor in [0.0, 1.0].",
    )

    @classmethod
    def from_frontier(
        cls,
        frontier: ParetoFrontier,
        *,
        default_preference: PolicyPreference = "balanced",
        max_cost_usd: float | None = None,
        max_latency_seconds: float | None = None,
        min_quality: float | None = None,
    ) -> ModelPolicy:
        """Build a :class:`ModelPolicy` from a computed :class:`ParetoFrontier`."""
        if not frontier.frontier:
            raise NoEligibleModelError("cannot build ModelPolicy from an empty Pareto frontier")
        return cls(
            frontier=frontier.frontier,
            default_preference=default_preference,
            max_cost_usd=max_cost_usd,
            max_latency_seconds=max_latency_seconds,
            min_quality=min_quality,
        )

    @classmethod
    def from_points(
        cls,
        points: Sequence[ModelPoint],
        *,
        default_preference: PolicyPreference = "balanced",
        max_cost_usd: float | None = None,
        max_latency_seconds: float | None = None,
        min_quality: float | None = None,
    ) -> ModelPolicy:
        """Compute the Pareto frontier from ``points`` and build a :class:`ModelPolicy`."""
        return cls.from_frontier(
            pareto_front(points),
            default_preference=default_preference,
            max_cost_usd=max_cost_usd,
            max_latency_seconds=max_latency_seconds,
            min_quality=min_quality,
        )

    def eligible(
        self,
        *,
        max_cost_usd: float | None = None,
        max_latency_seconds: float | None = None,
        min_quality: float | None = None,
    ) -> tuple[ModelPoint, ...]:
        """Return every frontier point satisfying the active constraints."""
        cost_cap = self.max_cost_usd if max_cost_usd is None else max_cost_usd
        latency_cap = (
            self.max_latency_seconds if max_latency_seconds is None else max_latency_seconds
        )
        quality_floor = self.min_quality if min_quality is None else min_quality

        matched: list[ModelPoint] = []
        for point in self.frontier:
            if cost_cap is not None and point.cost_usd > cost_cap:
                continue
            if latency_cap is not None and point.latency_seconds > latency_cap:
                continue
            if quality_floor is not None and point.quality < quality_floor:
                continue
            matched.append(point)
        return tuple(matched)

    def select(
        self,
        *,
        preference: PolicyPreference | None = None,
        max_cost_usd: float | None = None,
        max_latency_seconds: float | None = None,
        min_quality: float | None = None,
    ) -> ModelPoint:
        """Pick the best eligible frontier point for ``preference`` and the given bounds."""
        candidates = self.eligible(
            max_cost_usd=max_cost_usd,
            max_latency_seconds=max_latency_seconds,
            min_quality=min_quality,
        )
        if not candidates:
            raise NoEligibleModelError(
                "no frontier model satisfies the requested quality/cost/latency constraints"
            )

        objective = self.default_preference if preference is None else preference
        if objective == "quality":
            return min(candidates, key=lambda p: (-p.quality, p.cost_usd, p.latency_seconds))
        if objective == "cost":
            return min(candidates, key=lambda p: (p.cost_usd, -p.quality, p.latency_seconds))
        if objective == "latency":
            return min(candidates, key=lambda p: (p.latency_seconds, -p.quality, p.cost_usd))

        q_lo = min(p.quality for p in candidates)
        q_hi = max(p.quality for p in candidates)
        c_lo = min(p.cost_usd for p in candidates)
        c_hi = max(p.cost_usd for p in candidates)
        l_lo = min(p.latency_seconds for p in candidates)
        l_hi = max(p.latency_seconds for p in candidates)

        def _balanced_key(point: ModelPoint) -> tuple[float, float, float]:
            q_score = _normalise(point.quality, q_lo, q_hi, higher_is_better=True)
            c_score = _normalise(point.cost_usd, c_lo, c_hi, higher_is_better=False)
            l_score = _normalise(point.latency_seconds, l_lo, l_hi, higher_is_better=False)
            composite = 0.5 * q_score + 0.3 * c_score + 0.2 * l_score
            return (-composite, -point.quality, point.cost_usd)

        return min(candidates, key=_balanced_key)
