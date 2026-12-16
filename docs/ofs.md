---
title: Declarative YAML Manifest (OFS-inspired)
description: Load and export single-file factory.yaml manifests using Pydantic AI's native AgentSpec.
---

# Declarative YAML Manifest (OFS-inspired)

`pydantic_ai_factory.ofs` provides an optional loader and exporter for an **OFS-inspired single-file YAML manifest** (`factory.yaml`, schema `ofs_version: "0.1"`). Install it with the `[ofs]` extra:

```bash
pip install "pydantic-ai-factory[ofs]"
```

> **Compatibility note:** This format is inspired by Warp's Open Factory Spec, but uses a single-file `factory.yaml` manifest with inline stations. It is **not yet wire-compatible** with Warp's multi-file OFS directory layout (`factory.yaml` + `workers/*/worker.md` + `skills/*/SKILL.md` + `automations/` + `scorers/` + `benchmarks/`).

The core remains Python-first. Every station worker in `factory.yaml` is Pydantic AI's native `AgentSpec`, compiled directly via `Agent.from_spec()` rather than a custom agent configuration format. Python-native gates, methodologies, and output formatting live under `x-pydantic-factory:`.

## Loading a `factory.yaml`

By default, `load_ofs`, `loads_ofs`, and `compile_ofs` resolve gates and methodologies strictly from explicit registries (`gates={...}`, `methodologies={...}`) and the seven built-in core methodologies (`allow_imports=False`), so untrusted YAML cannot trigger arbitrary Python imports. Pass `allow_imports=True` only when loading trusted manifests that reference dotted `module:attr` Python paths.

```python
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import Gate, Goal, MemoryStore, Verdict
from pydantic_ai_factory.ofs import loads_ofs

SPEC = """
ofs_version: "0.1"
name: briefs
stations:
  - name: draft
    worker:
      name: drafter
      instructions: Draft a concise brief.
    x-pydantic-factory:
      gate: non_empty
      methodology: compound_learning
      output_format: markdown
"""

non_empty = Gate(
    "non_empty",
    "1",
    lambda art, _ev: Verdict(judgement="passed", reasons=("Non-empty.",))
    if str(art.payload).strip()
    else Verdict(judgement="failed", reasons=("Empty.",)),
)
factory = loads_ofs(
    SPEC,
    model=TestModel(call_tools=[], custom_output_text="Ready."),
    gates={"non_empty": non_empty},
)
run = factory.run_sync(Goal("Summarise Q4"), store=MemoryStore())
print(run.outcome)
#> passed
```

All seven built-in core methodologies resolve by name out of the box: `elephant_goldfish`, `compartmentalized_review`, `holdout_verification`, `adversarial_refinement`, `verification_before_completion`, `compound_learning`, and `fresh_context_loop`.

Use `load_ofs("factory.yaml", ...)` to load from disk, or `parse_ofs` / `compile_ofs` when you want to inspect the validated `OFSSpec` first.

## Exporting a Python factory

`export_ofs`, `dumps_ofs`, and `dump_ofs` serialise a `Factory` back to the single-file `factory.yaml` manifest, emitting native `AgentSpec` blocks for each station's primary agent along with `approval`, `rework`, `budget`, and `x-pydantic-factory:` extensions (including station gates, methodologies, and `output_format`):

```python
from pydantic_ai import Agent

from pydantic_ai_factory import Factory, station
from pydantic_ai_factory.ofs import dumps_ofs

drafter = Agent("test", name="drafter", instructions="Draft a concise brief.")
factory = Factory("briefs", [station(drafter, name="draft")])
yaml_text = dumps_ofs(factory, default_model="test")
print("ofs_version:" in yaml_text and "drafter" in yaml_text)
#> True
```
