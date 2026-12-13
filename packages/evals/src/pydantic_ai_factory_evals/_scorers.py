"""Continuous sampled production :class:`Scorer`s built on ``pydantic-evals``.

Scorers sample a fraction (``sampling_rate`` in ``[0.0, 1.0]``) of completed production
:class:`~pydantic_ai_factory.Run`s asynchronously using ``pydantic-evals`` evaluators
(including :class:`pydantic_evals.evaluators.LLMJudge` with a separate ``scorer_model``).

Core invariant: a scorer **never** decides a :class:`~pydantic_ai_factory.Gate` or
returns a :class:`~pydantic_ai_factory.Verdict`. It emits observability
:class:`ScoreRecord`s and :class:`TrendAlert`s only.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from pydantic_ai.models import Model
from pydantic_evals.evaluators import (
    EvaluationResult,
    Evaluator,
    EvaluatorContext,
    EvaluatorFailure,
    LLMJudge,
    OutputConfig,
)
from pydantic_evals.online import (
    EvaluationSink,
    OnlineEvalConfig,
    OnlineEvaluator,
    SinkCallback,
    run_evaluators,
)
from pydantic_evals.online_capability import OnlineEvaluation
from pydantic_evals.otel import SpanTreeRecordingError


class _EvalRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class _InputRefLike(Protocol):
    @property
    def digest(self) -> str: ...


class _UsageLike(Protocol):
    @property
    def cost_usd(self) -> float | None: ...


class ScoredRun(Protocol):
    """Structural contract for any completed factory run scored by :class:`ProductionScorer`."""

    @property
    def run_id(self) -> str: ...
    @property
    def factory(self) -> str: ...
    @property
    def factory_version(self) -> str: ...
    @property
    def mission_id(self) -> str | None: ...
    @property
    def input_ref(self) -> _InputRefLike: ...
    @property
    def output(self) -> Any: ...
    @property
    def outcome(self) -> str: ...
    @property
    def finished(self) -> bool: ...
    @property
    def tenant(self) -> str | None: ...
    @property
    def tags(self) -> Sequence[str]: ...
    @property
    def created_at(self) -> datetime: ...
    @property
    def updated_at(self) -> datetime: ...
    @property
    def usage(self) -> _UsageLike: ...
    @property
    def steps(self) -> Sequence[Any]: ...


@dataclass(frozen=True, kw_only=True)
class Scorer:
    """One sampled production scorer wrapping a native ``pydantic-evals`` evaluator."""

    name: str
    evaluator: Evaluator[Any, Any, Any]
    sampling_rate: float = 0.1
    scorer_model: str | None = None
    description: str = ""

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("Scorer.name must be non-empty")
        if not (0.0 <= self.sampling_rate <= 1.0):
            raise ValueError(
                f"Scorer.sampling_rate must be in [0.0, 1.0], got {self.sampling_rate}"
            )

    @classmethod
    def from_rubric(
        cls,
        name: str,
        rubric: str,
        *,
        scorer_model: Model | str,
        sampling_rate: float = 0.1,
        include_input: bool = True,
        description: str = "",
    ) -> Scorer:
        """Build an LLM-as-a-judge :class:`Scorer` backed by ``pydantic_evals.LLMJudge``.

        Use a ``scorer_model`` separate from the factory's worker models.
        """
        judge = LLMJudge(
            rubric=rubric,
            model=scorer_model,
            include_input=include_input,
            score=OutputConfig(evaluation_name=f"{name}_score", include_reason=True),
            assertion=OutputConfig(evaluation_name=f"{name}_pass", include_reason=True),
        )
        model_label = scorer_model if isinstance(scorer_model, str) else scorer_model.model_id
        return cls(
            name=name,
            evaluator=judge,
            sampling_rate=sampling_rate,
            scorer_model=model_label,
            description=description or rubric,
        )

    def to_online_evaluator(
        self,
        *,
        sink: EvaluationSink | Sequence[EvaluationSink | SinkCallback] | SinkCallback | None = None,
        max_concurrency: int = 10,
    ) -> OnlineEvaluator:
        """Convert this scorer into a native ``pydantic_evals.online.OnlineEvaluator``."""
        return OnlineEvaluator(
            evaluator=self.evaluator,
            sample_rate=self.sampling_rate,
            max_concurrency=max_concurrency,
            sink=sink,
        )


class ScoreRecord(_EvalRecord):
    """One observability measurement emitted by a :class:`Scorer` for a completed ``Run``."""

    scorer: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    factory: str = Field(min_length=1)
    score: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Normalised numeric score in [0.0, 1.0], when the evaluator emitted one.",
    )
    passed: bool | None = Field(
        default=None,
        description="Boolean assertion result, when the evaluator emitted one.",
    )
    reason: str = Field(default="", description="Evaluator justification or failure message.")
    scorer_model: str | None = Field(default=None)
    failed: bool = Field(
        default=False,
        description="True when the evaluator raised an exception during scoring.",
    )
    scored_at: AwareDatetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="UTC timestamp when the score was recorded.",
    )
    metadata: dict[str, Any] = Field(default_factory=dict)


class TrendAlert(_EvalRecord):
    """Alert emitted when a scorer's recent window drops below its baseline window."""

    scorer: str = Field(min_length=1)
    baseline_mean: float = Field(ge=0.0, le=1.0)
    recent_mean: float = Field(ge=0.0, le=1.0)
    drop: float = Field(ge=0.0, description="baseline_mean - recent_mean.")
    baseline_samples: int = Field(ge=1)
    recent_samples: int = Field(ge=1)
    message: str = Field(min_length=1)


