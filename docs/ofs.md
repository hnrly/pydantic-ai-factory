---
title: Open Factory Spec (OFS)
description: Load and export factory.yaml documents using Pydantic AI's native AgentSpec.
---

# Open Factory Spec (OFS)

`pydantic_ai_factory.ofs` provides an optional loader and exporter for Open Factory Spec `v0.1` (`factory.yaml`) documents. Install it with the `[ofs]` extra:

```bash
pip install "pydantic-ai-factory[ofs]"
```

The core remains Python-first. Every station worker in `factory.yaml` is Pydantic AI's native `AgentSpec`, compiled directly via `Agent.from_spec()` rather than a custom agent configuration format. Python-native gates, methodologies, and output formatting live under `x-pydantic-factory:`.

## Loading a `factory.yaml`

```python
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import Gate, MemoryStore, Mission, Verdict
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
      output_format: markdown
"""

non_empty = Gate(
    "non_empty",
    "1",
    lambda art, _ev: Verdict(judgement="passed", reasons=("Non-empty.",))
    if str(art.payload).strip()
    else Verdict(judgement="failed", reasons=("Empty.",)),
)
factory = loads_ofs(SPEC, model=TestModel(custom_output_text="Ready."), gates={"non_empty": non_empty})
run = factory.run_sync(Mission("Summarise Q4"), store=MemoryStore())
print(run.outcome)
#> passed
```

Use `load_ofs("factory.yaml", ...)` to load from disk, or `parse_ofs` / `compile_ofs` when you want to inspect the validated `OFSSpec` first.

## Exporting a Python factory

`export_ofs`, `dumps_ofs`, and `dump_ofs` serialise any `Factory` back to OFS `v0.1` YAML, emitting native `AgentSpec` blocks for each station's primary agent along with `approval`, `rework`, `budget`, and `x-pydantic-factory:` extensions:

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
