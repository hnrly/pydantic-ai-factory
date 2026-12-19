"""Budget, BudgetGuard capability, and UsageSummary for cost and time governance."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Literal, Self

from pydantic import Field, model_validator
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import RunUsage, UsageLimits

from ..contracts import FactoryError, Record

BudgetPhase = Literal["explore", "wrap_up", "submit_only"]
BudgetAction = Literal["halt", "escalate", "submit_best_effort"]

BUDGET_GUARD_ID = "budget_guard"
"""Stable capability id so an agent gets at most one ``BudgetGuard``."""

WRAP_UP_INSTRUCTION = (
    "You have used most of your budget for this step. Stop broad exploration, "
    "consolidate what you have found, and prepare your final answer."
)
"""Instruction injected when the agent enters the ``wrap_up`` phase."""

SUBMIT_ONLY_INSTRUCTION = (
    "Your budget is nearly exhausted. Exploration tools have been removed. "
    "Submit your best final output now using what you already have."
)
"""Instruction injected when the agent enters the ``submit_only`` phase."""


class BudgetExceeded(FactoryError):
    """A station or factory run exceeded its configured :class:`Budget`."""

    def __init__(
        self,
        reason: str,
        *,
        usage: UsageSummary | None = None,
        budget: Budget | None = None,
    ) -> None:
        self.reason = reason
        self.usage = usage or UsageSummary()
        self.budget = budget
        super().__init__(reason)


class UsageSummary(Record):
    """Serialisable token, request, tool-call, USD cost, and wall-time summary.

    Recorded on every :class:`StationResult` and summed onto :attr:`Run.usage`.
    """

    requests: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    wall_seconds: float = 0.0

    @property
    def total_tokens(self) -> int:
        """Input plus output tokens."""
        return self.input_tokens + self.output_tokens

    def __add__(self, other: UsageSummary) -> UsageSummary:
        return UsageSummary(
            requests=self.requests + other.requests,
            tool_calls=self.tool_calls + other.tool_calls,
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            cost_usd=round(self.cost_usd + other.cost_usd, 8),
            wall_seconds=round(self.wall_seconds + other.wall_seconds, 6),
        )

    def __sub__(self, other: UsageSummary) -> UsageSummary:
        """Return the non-negative delta between two usage summaries."""
        return UsageSummary(
            requests=max(0, self.requests - other.requests),
            tool_calls=max(0, self.tool_calls - other.tool_calls),
            input_tokens=max(0, self.input_tokens - other.input_tokens),
            output_tokens=max(0, self.output_tokens - other.output_tokens),
            cache_read_tokens=max(0, self.cache_read_tokens - other.cache_read_tokens),
            cache_write_tokens=max(0, self.cache_write_tokens - other.cache_write_tokens),
            cost_usd=round(max(0.0, self.cost_usd - other.cost_usd), 8),
            wall_seconds=round(max(0.0, self.wall_seconds - other.wall_seconds), 6),
        )

    @classmethod
    def from_run_usage(cls, usage: RunUsage, *, wall_seconds: float = 0.0) -> UsageSummary:
        """Build a summary from Pydantic AI's :class:`RunUsage`."""
        cost = float(usage.cost) if usage.cost is not None else 0.0
        return cls(
            requests=usage.requests,
            tool_calls=usage.tool_calls,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            cost_usd=round(cost, 8),
            wall_seconds=round(max(0.0, wall_seconds), 6),
        )


