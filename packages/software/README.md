# pydantic-ai-factory-software

> **Experimental (`0.4.1`, alpha).** `pydantic-ai-factory-software` is an experimental domain package built on the generic core, [`pydantic-ai-factory`](https://pypi.org/project/pydantic-ai-factory/). Its APIs, stations, and methodology packs may change in `0.x` releases before `1.0`.

The composable four-station software factory for [Pydantic AI Factory](https://github.com/hnrly/pydantic-ai-factory).

It turns a `Goal` into reviewed, verified pull requests through four typed stations — **Design → Build → Quality → Release** — with isolated workspaces (`GitWorktreeWorkspace`, `DockerWorkspace`, or cloud sandboxes), `|`-composable `SoftwareMethodologies` packs, and zero-config bundled methodologies with `SKILL.md` + progressive `references/` (`InnerLoopValidation`, `TestDriven`, `SpecDriven(constitution=..., delta_mode=...)`, `SystematicDebugging`, `CodeSimplification`, plus re-exports of `ElephantGoldfish`, `VerificationBeforeCompletion`, `CompoundLearning`, `FreshContextLoop`, `CompartmentalizedReview`, `HoldoutVerification`, and `StackedPRs`). The generic core never depends on this package, and CI enforces that boundary.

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

## Composable methodology packs

By default, `SoftwareFactory` ships a fast, lightweight setup (`default_methodologies()`). Compose frozen `SoftwareMethodologies` packs with `|`, strip all methodologies with `bare()`, pass uniform `methods=` to any station builder (`design_station`, `build_station`, `quality_station`, `release_station`), or override full stations (`design=`, `build=`, `quality=`, `release=`):

```python
from pydantic_ai_factory_software import SoftwareFactory, bare, compound, superpowers

pack = superpowers() | compound()
print(len(pack.design), len(pack.build), len(pack.quality))
#> 1 5 2

stripped = SoftwareFactory("anthropic:claude-opus-5-5", methodologies=bare())
print(stripped.methodologies()["design"])
#> ()
```

Available packs: `bare()`, `default_methodologies()`, `superpowers()`, `spec_kit(constitution=..., delta_mode=...)`, `compound()`, `bug_fix()`, and `rigorous()`, plus `--methodology` on `factory run` (e.g. `factory run "..." --methodology superpowers+compound`).

## The four stations

| Station | Output | What it does |
|---|---|---|
| **Design** | `Design` | Drafts a software design grounded in the repository, runs optional review methodologies (such as `ElephantGoldfish`), and pauses at a human `Checkpoint`. |
| **Build** | `BuildBundle` | Implements the approved design using Pydantic AI Harness `Coder` inside an isolated workspace (`GitWorktreeWorkspace` + `worktree_permissions()` locally, `DockerWorkspace` with `--network none` in CI). |
| **Quality** | `QualityReport` | Verifies the immutable `BuildBundle` in parallel across clean-room checks, `CompartmentalizedReview`, and optional `HoldoutVerification`, with a deterministic `RiskPolicy` Green Lane. |
| **Release** | `ReleaseReport` | Opens single or `StackedPRs` pull requests via `GitHubForge`, runs bounded 2-round CI self-healing, and hands off for human merge (no auto-merge by default). |

## Examples

- [Bug Factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/bug-factory) (`bug_fix()` + `SystematicDebugging`)
- [Feature Factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/feature-factory) (`superpowers() | compound()`)
- [Spec Kit Factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/spec-kit-factory) (`spec_kit(constitution=..., delta_mode=True)`)
- [Autonomous Fix Loop](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/autonomous-fix-loop) (`FreshContextLoop` + `VerificationBeforeCompletion` + `SystematicDebugging`)

## Documentation

- [The software factory](https://hnrly.github.io/pydantic-ai-factory/software-factory/)
- [Design station](https://hnrly.github.io/pydantic-ai-factory/design-station/) · [Build station](https://hnrly.github.io/pydantic-ai-factory/build-station/) · [Quality station](https://hnrly.github.io/pydantic-ai-factory/quality-station/) · [Release station](https://hnrly.github.io/pydantic-ai-factory/release-station/)
- [Methodologies](https://hnrly.github.io/pydantic-ai-factory/methodologies/) · [Elephant Goldfish](https://hnrly.github.io/pydantic-ai-factory/elephant-goldfish/) · [Changelog](https://github.com/hnrly/pydantic-ai-factory/blob/main/CHANGELOG.md)
