# pydantic-ai-factory-evals

> **Pre-release (`0.4.0`, alpha).** Part of the [Pydantic AI Factory](https://github.com/hnrly/pydantic-ai-factory) workspace. Breaking changes may be made in `0.x` releases before `1.0`.

The evaluation framework for [Pydantic AI Factory](https://github.com/hnrly/pydantic-ai-factory), built on [`pydantic-evals`](https://ai.pydantic.dev/evals/).

Measure factories, individual stations, methodologies, and external coding tools (such as Claude Code) through one uniform three-port contract with simulated stakeholders, leak-checked Docker sandboxes, deterministic fact grading, quoted checklist judges, Git-SHA replay benchmarks, Pareto-front model selection, continuous production scorers, and paper-cut collection. The generic core (`pydantic-ai-factory`) never depends on this package, and CI enforces that boundary.

## Install

```bash
pip install "pydantic-ai-factory[evals]"
# or directly:
pip install pydantic-ai-factory-evals
```

## Quickstart: Pareto-front model selection

Compare measured arms across quality, cost, and latency, compute the non-dominated Pareto frontier, and pick a model policy deterministically:

```python
from pydantic_ai_factory_evals import ModelPoint, ModelPolicy, pareto_front

points = (
    ModelPoint(arm="opus", model="anthropic:claude-opus-4-6", quality=0.96, cost_usd=0.60, latency_seconds=14.0),
    ModelPoint(arm="sonnet", model="anthropic:claude-sonnet-4-6", quality=0.90, cost_usd=0.15, latency_seconds=4.5),
    ModelPoint(arm="haiku", model="anthropic:claude-haiku-4-5", quality=0.72, cost_usd=0.02, latency_seconds=1.0),
    ModelPoint(arm="dominated", model="model:slow", quality=0.80, cost_usd=0.30, latency_seconds=9.0),
)

frontier = pareto_front(points)
policy = ModelPolicy.from_frontier(frontier)
print(len(frontier.frontier), policy.select(preference="balanced").arm)
#> 3 sonnet
```

## What ships in this package

- **Three-port harness**: `FactorySystem`, `StationSystem`, and `ClaudeCodeSystem` tested through identical brief, stakeholder, and delivery ports.
- **Deterministic grading & suites**: `Suite`, `run_experiment`, `regrade`, `FactSheet`, canary leak scanning (`scan`, `check_clean`), `ChecklistJudge`, `SuccessRate`, `PassK`, and `pydantic_ai_factory_evals.stats`.
- **Git-SHA replay benchmarks**: `RepoRef`, `ReplayTask`, `ReplayArm`, `materialize_repo_ref`, and `run_replay_matrix` backed by `pydantic_evals.Dataset`.
- **Continuous production scorers**: `Scorer`, `ProductionScorer`, `ScoreRecord`, `TrendAlert`, and `as_online_capability()` for non-gating observability.
- **Paper-cut collector**: `PaperCutCollector` clusters recurring friction into human-approved `ImprovementProposal`s (`requires_human_approval = True`).

## Documentation

- [Measuring factories and stations](https://hnrly.github.io/pydantic-ai-factory/evals/)
- [Software Factory Evals](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/project/measuring.md)
- [Changelog](https://github.com/hnrly/pydantic-ai-factory/blob/main/CHANGELOG.md)
