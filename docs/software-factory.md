---
title: The software factory
description: An experimental four-station factory (Design, Build, Quality, Release) that turns a goal into reviewed, verified pull requests.
---

# The software factory

> **Experimental (`0.4.0`).** `pydantic-ai-factory-software` is an experimental domain package built on the generic core. Its APIs, stations, and methodology packs may evolve quickly in `0.x` releases.

The software factory is a composable four-station factory (**Design → Build → Quality → Release**) built from the same primitives as [Getting started](getting-started.md). It ships in its own package, `pydantic-ai-factory-software`, bridged by the core `[software]` meta-extra.

```bash
pip install "pydantic-ai-factory[software]" "pydantic-ai-slim[anthropic]"
# or directly:
pip install "pydantic-ai-factory-software[anthropic]"
```

```python
from pydantic_ai_factory import MemoryStore
from pydantic_ai_factory_software import SoftwareFactory

software = SoftwareFactory("anthropic:claude-opus-5-5")
store = MemoryStore()

run = software.run_sync("A to-do list web page where I can add tasks and tick them off.", store=store)
print(run.waiting.output.title)
#> To-do list

done = software.resume_sync(run.approve(by="ada"), store=store)
print(done.outcome)
#> passed
```

By default `SoftwareFactory` ships a fast, lightweight setup: a grounded Design station without forced four-round review, `InnerLoopValidation` + `VerificationBeforeCompletion` on Build when a workspace is given, clean-room checks + single-pass `CompartmentalizedReview` + `RiskPolicy` Green Lane checkpoint on Quality, and PR creation on Release when a forge is given. Every methodology is swappable or removable via `methodologies=`.

