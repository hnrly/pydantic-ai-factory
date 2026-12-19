---
title: Code Simplification
description: Tidy recently changed code without changing what it does, and prove it by running the tests again.
---

# Code Simplification

Code Simplification is a short pass made once the code works. The agent tidies only the files the task changed, never changes what the code does, and runs the tests again to prove it. `CodeSimplification` lives in the experimental `pydantic-ai-factory-software` package.

```python
from pydantic_ai import Agent

from pydantic_ai_factory import MemoryStore, station
from pydantic_ai_factory_software.methodologies import CodeSimplification, CodeSimplificationReport

simplifier = Agent(
    "anthropic:claude-opus-5-5",
    name="simplifier",
    instructions="Simplify the files you changed for this task.",
    capabilities=[CodeSimplification()],
)

store = MemoryStore()
result = station(simplifier).run_sync("Tidy the to-do list changes in app.js.", store=store)
print(result.outcome, result.decision.reasons)
#> passed ('reviewed 1 file(s), applied 1 behaviour-preserving simplification(s)',)

report = store.get_sync(result.evidence[-1], CodeSimplificationReport).payload
print(report.verification_command, report.verification_passed)
#> npm test True
for change in report.changes:
    print(change.path, change.kind, change.after_summary)
    #> app.js flatten_nesting Early returns for a blank or duplicate task.
```

A real simplifier also needs tools to edit files and run tests, such as a [workspace](build-station.md).

Use it at the end of a build, once the tests pass and before review. Do not use it to refactor code the task did not touch.

## What the gate checks

The agent records a `CodeSimplificationReport` with the `record_simplification_report` tool: the files it reviewed, each `SimplificationChange`, and the test command it ran afterwards. The gate reads the last report and passes only when it reviewed at least one file, every change preserved behaviour, and, unless `require_verification=False`, the command passed and the report is not stale.

The gate trusts what the agent reports; pair it with `VerificationBeforeCompletion` when code must run the checks.

## Stale reports

An edit made after the report is not covered by it. When a tool whose name contains a word such as `write`, `edit`, `shell` or `exec` runs after a report, the methodology records a stale copy and sends the agent back. Run the tests first, then record the report.

```python
from pydantic_ai import Agent

from pydantic_ai_factory import MemoryStore, station
from pydantic_ai_factory_software.methodologies import CodeSimplification, CodeSimplificationReport

simplifier = Agent(
    "anthropic:claude-opus-5-5",
    name="late-editor",
    instructions="Simplify the files you changed for this task.",
    capabilities=[CodeSimplification()],
)


@simplifier.tool_plain
def edit_file(path: str, content: str) -> str:
    """Replace a file's content."""
    return f"Wrote {path}."


store = MemoryStore()
result = station(simplifier).run_sync("Tidy the to-do list changes in app.js.", store=store)
print(result.outcome)
#> passed
print([store.get_sync(ref, CodeSimplificationReport).payload.stale for ref in result.evidence])
#> [False, True, False]
```

The agent recorded a report, edited a file, was sent back, and recorded a fresh report.

## Settings

| Setting | Default | Means |
|---|---|---|
| `require_verification` | `True` | Whether the gate needs a passing, fresh verification run. |
| `max_retries` | 1 | How often it sends the agent back for a missing, stale or failed report. |
| `skills_dir` | `None` | Folders of skills layered over the bundled `code-simplification` skill. |
| `id` | `"code_simplification"` | The capability's stable id. |

## Its skill

The bundled `code-simplification` skill tells the agent to remove dead code, flatten nesting with early returns, fold away single-use helpers, and prefer clear code to clever code. The agent loads it with `load_capability`. A skill named `code-simplification` in `skills_dir` replaces it, as for [every methodology](methodologies.md).

## Packs that use it

`compound()` and `rigorous()` put it on the Build station. See [the software factory](software-factory.md#composable-methodology-packs), or pass `--methodology compound` or `--methodology rigorous` on the command line.
