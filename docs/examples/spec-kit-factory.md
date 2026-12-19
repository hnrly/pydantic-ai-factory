---
title: Spec Kit factory
description: A software factory whose Build station is held to a written constitution, with changes tracked as deltas.
---

# Spec Kit factory

This example builds a [software factory](../software-factory.md) whose code must keep a team's written rules, its constitution. It uses the `spec_kit()` [methodology](../methodologies.md) pack, which adds [spec-driven](../spec-driven.md) building to Build.

The constitution can be a list of rules, inline Markdown or a path to a `CONSTITUTION.md` file. With `delta_mode=True`, the builder must also list each change to the specification as added, modified or removed.

## Run it

The example has no script of its own. Its test builds the factory offline, on Pydantic AI's `TestModel`, and checks that Build holds the constitution in delta mode:

```bash
uv run pytest tests/test_software_examples.py -k spec_kit_factory
```

## How it works

This excerpt is the default constitution and the factory:

```python test="skip"
DEFAULT_CONSTITUTION: tuple[str, ...] = (
    "Every public function has explicit type annotations and a one-line docstring.",
    "No library module uses bare assert for runtime control flow.",
    "Every behaviour change ships with an offline deterministic test.",
)


return SoftwareFactory(
    model,
    workspace=workspace,
    methodologies=spec_kit(
        constitution=constitution,
        delta_mode=delta_mode,
        model=model,
    ),
    checks=checks,
    forge=forge,
)
```

`spec_kit()` gives each station these methodologies:

| Station | Methodologies |
|---|---|
| Design | [Elephant Goldfish](../elephant-goldfish.md), two rounds |
| Build | [Inner-loop validation](../inner-loop-validation.md), [spec-driven](../spec-driven.md), [verification before completion](../verification-before-completion.md) |
| Quality | [Compartmentalised review](../compartmentalized-review.md) |

The example's `checks` are `pyright` and `pytest -q`. Build runs them as it works, and Quality runs them again in a clean room.

See the folder on GitHub: [examples/spec-kit-factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/spec-kit-factory).
