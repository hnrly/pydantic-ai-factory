---
title: Spec-Driven
description: Build against an approved specification, and prove every acceptance criterion before the work can pass.
---

# Spec-Driven

Spec-Driven treats the approved design as a contract: build what it asks for, nothing more, and show how each acceptance criterion was checked. It follows GitHub's Spec Kit, which adds a project constitution, and OpenSpec, which records changes to an existing specification as deltas. `SpecDriven` lives in the experimental `pydantic-ai-factory-software` package.

```python
from pydantic_ai import Agent

from pydantic_ai_factory import MemoryStore, station
from pydantic_ai_factory_software.methodologies import SpecCoverageReport, SpecDriven

ADD = "A task typed and entered appears in the list."
KEEP = "Ticked tasks stay ticked after a reload."

builder = Agent(
    "anthropic:claude-opus-5-5",
    name="builder",
    instructions="Build the approved design.",
    capabilities=[SpecDriven(expected_criteria=(ADD, KEEP))],
)

store = MemoryStore()
design = f"A to-do list page. Acceptance criteria: {ADD} {KEEP}"
result = station(builder).run_sync(design, store=store)
print(result.outcome, result.decision.reasons)
#> passed ('all 2 acceptance criterion(a) verified',)

for ref in result.evidence:
    report = store.get_sync(ref, SpecCoverageReport).payload
    print([(item.criterion, item.satisfied) for item in report.criteria])
    #> [('A task typed and entered appears in the list.', True), ('Ticked tasks stay ticked after a reload.', False)]
    #> [('A task typed and entered appears in the list.', True), ('Ticked tasks stay ticked after a reload.', True)]
```

The builder's first report left the reload criterion unmet, so the methodology sent it back once to finish the job. A real builder also needs tools to write files and run checks, such as a [workspace](build-station.md).

Use it on a [Build station](build-station.md) once a design is approved. To fix a bug, use [Systematic Debugging](systematic-debugging.md) instead.

## What the gate checks

The builder records a `SpecCoverageReport` with the `record_spec_coverage` tool. It holds a `SpecCriterionStatus` per criterion, a `ConstitutionCheck` per principle and a `SpecDeltaEntry` per changed requirement. The gate reads the last report and passes only when every criterion is satisfied, every `expected_criteria` entry is present by exact text, every constitution principle is checked and respected, and, in delta mode, at least one delta is listed.

The gate trusts what the builder reports; pair it with `VerificationBeforeCompletion` when code must run the checks.

## A constitution

A constitution is a list of rules the whole project keeps. Pass a list, Markdown text, or a path to a Markdown file. Headings and blank lines are skipped, and each rule goes into the builder's instructions.

```python
from pathlib import Path

from pydantic_ai_factory_software.methodologies import SpecDriven

Path("CONSTITUTION.md").write_text(
    "# Constitution\n\n- Everything is in one file, index.html.\n- No network requests.\n"
)
method = SpecDriven(constitution=Path("CONSTITUTION.md"))
print([line for line in method.get_instructions().splitlines() if line.startswith("- ")])
#> ['- Everything is in one file, index.html.', '- No network requests.']
```

The builder must repeat each principle as written in its `ConstitutionCheck`; the match ignores only case and outer spaces.

## Delta mode

With `delta_mode=True`, each change to an existing specification must be listed as `ADDED`, `MODIFIED` or `REMOVED`. This sample calls the gate directly on recorded reports.

```python
from pydantic_ai_factory import Artifact, Evidence, Producer
from pydantic_ai_factory_software.methodologies import (
    SpecCoverageReport,
    SpecCriterionStatus,
    SpecDeltaEntry,
    SpecDriven,
)

method = SpecDriven(delta_mode=True)
made = Producer(station="build", run_id="example")
work = Artifact.create("Built index.html.", produced_by=made)
criterion = SpecCriterionStatus(criterion="AC1", satisfied=True, evidence="test_delete_button")

without = SpecCoverageReport(criteria=(criterion,))
verdict = method.judge(work, Evidence([Artifact.create(without, produced_by=made)]))
print(verdict.judgement, verdict.reasons)
#> failed ('delta_mode=True requires at least one ADDED/MODIFIED/REMOVED spec delta',)

delta = SpecDeltaEntry(operation="ADDED", requirement="Each task has a delete button.", rationale="Asked for in review.")
with_delta = SpecCoverageReport(criteria=(criterion,), deltas=(delta,))
verdict = method.judge(work, Evidence([Artifact.create(with_delta, produced_by=made)]))
print(verdict.judgement, verdict.reasons)
#> passed ('all 1 acceptance criterion(a) verified',)
```

## Settings

| Setting | Default | Means |
|---|---|---|
| `expected_criteria` | `()` | Criteria that must appear in the report, by exact text. |
| `constitution` | `None` | Project rules: a list, Markdown text, or a path to a Markdown file. |
| `delta_mode` | `False` | Whether the report must list spec deltas. |
| `skills_dir` | `None` | Folders of skills layered over the bundled `spec-driven` skill. |
| `id` | `"spec_driven"` | The capability's stable id. |

## Its skill

The bundled `spec-driven` skill tells the builder to follow the design's steps in order, stop on a clash between design and code, and run a check for every criterion. The builder loads it with `load_capability`. A skill named `spec-driven` in `skills_dir` replaces it, as for [every methodology](methodologies.md).

## Packs that use it

`spec_kit(constitution=..., delta_mode=...)` and `rigorous()` put it on the Build station. See [the software factory](software-factory.md#composable-methodology-packs). On the command line, `--methodology spec-kit` cannot set a constitution or delta mode; build the pack in Python for those.
