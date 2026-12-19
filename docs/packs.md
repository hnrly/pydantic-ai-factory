---
title: Methodology packs
description: Ready-made sets of methodologies for the software factory's four stations, combined with |.
---

# Methodology packs

A pack is a frozen `SoftwareMethodologies` value: the [methodologies](methodologies.md) to put on each of the [software factory's](software-factory.md) four stations. Pass one as `methodologies=`, and combine packs with `|`.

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

## What each pack contains

No pack adds a methodology to Release.

| Pack | Design | Build | Quality | Green Lane threshold |
|---|---|---|---|---|
| `bare()` | none | none | none | 0.4 (default) |
| `default_methodologies()` | none | [`InnerLoopValidation`](inner-loop-validation.md), [`VerificationBeforeCompletion`](verification-before-completion.md) | [`CompartmentalizedReview`](compartmentalized-review.md), one `general` stage | 0.4 |
| `superpowers()` | [`ElephantGoldfish`](elephant-goldfish.md), up to 2 rounds | `InnerLoopValidation`, [`TestDriven`](test-driven.md), [`SystematicDebugging`](systematic-debugging.md), `VerificationBeforeCompletion` | `CompartmentalizedReview`, all three stages | 0.4 (default) |
| `spec_kit(constitution=..., delta_mode=...)` | `ElephantGoldfish`, up to 2 rounds | `InnerLoopValidation`, [`SpecDriven`](spec-driven.md), `VerificationBeforeCompletion` | `CompartmentalizedReview`, all three stages | 0.4 (default) |
| `compound(lessons_dir=...)` | none | [`CodeSimplification`](code-simplification.md), `VerificationBeforeCompletion` | [`CompoundLearning`](compound-learning.md) | 0.4 (default) |
| `bug_fix()` | none | `SystematicDebugging`, `InnerLoopValidation`, `VerificationBeforeCompletion` | `CompartmentalizedReview`, one `regression` stage | 0.5 |
| `rigorous(holdout=...)` | `ElephantGoldfish` through `design_review()`: up to 4 rounds, until 2 clean rounds | `InnerLoopValidation`, `TestDriven`, `SpecDriven`, `CodeSimplification`, `VerificationBeforeCompletion` | `CompartmentalizedReview`, all three stages, plus [`HoldoutVerification`](holdout-verification.md) when `holdout` is given | 0.2 |

The Green Lane threshold is the highest risk score a change may have and still skip the person at the Quality checkpoint. A pack that sets none gets `RiskPolicy()`, whose threshold is 0.4.

## Combining packs

`a | b` adds `b`'s methodologies to each station of `a`. Where both have a methodology with the same name, or both set a risk policy, `b`'s wins.

## From the terminal

The `factory` command takes the same packs by name. Join names with `+` to combine them:

```bash
factory run "A to-do list web page where I can add tasks and tick them off." --methodology superpowers+compound
```

## Your own methodologies

Every station builder, `design_station`, `build_station`, `quality_station` and `release_station`, takes `methods=`: any Pydantic AI capabilities to add to that station.

## Examples

[Bug Factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/bug-factory), [Feature Factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/feature-factory), [Spec Kit Factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/spec-kit-factory), and [Autonomous Fix Loop](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/autonomous-fix-loop).