class ScorerReport(_EvalRecord):
    """Aggregated observability report produced by :meth:`ProductionScorer.score_runs`."""

    records: tuple[ScoreRecord, ...] = ()
    alerts: tuple[TrendAlert, ...] = ()
    runs_considered: int = Field(default=0, ge=0)
    runs_sampled: int = Field(default=0, ge=0)

    def mean_score(self, scorer: str) -> float | None:
        """Return the mean numeric score for ``scorer``, or ``None`` if no numeric scores exist."""
        values = [r.score for r in self.records if r.scorer == scorer and r.score is not None]
        if not values:
            return None
        return sum(values) / len(values)


def _extract_score_fields(
    results: Sequence[EvaluationResult[Any]],
    failures: Sequence[EvaluatorFailure],
) -> tuple[float | None, bool | None, str, bool]:
    if failures:
        first = failures[0]
        return None, None, f"{type(first.error_message).__name__}: {first.error_message}", True

    score: float | None = None
    passed: bool | None = None
    reasons: list[str] = []

    for item in results:
        if item.reason:
            reasons.append(item.reason)
        val = item.value
        if isinstance(val, bool):
            passed = val if passed is None else (passed and val)
        elif isinstance(val, (int, float)):
            clamped = max(0.0, min(1.0, float(val)))
            score = clamped if score is None else score

    if score is None and passed is not None:
        score = 1.0 if passed else 0.0

    return score, passed, "; ".join(dict.fromkeys(reasons)), False


def _run_to_evaluator_context(run: ScoredRun) -> EvaluatorContext[Any, Any, Any]:
    duration = max(0.0, (run.updated_at - run.created_at).total_seconds())
    return EvaluatorContext(
        name=run.run_id,
        inputs={
            "factory": run.factory,
            "factory_version": run.factory_version,
            "mission_id": run.mission_id,
            "input_ref": run.input_ref.digest,
        },
        output=run.output,
        expected_output=None,
        metadata={
            "run_id": run.run_id,
            "factory": run.factory,
            "outcome": run.outcome,
            "finished": run.finished,
            "tenant": run.tenant,
            "tags": list(run.tags),
        },
        duration=duration,
        _span_tree=SpanTreeRecordingError("Spans are not recorded for stored Run scoring."),
        attributes={
            "factory.run_id": run.run_id,
            "factory.name": run.factory,
            "factory.outcome": run.outcome,
        },
        metrics={
            "cost_usd": float(run.usage.cost_usd or 0.0),
            "steps": float(len(run.steps)),
        },
    )


