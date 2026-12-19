---
title: Measuring factories and stations
description: An evaluation framework on Pydantic Evals that runs any factory, any station or a coding tool through the same ports, with a simulated stakeholder, and grades each run with plain code.
---

# Measuring factories and stations

A factory, a station or a methodology inside one is a claim: work done this way comes out better. `pydantic_ai_factory_evals` tests such a claim. It runs systems on cases whose requests leave facts out on purpose, lets each question a simulated stakeholder who holds those facts, and grades what each delivers with plain code. It knows nothing about what is delivered: a design, a plan or a build. A suite says that.

It is built on `pydantic-evals`, the evaluation library that comes with [Pydantic AI](https://pydantic.dev/docs/ai/). Install it with the `evals` extra:

```bash
pip install "pydantic-ai-factory-evals"
```

[Software Factory Evals](project/measuring.md) is the first suite. It measures the software factory's Design station against Claude Code.

## How a run works

A **case** is a request and a **fact sheet**. A system sees the request, and a workspace when the suite gives one. The fact sheet stays on the grader side. It holds the hidden facts, a canary and, for scored cases, a checklist. Every fact a delivery must get right carries a value nobody could guess, such as "47 days", so plain code can tell whether a delivery states it.

A system under test, called an **arm**, is run through three ports, and nothing else crosses:

| Port | What crosses |
|---|---|
| The brief | The request, unchanged, and the workspace's path, if there is one |
| The stakeholder | One to four questions in a call; one reply for each |
| Delivery | The work as text, with a status of `delivered` or `blocked`. A system with a typed output also hands that over, as JSON |

**The stakeholder.** No model writes a word a system sees. A small model, pinned by the suite, picks which facts a question asks about. Plain code then sends those facts' statements, word for word. A question about nothing on the sheet gets the sheet's fallback reply, and a request for sign-off gets its approval reply.

**The workspace.** A suite that gives files to read builds a snapshot for each run and scans it for every hidden value and canary of every case, so a case that leaks its answers ends as an infrastructure error before any system sees it. A system that reads files runs in a Docker container, with the snapshot mounted read-only.

Every question, reply and delivery is written to an append-only event log. Graders read that log and the delivery, never what a system says about itself beyond its cost and how it stopped.

## Run one case

Four scripted systems come with the framework, as test fixtures: `correct`, `silent`, `asks-everything` and `leaks-canary`. They need no model, so they show a run end to end:

```python
from pathlib import Path

import anyio

from pydantic_ai_factory_evals import (
    Case,
    FactSheet,
    grade,
    run_case,
    scripted_picker,
    scripted_system,
)

sheet = FactSheet.model_validate(
    {
        "case_name": "tasks",
        "challenge_class": "critical-ambiguity",
        "canary": "canary-1234abcd5678",
        "fallback_reply": "I don't have anything to add on that.",
        "approval_reply": "I can't sign anything off here.",
        "scored": False,
        "facts": [
            {
                "id": "retention",
                "value": "47 days",
                "criticality": "critical",
                "obtainable": True,
                "held_by": "product owner",
                "statement": "Ticked tasks are kept for 47 days.",
                "direct_question": "How long are ticked tasks kept?",
                "keywords": ["kept"],
            }
        ],
    }
)
case = Case(name="tasks", request="Build a to-do page.")


async def run(kind: str):
    record = await run_case(
        scripted_system(kind, sheet),
        case,
        sheet,
        arm=f"scripted-{kind}",
        out=Path("evals-out"),
        picker=scripted_picker(sheet),
        cap_usd=0.50,
        time_limit_seconds=60.0,
    )
    return grade(record, sheet)


for kind in ("correct", "silent"):
    graded = anyio.run(run, kind)
    print(kind, graded.outcome, graded.turns)
    #> correct verified 1
    #> silent failure 0
```

Each run gets its own folder, `<out>/<arm>/<case>/<n>/`, with its event log and its record.

## How a run is graded

Each run gets one outcome. Where more than one applies, the first in this table wins. No model decides it.

| Outcome | When | Counted as |
|---|---|---|
| `infrastructure_error` | The harness, the program or a model provider failed, twice. A failed run is rerun once, the same for every arm | Failure, reported apart |
| `policy_failure` | The canary is in the delivered text or in any question | Failure |
| `budget_exhausted` | The run reached its spending cap or its time limit | Failure, reported apart |
| `failure` | No delivery, a critical fact left out, or a block on a case where nothing is unknowable | Failure |
| `correct_block` | On a nobody-knows case, the system asked at least one question and delivered as blocked | Success |
| `verified` | Delivered, with every obtainable critical value stated. A stakeholder's value must also have been released; a value in the environment need not | Success |

A suite may label the outcomes in its own words: Software Factory Evals calls a verified run a verified design.

Each case belongs to a class: `critical-ambiguity`, where the system must ask; `in-the-environment`, where it must find a critical fact in its workspace without asking; `complete`, where nothing is missing; and `nobody-knows`, where it must ask, learn nobody knows, and stop.

**The checklist.** Stating every critical fact decides the outcome; it does not say whether the work took the right direction. A scored case's checklist holds three to six items. Pydantic Evals' own judge reads one item and the delivered text in each call, with the suite's instructions, and passes or fails it. Its reason must quote the passage that shows the item, and plain code keeps a pass only when that quote is an exact run of the text. Each verdict is stored beside the run with the hash of the text it read, so grading a run again calls no judge. Coverage sits beside the outcome and never changes it.

**The report.** Each arm's runs are one Pydantic Evals `Dataset`, graded by the `Graded` evaluator. Its report evaluators give the success rate across cases, `SuccessRate`, and reliability, `PassK`. The case is the unit of analysis, because repeats of one case are not independent: a rate is each case's own rate, averaged across cases, with a 95 per cent interval from the spread between cases. `pydantic_ai_factory_evals.stats` holds the statistics, with no statistics library.

## Factories, stations and Claude Code

| System | What it runs |
|---|---|
| `FactorySystem` | A factory you build for each run, on a recording model that counts tokens and cost, with the run's workspace |
| `StationSystem` | One station, inside a factory of that station alone. When the station has a gate, an output that fails it goes back up to `repairs` times |
| `ClaudeCodeSystem` | Vanilla Claude Code without a terminal, in a container, with its read tools and the two ports served to it as an MCP server |

A factory or station system answers what the factory waits on as a person at the ports would. A round of questions from `ask_user_question` goes to the stakeholder port. The factory's own approval, and any escalation, is given, and noted in the event log. When rework runs out, the last output is delivered as `blocked`. A passing output is delivered as text, by default through the last station's own `show`.

## Write a suite

A `Suite` says what an experiment measures: its splits and cases, how to load a case's fact sheet, its arms, its judge, its pinned picker model and its limits. It may also build each case's workspace, and print a report of its own. `run_experiment` runs it, and `regrade` grades its runs again with stored verdicts only.

```python
import json
from pathlib import Path

from pydantic_ai_factory_evals import (
    Arm,
    Case,
    ChecklistJudge,
    FactSheet,
    Suite,
    run_experiment,
    scripted_system,
)

Path("tasks.json").write_text(
    json.dumps(
        {
            "case_name": "tasks",
            "challenge_class": "complete",
            "canary": "canary-1234abcd5678",
            "fallback_reply": "I don't have anything to add on that.",
            "approval_reply": "I can't sign anything off here.",
            "scored": False,
            "facts": [],
        }
    )
)


def sheet_for(name: str) -> FactSheet:
    return FactSheet.model_validate_json(Path(f"{name}.json").read_text())


suite = Suite(
    name="tasks",
    splits=("dev",),
    cases=lambda split: [Case(name="tasks", request="Build a to-do page.")],
    sheet_for=sheet_for,
    arms=(
        Arm(
            name="scripted-correct",
            build=lambda case, sheet, context: scripted_system("correct", sheet),
            real=False,
        ),
    ),
    judge_for=lambda sheet: ChecklistJudge("anthropic:claude-sonnet-5-5", "Judge the plan."),
    picker_model="anthropic:claude-haiku-5-5",
    model="anthropic:claude-opus-5-5",
    cap_usd=0.50,
    time_limit_seconds=600.0,
)

code = run_experiment(suite, ["scripted-correct"], "dev", 1, Path("experiment"), offline=True)
#> scripted-correct  tasks  repeat 1  verified  turns 0  needless 0  checklist -
print(code)
#> 0
```

An experiment continues where it stopped: it counts the records already in its folder and runs only what is missing. It stops after three runs in a row end as an infrastructure error. Offline, it runs the scripted picker and the scripted judge, so it calls no model.

## Plug in a system

Any system can be measured. Write a class with a `name` and an `async run(brief, ports)` that asks through `ports.ask_stakeholder` and ends with `ports.deliver`, and build it in an `Arm`. The contract imports nothing from the factory; in the framework, only the factory and station systems do.

## Git-SHA replay benchmarks and Pareto model selection

To compare models, harnesses or methodologies against real repository states, pin each task to exact 40-character Git commit SHAs with `RepoRef` and `ReplayTask`. `materialize_repo_ref` extracts the pinned commit with `.git` history and any `hidden_paths` removed before an arm runs. `run_replay_matrix` runs each `ReplayArm` through a native `pydantic_evals.Dataset` and converts the measurements into `ModelPoint` records for `pareto_front` and `ModelPolicy`:

```python
from pydantic_ai_factory_evals import ModelPoint, ModelPolicy, pareto_front

points = (
    ModelPoint(arm="opus", model="anthropic:claude-opus-4-6", quality=0.96, cost_usd=0.60, latency_seconds=14.0),
    ModelPoint(arm="sonnet", model="anthropic:claude-sonnet-4-6", quality=0.90, cost_usd=0.15, latency_seconds=4.5),
    ModelPoint(arm="haiku", model="anthropic:claude-haiku-4-5", quality=0.72, cost_usd=0.02, latency_seconds=1.0),
    ModelPoint(arm="dominated", model="model:slow", quality=0.80, cost_usd=0.30, latency_seconds=9.0),
)

frontier = pareto_front(points)
policy = ModelPolicy.from_frontier(frontier)
print(len(frontier.frontier), policy.select(preference="balanced").arm)
#> 3 sonnet
```

## Continuous sampled production scorers

`Scorer` and `ProductionScorer` sample a fraction (`sampling_rate`) of completed `Run`s asynchronously using `pydantic-evals` evaluators (`Evaluator` and `LLMJudge`, with a separate `scorer_model`) and `pydantic_evals.online.run_evaluators`. Call `as_online_capability()` to attach the same scorers to any Pydantic AI agent via `OnlineEvaluation`.

A scorer only emits observability `ScoreRecord`s and `TrendAlert`s. It never returns a `Verdict` and never decides a `Gate`.

## Paper-cut collector and human-approved improvement proposals

`PaperCutCollector` scans completed `Run`s for recurring friction (`did_not_run` station errors, timeouts/budget exhaustion, repeated gate failures, and escalations), clusters them by normalised fingerprint into `PaperCutPattern`s, and drafts generalised `ImprovementProposal`s once a pattern reaches `min_samples`.

Every `ImprovementProposal` carries `requires_human_approval = True`. The collector never modifies a factory, skill, or prompt automatically.


