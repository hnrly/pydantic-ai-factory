---
title: Systematic Debugging
description: Find the root cause of a bug before fixing it, and lock the fix in with a regression test.
---

# Systematic Debugging

Systematic Debugging means no fix until the cause is known. The debugger reproduces the failure, tests one guess at a time, confirms the root cause, then writes a regression test and the smallest fix. `SystematicDebugging` lives in the experimental `pydantic-ai-factory-software` package.

```python
from pydantic_ai import Agent

from pydantic_ai_factory import MemoryStore, station
from pydantic_ai_factory_software.methodologies import DebuggingReport, SystematicDebugging

debugger = Agent(
    "anthropic:claude-opus-5-5",
    name="debugger",
    instructions="Fix the bug.",
    capabilities=[SystematicDebugging()],
)

store = MemoryStore()
bug = "People whose email has a capital letter cannot refresh their login."
result = station(debugger).run_sync(bug, store=store)
print(result.outcome, result.decision.reasons)
#> passed ('root cause confirmed across 2 hypothesis(es) with regression test',)

report = store.get_sync(result.evidence[-1], DebuggingReport).payload
print(report.root_cause)
#> The lookup key was not lowercased, but the stored key was.
for hypothesis in report.hypotheses:
    print(hypothesis.confirmed, hypothesis.hypothesis)
    #> False The token has expired because of clock skew.
    #> True The lookup key and the stored key differ in case.
```

The debugger's first answer was a bare patch, so the methodology sent it back for a report. A real debugger also needs tools to read code and run tests, such as a [workspace](build-station.md).

Use it for a bug, a failing test or a regression. To build a new feature from a design, use [Spec-Driven](spec-driven.md) instead.

## What the gate checks

The debugger records a `DebuggingReport` with the `record_debugging_report` tool: how to reproduce the bug, each `DebuggingHypothesis` tested, the root cause, the regression test and the fix. The gate reads the last report and passes only when it has a reproduction, a root cause, a confirmed hypothesis, a regression test (unless `require_regression_test=False`), and no escalation.

The gate trusts what the debugger reports; pair it with `InnerLoopValidation` or `VerificationBeforeCompletion` when code must run the tests.

## Escalation

When `max_failed_hypotheses` guesses fail before any is confirmed, the tool flags `escalate_architecture` and the gate fails. The run stops for a person to rethink the design, not for a fourth patch.

```python
from pydantic_ai import Agent

from pydantic_ai_factory import MemoryStore, station
from pydantic_ai_factory_software.methodologies import DebuggingReport, SystematicDebugging

debugger = Agent(
    "anthropic:claude-opus-5-5",
    name="stuck-debugger",
    instructions="Fix the bug.",
    capabilities=[SystematicDebugging(max_failed_hypotheses=3)],
)

store = MemoryStore()
result = station(debugger).run_sync("Saving a task sometimes loses it.", store=store)
print(result.outcome, result.decision.reasons)
#> failed ('debugging hit architectural escalation after 3 failed hypothesis(es)',)
print(store.get_sync(result.evidence[-1], DebuggingReport).payload.escalate_architecture)
#> True
```

## Settings

| Setting | Default | Means |
|---|---|---|
| `require_regression_test` | `True` | Whether the gate needs a named regression test. |
| `max_failed_hypotheses` | 3 | Failed guesses that trigger escalation. At least 1. |
| `max_retries` | 1 | How often it sends the debugger back for a missing report or test. |
| `skills_dir` | `None` | Folders of skills layered over the bundled `systematic-debugging` skill. |
| `id` | `"systematic_debugging"` | The capability's stable id. |

## Its skill

The bundled `systematic-debugging` skill sets out four phases: find the root cause, compare with a working path, test one hypothesis at a time, then write a failing test and the smallest fix. The debugger loads it with `load_capability`. A skill named `systematic-debugging` in `skills_dir` replaces it, as for [every methodology](methodologies.md).

## Packs that use it

`superpowers()` and `bug_fix()` put it on the Build station. See [the software factory](software-factory.md#composable-methodology-packs), or pass `--methodology superpowers` or `--methodology bug-fix` on the command line.