class Budget(Record):
    """Frozen cost, token, request, and wall-clock budget for a station or factory run.

    ``wrap_up_at`` and ``submit_only_at`` control the three-phase progression enforced by
    :class:`BudgetGuard` (``"explore"`` → ``"wrap_up"`` → ``"submit_only"``).
    """

    max_tokens: int | None = Field(default=None, gt=0)
    max_cost_usd: float | None = Field(default=None, gt=0.0)
    max_wall_seconds: float | None = Field(default=None, gt=0.0)
    max_requests: int | None = Field(default=None, gt=0)
    max_tool_calls: int | None = Field(default=None, gt=0)
    wrap_up_at: float = Field(default=0.75, gt=0.0, lt=1.0)
    submit_only_at: float = Field(default=0.90, gt=0.0, le=1.0)
    on_exceed: BudgetAction = "escalate"

    @model_validator(mode="after")
    def _valid_thresholds(self) -> Self:
        if self.submit_only_at < self.wrap_up_at:
            raise ValueError("submit_only_at must be greater than or equal to wrap_up_at")
        return self

    def fraction_used(self, usage: UsageSummary, *, elapsed_seconds: float = 0.0) -> float:
        """Return the highest fraction of any configured limit consumed so far."""
        ratios: list[float] = []
        if self.max_tokens is not None:
            ratios.append(usage.total_tokens / self.max_tokens)
        if self.max_cost_usd is not None:
            ratios.append(usage.cost_usd / self.max_cost_usd)
        if self.max_wall_seconds is not None:
            ratios.append(max(elapsed_seconds, usage.wall_seconds) / self.max_wall_seconds)
        if self.max_requests is not None:
            ratios.append(usage.requests / self.max_requests)
        if self.max_tool_calls is not None:
            ratios.append(usage.tool_calls / self.max_tool_calls)
        return max(ratios, default=0.0)

    def phase(self, usage: UsageSummary, *, elapsed_seconds: float = 0.0) -> BudgetPhase:
        """Return the current phase: ``'explore'``, ``'wrap_up'``, or ``'submit_only'``."""
        ratio = self.fraction_used(usage, elapsed_seconds=elapsed_seconds)
        if ratio >= self.submit_only_at:
            return "submit_only"
        if ratio >= self.wrap_up_at:
            return "wrap_up"
        return "explore"

    def exceeded_reason(
        self,
        usage: UsageSummary,
        *,
        elapsed_seconds: float = 0.0,
        strict: bool = False,
    ) -> str | None:
        """Return why the budget was exceeded, or ``None`` if still within limits.

        When ``strict=False`` (default, before starting another request), reaching a limit
        (``>=``) blocks further requests. When ``strict=True`` (after a station finishes),
        only strictly exceeding a limit (``>``) rejects the completed output.
        """

        def _over(used: float, limit: float) -> bool:
            return used > limit if strict else used >= limit

        if self.max_tokens is not None and _over(usage.total_tokens, self.max_tokens):
            return f"token budget exceeded ({usage.total_tokens}/{self.max_tokens})"
        if self.max_cost_usd is not None and _over(usage.cost_usd, self.max_cost_usd):
            return f"cost budget exceeded (${usage.cost_usd:.4f}/${self.max_cost_usd:.4f})"
        wall = max(elapsed_seconds, usage.wall_seconds)
        if self.max_wall_seconds is not None and _over(wall, self.max_wall_seconds):
            return f"wall-clock budget exceeded ({wall:.1f}s/{self.max_wall_seconds:.1f}s)"
        if self.max_requests is not None and _over(usage.requests, self.max_requests):
            return f"request budget exceeded ({usage.requests}/{self.max_requests})"
        if self.max_tool_calls is not None and _over(usage.tool_calls, self.max_tool_calls):
            return f"tool-call budget exceeded ({usage.tool_calls}/{self.max_tool_calls})"
        return None

    def to_usage_limits(
        self,
        *,
        spent: UsageSummary | None = None,
        baseline: UsageSummary | None = None,
    ) -> UsageLimits | None:
        """Translate remaining token/cost/request/tool limits into Pydantic AI ``UsageLimits``."""
        if (
            self.max_tokens is None
            and self.max_cost_usd is None
            and self.max_requests is None
            and self.max_tool_calls is None
        ):
            return None
        used = spent or UsageSummary()
        base = baseline or UsageSummary()
        total_tokens_limit = (
            max(1, self.max_tokens - used.total_tokens + base.total_tokens)
            if self.max_tokens is not None
            else None
        )
        cost_limit = (
            Decimal(str(max(0.0, self.max_cost_usd - used.cost_usd + base.cost_usd)))
            if self.max_cost_usd is not None
            else None
        )
        request_limit = (
            max(1, self.max_requests - used.requests + base.requests)
            if self.max_requests is not None
            else None
        )
        tool_calls_limit = (
            max(0, self.max_tool_calls - used.tool_calls + base.tool_calls)
            if self.max_tool_calls is not None
            else None
        )
        return UsageLimits(
            total_tokens_limit=total_tokens_limit,
            cost_limit=cost_limit,
            request_limit=request_limit,
            tool_calls_limit=tool_calls_limit,
        )