def detect_trend_alerts(
    records: Sequence[ScoreRecord],
    *,
    drop_threshold: float = 0.10,
    min_window: int = 3,
) -> tuple[TrendAlert, ...]:
    """Compare the first half (baseline) vs second half (recent) of each scorer's numeric scores."""
    if min_window < 1:
        raise ValueError(f"min_window must be >= 1, got {min_window}")
    if drop_threshold < 0.0:
        raise ValueError(f"drop_threshold must be >= 0.0, got {drop_threshold}")

    by_scorer: dict[str, list[float]] = {}
    for rec in records:
        if rec.score is not None and not rec.failed:
            by_scorer.setdefault(rec.scorer, []).append(rec.score)

    alerts: list[TrendAlert] = []
    for scorer_name, scores in sorted(by_scorer.items()):
        if len(scores) < min_window * 2:
            continue
        split = len(scores) // 2
        baseline = scores[:split]
        recent = scores[split:]
        baseline_mean = sum(baseline) / len(baseline)
        recent_mean = sum(recent) / len(recent)
        drop = baseline_mean - recent_mean
        if drop >= drop_threshold:
            pct = drop * 100.0
            alerts.append(
                TrendAlert(
                    scorer=scorer_name,
                    baseline_mean=baseline_mean,
                    recent_mean=recent_mean,
                    drop=drop,
                    baseline_samples=len(baseline),
                    recent_samples=len(recent),
                    message=(
                        f"Scorer {scorer_name!r} dropped by {pct:.1f}% "
                        f"({baseline_mean:.3f} -> {recent_mean:.3f})."
                    ),
                )
            )
    return tuple(alerts)


@dataclass(frozen=True, kw_only=True)
class ProductionScorer:
    """Samples completed :class:`~pydantic_ai_factory.Run`s and runs :class:`Scorer`s.

    Sampling is deterministic when ``seed`` is provided (keyed on ``(seed, scorer.name,
    run_id)``) and uses ``random.random()`` otherwise.
    """

    scorers: tuple[Scorer, ...] = field(default=())
    seed: int | None = None
    drop_threshold: float = 0.10
    min_window: int = 3

    def should_sample(self, scorer: Scorer, run_id: str) -> bool:
        """Return True when ``scorer`` should evaluate ``run_id``."""
        if scorer.sampling_rate <= 0.0:
            return False
        if scorer.sampling_rate >= 1.0:
            return True
        if self.seed is not None:
            digest = hashlib.sha256(f"{self.seed}:{scorer.name}:{run_id}".encode()).digest()
            draw = int.from_bytes(digest[:8], "big") / float(1 << 64)
            return draw < scorer.sampling_rate
        return random.random() < scorer.sampling_rate

    async def score_run(self, run: ScoredRun, *, force: bool = False) -> tuple[ScoreRecord, ...]:
        """Run sampled scorers against one completed ``Run`` asynchronously."""
        if run.outcome in ("running", "waiting"):
            return ()

        ctx = _run_to_evaluator_context(run)
        emitted: list[ScoreRecord] = []
        for scorer in self.scorers:
            if not force and not self.should_sample(scorer, run.run_id):
                continue
            results, failures = await run_evaluators([scorer.evaluator], ctx)
            score, passed, reason, failed = _extract_score_fields(results, failures)
            emitted.append(
                ScoreRecord(
                    scorer=scorer.name,
                    run_id=run.run_id,
                    factory=run.factory,
                    score=score,
                    passed=passed,
                    reason=reason,
                    scorer_model=scorer.scorer_model,
                    failed=failed,
                    metadata={"outcome": run.outcome, "finished": run.finished},
                )
            )
        return tuple(emitted)

    async def score_runs(
        self,
        runs: Sequence[ScoredRun],
        *,
        force: bool = False,
    ) -> ScorerReport:
        """Sample and score a sequence of completed runs, returning records and trend alerts."""
        records: list[ScoreRecord] = []
        considered = 0
        sampled_runs = 0
        for run in runs:
            if run.outcome in ("running", "waiting"):
                continue
            considered += 1
            run_records = await self.score_run(run, force=force)
            if run_records:
                sampled_runs += 1
                records.extend(run_records)

        alerts = detect_trend_alerts(
            records,
            drop_threshold=self.drop_threshold,
            min_window=self.min_window,
        )
        return ScorerReport(
            records=tuple(records),
            alerts=alerts,
            runs_considered=considered,
            runs_sampled=sampled_runs,
        )

    def as_online_capability(
        self,
        *,
        id: str = "factory-production-scorer",
        sink: EvaluationSink | Sequence[EvaluationSink | SinkCallback] | SinkCallback | None = None,
        config: OnlineEvalConfig | None = None,
        max_concurrency: int = 10,
    ) -> OnlineEvaluation[Any]:
        """Build a native ``pydantic_evals.online_capability.OnlineEvaluation`` capability."""
        return OnlineEvaluation(
            id=id,
            evaluators=[
                scorer.to_online_evaluator(sink=sink, max_concurrency=max_concurrency)
                for scorer in self.scorers
            ],
            config=config,
        )