To try it in Python with no model key, give it `offline_model()`, the scripted model the `--offline` option of the [command](#from-the-terminal) uses. It makes no network calls. Its designs show that the factory works, not how a real model behaves.

```python
from pydantic_ai_factory import MemoryStore
from pydantic_ai_factory_software import SoftwareFactory, offline_model

software = SoftwareFactory(offline_model())
run = software.run_sync("A to-do list web page where I can add tasks and tick them off.", store=MemoryStore())
print(run.waiting.output.title)
#> To-do list
```

## The four stations

| Station | Output | Does | Status |
|---|---|---|---|
| [Design](design-station.md) | `Design` | Drafts a design grounded in the repository and waits for a person to approve it. | Ready (experimental) |
| [Build](build-station.md) | `BuildBundle` | Builds the approved design in an isolated workspace (`GitWorktreeWorkspace`, `DockerWorkspace`, or cloud sandbox). | Ready (experimental) |
| [Quality](quality-station.md) | `QualityReport` | Runs clean-room checks, `CompartmentalizedReview`, optional `HoldoutVerification`, and deterministic `RiskPolicy` Green Lane checks. | Ready (experimental) |
| [Release](release-station.md) | `ReleaseReport` | Delivers the change as single or `StackedPRs` pull requests via `GitHubForge` with check evidence for a person to merge. | Ready (experimental) |

## Composable methodology packs

Combine frozen `SoftwareMethodologies` packs with `|` to tune every station:

```python
from pydantic_ai_factory_software import (
    SoftwareFactory,
    bare,
    bug_fix,
    compound,
    rigorous,
    spec_kit,
    superpowers,
)

pack = superpowers() | compound()
print(len(pack.design), len(pack.build), len(pack.quality))
#> 1 5 2

stripped = SoftwareFactory("anthropic:claude-opus-5-5", methodologies=bare())
print(stripped.methodologies()["design"])
#> ()
```

Each pack puts these [methodologies](methodologies.md) on each station. No pack adds one to Release.

| Pack | Design | Build | Quality | Green Lane threshold |
|---|---|---|---|---|
| `bare()` | none | none | none | 0.4 (default) |
| `default_methodologies()` | none | [`InnerLoopValidation`](inner-loop-validation.md), [`VerificationBeforeCompletion`](verification-before-completion.md) | [`CompartmentalizedReview`](compartmentalized-review.md), one `general` stage | 0.4 |
| `superpowers()` | [`ElephantGoldfish`](elephant-goldfish.md), up to 2 rounds | `InnerLoopValidation`, [`TestDriven`](test-driven.md), [`SystematicDebugging`](systematic-debugging.md), `VerificationBeforeCompletion` | `CompartmentalizedReview`, all three stages | 0.4 (default) |
| `spec_kit(constitution=..., delta_mode=...)` | `ElephantGoldfish`, up to 2 rounds | `InnerLoopValidation`, [`SpecDriven`](spec-driven.md), `VerificationBeforeCompletion` | `CompartmentalizedReview`, all three stages | 0.4 (default) |
| `compound(lessons_dir=...)` | none | [`CodeSimplification`](code-simplification.md), `VerificationBeforeCompletion` | [`CompoundLearning`](compound-learning.md) | 0.4 (default) |
| `bug_fix()` | none | `SystematicDebugging`, `InnerLoopValidation`, `VerificationBeforeCompletion` | `CompartmentalizedReview`, one `regression` stage | 0.5 |
| `rigorous(holdout=...)` | `ElephantGoldfish` through `design_review()`: up to 4 rounds, until 2 clean rounds | `InnerLoopValidation`, `TestDriven`, `SpecDriven`, `CodeSimplification`, `VerificationBeforeCompletion` | `CompartmentalizedReview`, all three stages, plus [`HoldoutVerification`](holdout-verification.md) when `holdout` is given | 0.2 |

The Green Lane threshold is the highest risk score a change may have and still skip the person at the Quality checkpoint. A pack that sets none gets `RiskPolicy()`, whose threshold is 0.4. `a | b` adds `b`'s methodologies to each station of `a`. Where both have a methodology with the same name, or both set a risk policy, `b`'s wins.

Every station builder (`design_station`, `build_station`, `quality_station`, `release_station`) also accepts a uniform `methods=` sequence of Pydantic AI capabilities.

Runnable examples: [Bug Factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/bug-factory), [Feature Factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/feature-factory), [Spec Kit Factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/spec-kit-factory), and [Autonomous Fix Loop](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/autonomous-fix-loop).

## Options

| Option | Default | Means |
|---|---|---|
| `model` | `PYDANTIC_AI_FACTORY_MODEL` or `anthropic:claude-opus-5-5` | The model used by stations you do not override. |
| `workspace` | none | Workspace capability (such as `LocalWorkspace(path)`, `GitWorktreeWorkspace(repo)`, or `DockerWorkspace(...)`). Grounds Design read-only and wires Build and Quality automatically. |
| `methodologies` | `default_methodologies()` | A frozen `SoftwareMethodologies` pack (combined with `|`), or `bare()` to strip all methodologies. |
| `checks` | `()` | `(name, command)` checks passed to Build `InnerLoopValidation` and Quality clean-room runs. |
| `forge` | none | Forge implementation (such as `GitHubForge`) that wires Release to open PRs with check evidence. |
| `design`, `build`, `quality`, `release` | built from `methodologies` | Explicit station overrides when you want full control over a station. |
| `repairs` | `2` | How many rework attempts each station gets before escalating to a person. |
| `accept` | none | A callable `(signals) -> Goal \| Declined` that reads [signals](goals.md#signals) and returns a goal. |

## Your own Design station

`design_station(model, method=..., workspace=None)` builds the Design station, and `design_review(model=None, workspace=None)` builds its default method: [Elephant Goldfish](elephant-goldfish.md) with the three design goldfish, up to four rounds, two clean rounds in a row, contests that code checks settled, and drafts read as Markdown. `model` there is the goldfish's model; by default they use the designer's. `workspace` gives the designer, or the goldfish, read-only file tools over the code; the station builds its default review with its own workspace. Pass the station to `SoftwareFactory`, or put it in a factory of your own.

```python
from pydantic_ai_factory import Factory
from pydantic_ai_factory.methodologies import ElephantGoldfish
from pydantic_ai_factory_software import SoftwareFactory, design_station

model = "anthropic:claude-opus-5-5"
shipped = SoftwareFactory(model)
simple = SoftwareFactory(model, design=design_station(model, method=ElephantGoldfish(goldfish=())))
plain = SoftwareFactory(model, design=design_station(model, method=None))
ours = Factory("ours", [design_station(model)])

print([str(m.ref) for m in simple.methodologies()["design"]], plain.methodologies()["design"])
#> ['elephant-goldfish@2'] ()
print([agent.name for agent in ours.agents()["design"]])
#> ['designer']
```

`simple` keeps the same designer, its skills, `AskPerson` and the gate, and leaves out only the review. `plain` has no method at all.

`SoftwareFactory` is a `Factory`, so everything on the [factories](factories.md) page works on it, such as `software.agents()` and `software.intake_sync(...)`.

## From the terminal

The package installs a `factory` command that runs the same factory and asks for your decision. Pass `--methodology` to choose or compose packs (for example `--methodology superpowers+compound` or `--methodology rigorous`):

```bash
factory run "A to-do list web page where I can add tasks and tick them off." --methodology rigorous
```

```text
# To-do list

A to-do list web page where I can add tasks and tick them off.
...

design: reviewed in 3 rounds by 3 goldfish; the last round was clean.
Waiting for approval of Design@37619731dd69.
Approve, ask for changes, or reject? [a/c/r]
```

It prints the design in full first, so you decide on what you have read. Answer `a`, and the same design is written to `designs/to-do-list.md`. `factory show <run id>` prints it again for a run that is waiting. Add `--offline` to try it with a scripted model and no key. Add `--no-input` to save the waiting run instead of asking, then decide later with `factory resume <run id> --approve`.

| Option | Means |
|---|---|
| `--brief FILE` | Read the goal from a file instead. |
| `--model NAME` | The model to use. The default is `FACTORY_MODEL`, or `anthropic:claude-opus-5-5`. |
| `--approve`, `--changes NOTE`, `--reject NOTE` | Decide without being asked. |
| `--answer TEXT` | Answer every question the designer asks with this text, without being asked. Asked in the terminal, type an option's number or your own words. When a question lets you pick several, type their numbers separated by commas, such as `1, 3`. |
| `--store FOLDER` | Where runs are kept. The default is `.factory`. |
| `--out FOLDER` | Where approved designs are written. The default is `designs`. |

`factory show <run id>` prints what happened in a run. The command exits with 0 when the run passed, 1 when it ended without passing, 2 when the command was wrong, and 3 when the run is waiting for you.
