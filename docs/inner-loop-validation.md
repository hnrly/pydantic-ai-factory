---
title: Inner-Loop Validation
description: Run the project's fast checks on the agent's output, and send failures back for it to fix.
---

# Inner-Loop Validation

Inner-Loop Validation runs a project's fast checks, such as its formatter, linter and tests, each time the agent says it is done. If a check fails, its output goes back to the agent to fix, a few times at most. The gate passes only when every check passed on the last attempt.

It lives in the experimental `pydantic-ai-factory-software` package.

```python
from pathlib import Path

from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.capabilities import LocalWorkspace
from pydantic_ai_harness import Coder

from pydantic_ai_factory import MemoryStore, station
from pydantic_ai_factory_software import ValidationReport
from pydantic_ai_factory_software.methodologies import InnerLoopValidation

Path(".factory").mkdir()
Path(".factory/validation.yaml").write_text(
    "checks:\n  - name: tests\n    command: python -m pytest -q\n"
)
Path("test_tasks.py").write_text(
    "from tasks import add\n\n\ndef test_a_blank_task_is_not_added():\n    assert add([], '  ') == []\n"
)


class Built(BaseModel):
    summary: str


builder = Agent(
    "anthropic:claude-opus-5-5",
    name="builder",
    output_type=Built,
    instructions="Write tasks.py with add(tasks, text).",
    capabilities=[LocalWorkspace("."), Coder(), InnerLoopValidation()],
)

store = MemoryStore()
result = station(builder).run_sync("Add a task, ignoring blank ones.", store=store)
print(result.outcome, result.decision.reasons)
#> passed ('all 1 inner-loop validation check(s) passed in 2 attempt(s)',)
for ref in result.evidence:
    report = store.get_sync(ref, ValidationReport).payload
    print(report.attempts, [(check.name, check.exit_code) for check in report.checks])
    #> 1 [('tests', 1)]
    #> 2 [('tests', 0)]
```

The builder's first `tasks.py` added blank tasks, so the test failed. The methodology sent the failure back with a `ModelRetry`, the builder fixed the file, and the second attempt passed.

The checks run when the output is validated, which Pydantic AI does only for structured output. Give the agent an `output_type`, as above; with plain text output nothing is recorded and the station does not run.

## When to use it

Use it on any agent that changes code in a workspace, with checks fast enough to run on every attempt.

Skip it for slow suites, and for agents with no workspace.

## The config file

With no `checks=`, the methodology reads `.factory/validation.yaml`, or `.factory/validation.yml`, from the run's workspace. These paths are `VALIDATION_CONFIG_PATHS`. A check is a mapping, or a bare command that is named `check-1`, `check-2` and so on.

```python
from pydantic_ai_factory_software.methodologies import ValidationCheck, parse_validation_yaml

config = parse_validation_yaml(
    "max_retries: 2\n"
    "checks:\n"
    "  - name: lint\n"
    "    command: ruff check .\n"
    "    timeout_seconds: 30\n"
    "  - pytest -q\n"
)
print(config.max_retries, [(check.name, check.command) for check in config.checks])
#> 2 [('lint', 'ruff check .'), ('check-2', 'pytest -q')]

print(ValidationCheck(name="types", command="pyright", working_dir="src"))
#> name='types' command='pyright' timeout_seconds=120.0 working_dir='src'
```

`discover_validation_config(root)` does the same for a folder on disk, and returns `None` when there is no file. A file's `max_retries` wins over the constructor's.

## Evidence and gate

Each attempt records a `ValidationReport`: one `CheckResult` per check, with its exit code and the tail of its output, and the attempt number. The gate reads the last report and fails if any check failed.

With no checks configured, or no workspace, the report is empty and the gate passes.

## Settings

| Setting | Default | Means |
|---|---|---|
| `checks` | `()` | The checks to run. Empty means read the config file. |
| `max_retries` | 3 | How many times a failure goes back to the agent, when `checks` is given. |
| `skills_dir` | `None` | Your own skills folder, layered over the bundled one. |

## Skills

The guidance ships as the `inner-loop-validation` [Agent Skill](https://agentskills.io/specification), with a `references/validation-loop.md` on config and triage order. The agent loads them on demand through Pydantic AI Harness's `Skills`. A skill named `inner-loop-validation` in your `skills_dir` replaces the bundled one; others are added beside it.

## In the software factory

Every [software factory](software-factory.md#composable-methodology-packs) pack that builds code puts it on the Build station: the default, `superpowers()`, `spec_kit()`, `bug_fix()` and `rigorous()`. `SoftwareFactory(checks=[(name, command), ...])` fills an `InnerLoopValidation` that has no checks. See [Build station](build-station.md) and [Methodologies](methodologies.md).
