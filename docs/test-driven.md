---
title: Test-Driven
description: Red, Green, Refactor, checked from the test runs the agent really made.
---

# Test-Driven

Test-driven development, popularised by Kent Beck, writes a failing test first, then the code that makes it pass, then tidies up: Red, Green, Refactor. This methodology watches the test commands the agent runs. Its gate passes only if a failing run came before a passing one.

It lives in the experimental `pydantic-ai-factory-software` package.

```python
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.capabilities import LocalWorkspace
from pydantic_ai_harness import Coder

from pydantic_ai_factory import MemoryStore, station
from pydantic_ai_factory_software.methodologies import TestDriven, TestDrivenReport


class Built(BaseModel):
    summary: str


builder = Agent(
    "anthropic:claude-opus-5-5",
    name="builder",
    output_type=Built,
    capabilities=[LocalWorkspace("."), Coder(), TestDriven()],
)

store = MemoryStore()
result = station(builder).run_sync("Add a function that adds a task, ignoring blank ones.", store=store)
print(result.outcome, result.decision.reasons)
#> passed ('observed Red -> Green sequence across 2 test run(s)',)

report = store.get_sync(result.evidence[-1], TestDrivenReport).payload
print([(run.command, run.exit_code) for run in report.runs], report.red_before_green)
#> [('python -m pytest -q', 2), ('python -m pytest -q', 0)] True
```

The builder wrote a test, ran it and saw it fail, wrote `tasks.py`, and ran it again to see it pass.

TestDriven checks its evidence when the output is validated, which Pydantic AI does only for structured output. Give the agent an `output_type`, as above.

## When to use it

Use it when an agent builds or fixes behaviour that a test can pin down.

Skip it for changes with no test to write, such as docs or config, or set `require_red_before_green=False` to ask only for a passing run.

## What it observes

It looks at every tool call with a `command` argument, such as Coder's `shell`. A command counts as a test run when it matches one of `test_command_patterns`, after wrappers such as `uv run` and `python -m` are stripped. The exit code is read from the tool's result.

```python
from pydantic_ai_factory_software.methodologies import DEFAULT_TEST_COMMAND_PATTERNS, TestDriven

print(DEFAULT_TEST_COMMAND_PATTERNS[:3])
#> ('\\bpytest\\b', '\\bunittest\\b', '\\bvitest\\b')

tdd = TestDriven(test_command_patterns=(*DEFAULT_TEST_COMMAND_PATTERNS, r"\bmake\s+test\b"))
```

The gate sees exit codes, not reasons. A test that fails because of a typo still counts as Red; the bundled skill tells the agent to check the reason.

## Evidence and gate

The methodology records a `TestDrivenReport`: the `runs`, each a `TestRunObservation` with its `command` and `exit_code`, and whether it `saw_red`, `saw_green` and saw `red_before_green`. If the order is missing at the final output, it sends the agent back with a `ModelRetry`, twice at most.

The gate reads the last report. By default it needs `red_before_green`. With `require_red_before_green=False`, it needs only a passing run.

## Settings

| Setting | Default | Means |
|---|---|---|
| `require_red_before_green` | `True` | Whether a failing test run must come before a passing one. |
| `test_command_patterns` | `DEFAULT_TEST_COMMAND_PATTERNS` | Regular expressions that pick out test commands. |
| `skills_dir` | `None` | Your own skills folder, layered over the bundled one. |

## Skills

The guidance ships as the `test-driven` [Agent Skill](https://agentskills.io/specification), with a `references/tdd-patterns.md` of good and bad tests. The agent loads them on demand through Pydantic AI Harness's `Skills`. A skill named `test-driven` in your `skills_dir` replaces the bundled one; others are added beside it.

## In the software factory

The [software factory's](software-factory.md#composable-methodology-packs) `superpowers()` and `rigorous()` packs put it on the Build station. See [Build station](build-station.md) and [Methodologies](methodologies.md).
