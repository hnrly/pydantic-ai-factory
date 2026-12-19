---
title: Feature factory
description: A feature-delivery software factory made by joining two methodology packs with the | operator.
---

# Feature factory

This example builds a Design, Build, Quality and Release [software factory](../software-factory.md) by joining two [methodology](../methodologies.md) packs. `superpowers()` adds test-driven building, systematic debugging and review. `compound()` adds code simplification and lessons that carry across runs.

A risk policy sends low-risk changes straight on to a pull request. Higher-risk changes wait for a person to [approve](../approvals.md) them.

## Run it

The example has no script of its own. Its test builds the factory offline, on Pydantic AI's `TestModel`, and checks each station's methodologies:

```bash
uv run pytest tests/test_software_examples.py -k feature_factory
```

## How it works

This excerpt is the body of `build_feature_factory`:

```python test="skip"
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
    return SoftwareFactory(
        model,
        workspace=workspace,
        methodologies=superpowers(model=model) | compound(lessons_dir=lessons_dir),
        checks=checks,
        forge=forge,
        base_branch=base_branch,
        risk_policy=RiskPolicy(green_lane_threshold=0.35),
    )
```

`superpowers() | compound()` gives each station these methodologies:

| Station | Methodologies |
|---|---|
| Design | [Elephant Goldfish](../elephant-goldfish.md), two rounds |
| Build | [Inner-loop validation](../inner-loop-validation.md), [test-driven](../test-driven.md), [systematic debugging](../systematic-debugging.md), [verification before completion](../verification-before-completion.md), [code simplification](../code-simplification.md) |
| Quality | [Compartmentalised review](../compartmentalized-review.md), [compound learning](../compound-learning.md) |

Both packs include verification before completion. The `|` operator attaches it once.

`checks` are the commands that inner-loop validation runs during Build, and that Quality runs again in a clean room. `forge` is where Release opens the pull request. With no forge, the factory has no Release station and stops after Quality.

See the folder on GitHub: [examples/feature-factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/feature-factory).
