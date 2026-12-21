---
title: Holdout Verification
description: Hidden checks the agent never sees run on its finished output, in plain code.
---

# Holdout Verification

Holdout Verification checks an agent's output against scenarios the agent never sees. Each scenario is a plain function, run after the agent submits. Because the agent cannot read the scenarios, it cannot tune its work to pass them one by one.

```python
from pydantic_ai import Agent

from pydantic_ai_factory import MemoryStore, station
from pydantic_ai_factory.methodologies import HoldoutReport, HoldoutScenario, HoldoutVerification

checks = HoldoutVerification(
    scenarios=(
        HoldoutScenario(
            name="gives_both_figures",
            check=lambda summary, _ctx: "40" in summary and "31" in summary,
            public_hint="Give the figures, not just the trend.",
        ),
        HoldoutScenario(name="one_sentence", check=lambda summary, _ctx: summary.count(".") == 1),
    ),
    max_model_retries=1,
)
writer = Agent(
    "anthropic:claude-opus-5-5",
    name="writer",
    instructions="Summarise the week in one sentence.",
    capabilities=[checks],
)

store = MemoryStore()
goal = "Support tickets: 40 last week, 31 this week."
result = station(writer).run_sync(goal, store=store)
print(result.outcome, result.decision.reasons)
#> passed ('2/2 holdout scenario(s) passed',)

for ref in result.evidence:
    report = store.get_sync(ref, HoldoutReport).payload
    print(report.round_number, [(item.name, item.passed) for item in report.results])
    #> 1 [('gives_both_figures', False), ('one_sentence', True)]
    #> 2 [('gives_both_figures', True), ('one_sentence', True)]
```

The first summary left out the figures. The writer was told only that one hidden scenario failed, plus that scenario's `public_hint`, never its name or how it checks. Its second summary passed.

Use it when the result can be checked in plain code and the agent should not see the checks. When the check needs judgement, use [Compartmentalized Review](compartmentalized-review.md).

## Scenarios

A `check` takes the output and the run context, and returns a `bool` or a `HoldoutScenarioOutcome` with `passed` and an audit `detail`. It may be async. A check that raises fails. `name`, `description` and `detail` stay in the record; only `public_hint` ever reaches the agent.

## Flaky scenarios

With `scenario_retries`, a failing scenario runs again. One that passes only on a retry is marked `flaky`, and by default the gate fails on it. `run_scenarios` runs your scenarios outside an agent, to test them:

```python
import asyncio

from pydantic_ai_factory.methodologies import HoldoutScenario, HoldoutVerification

calls = []


def passes_second_time(_output, _ctx):
    calls.append(1)
    return len(calls) > 1


checks = HoldoutVerification(
    scenarios=(HoldoutScenario(name="unsteady", check=passes_second_time),),
    scenario_retries=1,
)
report = asyncio.run(checks.run_scenarios("any output"))
print([(item.name, item.passed, item.attempts, item.flaky) for item in report.results])
#> [('unsteady', True, 2, True)]
```

## Evidence and gate

Each check records a `HoldoutReport` with one result per scenario: `passed`, `attempts`, `flaky`, `detail` and `duration_ms`. The gate reads the last report. It fails if any scenario failed, if any was flaky and `fail_on_flaky` is on, or if none ran and `require_scenarios` is on.

## Settings

| Setting | Default | Means |
|---|---|---|
| `scenarios` | `()` | The hidden `HoldoutScenario`s. |
| `scenario_retries` | 0 | Extra runs for a failing scenario, to find flaky ones. |
| `fail_on_flaky` | `True` | Whether a flaky scenario fails the gate. |
| `require_scenarios` | `False` | Whether the gate fails when no scenario ran. |
| `max_model_retries` | 0 | How many times the agent is asked to try again after a failure. |
| `skills_dir` | `None` | A folder of skills layered over the bundled one. |
| `id` | `"holdout_verification"` | The capability's stable id. |

## Skills

The agent is offered the bundled `holdout-verification` skill, and loads it when it needs it. It says hidden scenarios will check the work, and asks the agent to meet the whole request, including empty, boundary and malformed inputs. Its reference, `references/holdout-edge-cases.md`, is read with `read_skill_file`.

Pass `skills_dir=` to layer your own skills on top. A skill there with the same name replaces the bundled one; others are offered beside it.

```python
from pathlib import Path
from tempfile import mkdtemp

from pydantic_ai_factory.methodologies import HoldoutVerification

ours = Path(mkdtemp())
(ours / "house-style").mkdir()
(ours / "house-style" / "SKILL.md").write_text(
    "---\nname: house-style\ndescription: How we write summaries.\n---\n\nGive every figure.\n"
)
checks = HoldoutVerification(skills_dir=ours)
```

## In the software factory

The [software factory](software-factory.md) runs hidden scenarios in its [Quality station](quality-station.md) when you pass `holdout=` to `rigorous()`, `quality_station()` or `SoftwareFactory()`. No other pack adds them.