@dataclass
class BudgetGuard(AbstractCapability[Any]):
    """Pydantic AI capability enforcing a three-phase :class:`Budget` during an agent run.

    Phases:
    - ``"explore"``: normal operation; no extra instructions, all tools available.
    - ``"wrap_up"``: injects :data:`WRAP_UP_INSTRUCTION` so the agent converges.
    - ``"submit_only"``: injects :data:`SUBMIT_ONLY_INSTRUCTION` and strips exploration
      tools in :meth:`prepare_tools` (preserving ``keep_tools``).

    Per-run timing state is isolated via :meth:`for_run` so one ``BudgetGuard`` instance
    can safely be reused across runs.
    """

    budget: Budget
    prior_usage: UsageSummary = field(default_factory=UsageSummary)
    baseline_usage: UsageSummary = field(default_factory=UsageSummary)
    keep_tools: frozenset[str] = field(default_factory=lambda: frozenset[str]())
    clock: Callable[[], float] = field(default=time.monotonic, repr=False, compare=False)
    id: str | None = field(default=BUDGET_GUARD_ID, kw_only=True)
    _started_at: float | None = field(default=None, init=False, repr=False, compare=False)

    async def for_run(self, ctx: RunContext[Any]) -> BudgetGuard:
        guard = replace(self)
        guard._started_at = self.clock()
        return guard

    def _combined_usage(self, ctx: RunContext[Any]) -> tuple[UsageSummary, float]:
        current = UsageSummary.from_run_usage(ctx.usage) - self.baseline_usage
        combined = self.prior_usage + current
        elapsed = max(0.0, self.clock() - self._started_at) if self._started_at is not None else 0.0
        return combined, self.prior_usage.wall_seconds + elapsed

    def current_phase(self, ctx: RunContext[Any]) -> BudgetPhase:
        """Return the active budget phase for ``ctx``."""
        combined, elapsed = self._combined_usage(ctx)
        return self.budget.phase(combined, elapsed_seconds=elapsed)

    def get_instructions(self) -> Any:
        def _instructions(ctx: RunContext[Any]) -> str | None:
            phase = self.current_phase(ctx)
            if phase == "submit_only":
                return SUBMIT_ONLY_INSTRUCTION
            if phase == "wrap_up":
                return WRAP_UP_INSTRUCTION
            return None

        return _instructions

    async def prepare_tools(
        self, ctx: RunContext[Any], tool_defs: list[ToolDefinition]
    ) -> list[ToolDefinition]:
        if self.current_phase(ctx) != "submit_only":
            return tool_defs
        return [tool for tool in tool_defs if tool.name in self.keep_tools]

    async def before_model_request(
        self, ctx: RunContext[Any], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        if self.budget.on_exceed == "submit_best_effort":
            return request_context
        combined, elapsed = self._combined_usage(ctx)
        reason = self.budget.exceeded_reason(combined, elapsed_seconds=elapsed)
        if reason is not None:
            raise BudgetExceeded(reason, usage=combined, budget=self.budget)
        return request_context
