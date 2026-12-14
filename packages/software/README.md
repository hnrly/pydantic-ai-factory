# pydantic-ai-factory-software

> **Experimental (`0.4.0`, alpha).** `pydantic-ai-factory-software` is an experimental domain package built on the generic core, [`pydantic-ai-factory`](https://pypi.org/project/pydantic-ai-factory/). Its APIs, stations, and presets may change in `0.x` releases before `1.0`.

The ready-made four-station software factory for [Pydantic AI Factory](https://github.com/hnrly/pydantic-ai-factory).

It turns a `Goal` into reviewed, verified pull requests through four typed stations — **Design → Build → Quality → Release** — with isolated workspaces (`GitWorktreeWorkspace`, `DockerWorkspace`, or cloud sandboxes) and zero-config bundled methodologies (`ElephantGoldfish`, `InnerLoopValidation`, `TestDriven`, `SpecDriven`, `CompartmentalizedReview`, `HoldoutVerification`, `StackedPRs`). The generic core never depends on this package, and CI enforces that boundary.

## Install

Install via the core meta-extra or directly with your model provider extra:

```bash
pip install "pydantic-ai-factory[software]" "pydantic-ai-slim[anthropic]"
# or directly:
pip install "pydantic-ai-factory-software[anthropic]"
```

## Quickstart

Try it from the terminal with no model key using `--offline`:

```bash
factory run "A to-do list web page where I can add tasks and tick them off." --offline
```

Or run `SoftwareFactory` in Python:

```python
from pydantic_ai_factory import MemoryStore
from pydantic_ai_factory_software import SoftwareFactory

software = SoftwareFactory("anthropic:claude-opus-5-5")
store = MemoryStore()

run = software.run_sync(
    "A to-do list web page where I can add tasks and tick them off.",
    store=store,
)
print(run.waiting.kind, run.waiting.output.title)
#> approval To-do list
```

## Three-tier configuration

`SoftwareFactory` supports three tiers of control so you only wire what you want to customise:

1. **Zero-config & presets**: `SoftwareFactory()` (uses `PYDANTIC_AI_FACTORY_MODEL` or the default model) or `SoftwareFactory.from_preset("standard" | "tdd-strict" | "fast-fix" | "minimal", ...)`.
2. **Methodology kwargs**: swap methodologies directly with `design_method=`, `build_methodologies=`, `quality_review=`, and `quality_holdout=`.
3. **Full station overrides**: supply custom `design=`, `build=`, `quality=`, and `release=` stations built with `design_station`, `build_station`, `quality_station`, and `release_station`.

## The four stations

| Station | Output | What it does |
|---|---|---|
| **Design** | `Design` | Drafts a software design, runs fresh Elephant Goldfish reviewers until clean, and pauses at a human `Checkpoint`. |
| **Build** | `BuildBundle` | Implements the approved design using Pydantic AI Harness `Coder` inside an isolated workspace (`GitWorktreeWorkspace` + `worktree_permissions()` locally, `DockerWorkspace` with `--network none` in CI). |
| **Quality** | `QualityReport` | Verifies the immutable `BuildBundle` in parallel across clean-room checks, `CompartmentalizedReview`, and `HoldoutVerification`, with a deterministic `RiskPolicy` Green Lane. |
| **Release** | `ReleaseReport` | Opens single or `StackedPRs` pull requests via `GitHubForge`, runs bounded 2-round CI self-healing, and hands off for human merge (no auto-merge by default). |

## Documentation

- [The software factory](https://hnrly.github.io/pydantic-ai-factory/software-factory/)
- [Design station](https://hnrly.github.io/pydantic-ai-factory/design-station/) · [Build station](https://hnrly.github.io/pydantic-ai-factory/build-station/) · [Quality station](https://hnrly.github.io/pydantic-ai-factory/quality-station/) · [Release station & presets](https://hnrly.github.io/pydantic-ai-factory/release-station/)
- [Elephant Goldfish](https://hnrly.github.io/pydantic-ai-factory/elephant-goldfish/) · [Changelog](https://github.com/hnrly/pydantic-ai-factory/blob/main/CHANGELOG.md)
