---
title: Fresh Context Loop
description: Long work is split into short runs. Each starts with an empty conversation and a written handoff from the last.
---

# Fresh Context Loop

A Fresh Context Loop splits long work into iterations. Each starts with an empty conversation and gets only the goal and the handoff note the last iteration wrote. A long conversation gathers dead ends and drifts; a fresh start with a written note does not.

```python
import asyncio

from pydantic_ai import Agent

from pydantic_ai_factory.methodologies import FreshContextLoop

loop = FreshContextLoop(max_iterations=3)
writer = Agent("anthropic:claude-opus-5-5", name="writer", capabilities=[loop])

output, report = asyncio.run(loop.run_loop(writer, "Write parts 1 and 2."))
print(output, report.completed)
#> Parts 1 and 2. True
for iteration in report.iterations:
    print(iteration.iteration, iteration.handoff.summary, iteration.handoff.remaining)
    #> 1 Wrote part 1. ('Part 2',)
    #> 2 Wrote part 2. ()
```

Each iteration ended by calling the `record_handoff` tool with a `HandoffNote`: a `summary`, the `completed` and `remaining` items, a `next_focus`, and `complete`. The second iteration started from the first one's note, finished, and set `complete=True`, so the loop stopped.

Pass `done_when=` a function of the output, sync or async, to decide in code when the work is done. The agent need not have the methodology attached: `run_loop` adds the tool and skill for each run.

## When to use it

Use it for long, many-step work where the real state lives somewhere durable, such as files: repair loops, or a document written a section at a time.

Skip it when one run can finish the work, or when the agent must remember the detail of earlier turns.

## In a station

Attached to an agent in a [station](stations.md), the methodology makes each run end with a handoff note. One station run is one iteration.

```python
from pydantic_ai import Agent

from pydantic_ai_factory import MemoryStore, station
from pydantic_ai_factory.methodologies import FreshContextLoop

worker = Agent(
    "anthropic:claude-opus-5-5",
    name="worker",
    capabilities=[FreshContextLoop(require_complete=True)],
)

result = station(worker).run_sync("Write the add and tick functions.", store=MemoryStore())
print(result.outcome, result.decision.reasons)
#> passed ('fresh-context loop ran 1 iteration(s) (completed=True)',)
```

## Evidence and gate

The evidence is a `FreshContextLoopReport`: the `iterations`, whether the loop `completed`, and `max_iterations`. In a station it is recorded when the note is written and at the final output. A final output with no note is sent back with a `ModelRetry`, up to `max_retries` times.

The gate fails when no report was recorded, when `require_handoff` is on and there is no note, or when `require_complete` is on and the work is not complete.

`run_loop` returns its report but does not store it. Store it yourself, or pass it to `loop.judge` in an `Evidence`.

## Settings

| Setting | Default | Means |
|---|---|---|
| `max_iterations` | 5 | The most iterations `run_loop` runs. |
| `require_handoff` | `True` | Whether each run must call `record_handoff`. |
| `require_complete` | `False` | Whether the gate needs the work to be complete. |
| `max_retries` | 1 | How many times to ask again for a missing note. |
| `skills_dir` | `None` | Your own skills, layered over the bundled one. |

## Skills

The guidance ships as the `fresh-context-loop` [Agent Skill](https://agentskills.io/specification), with a `references/handoff-format.md` of weak and strong notes. The agent loads them on demand through Pydantic AI Harness's `Skills`.

Pass `skills_dir=` a folder of skills, or a list of folders. A skill there named `fresh-context-loop` replaces the bundled one; others are added beside it. [Compound Learning](compound-learning.md#skills) shows an example.

## In the software factory

No [software factory](software-factory.md#composable-methodology-packs) pack uses it. Add it to a station with `methods=`, or call `run_loop` yourself. See [Methodologies](methodologies.md) for the others.
