---
title: Goals and signals
description: A goal is what a factory commits to. Signals are how work can arrive on its own.
---

# Goals and signals

A goal is what a factory commits to: an objective, how to tell it was met, and any constraints. Most of the time a string is enough, and becomes a goal's objective.

```python
from pydantic_ai import Agent

from pydantic_ai_factory import Factory, MemoryStore, Goal, station

designer = Agent("anthropic:claude-opus-5-5", name="designer", instructions="Write a short design.")
builder = Agent("anthropic:claude-opus-5-5", name="builder", instructions="Build what the design says.")
design = station(designer)
build = station(builder)

software = Factory("software", [design, build])
store = MemoryStore()

run = software.run_sync("A to-do list web page where I can add tasks and tick them off.", store=store)
print(run.outcome)
#> passed
print(store.get_sync(run.goal_ref, Goal).payload.objective)
#> A to-do list web page where I can add tasks and tick them off.
```

A string becomes a goal when the first station takes a `Goal` or a string. A station that takes a string, such as `station(designer)`, is given the goal as its prompt: the objective, then the success criteria and constraints, if there are any. `goal.as_prompt()` returns that text. A factory whose first station takes anything else runs its input with no goal.

Build one when you want to say more — with plain strings or structured `Criterion` records, constraints, out-of-scope boundaries, an owner, and a `scope_key`:

```python
from pydantic_ai_factory import Criterion, Goal

goal = Goal(
    "A to-do list web page where I can add tasks and tick them off.",
    criteria=(
        Criterion(
            id="persist-reload",
            description="Ticked tasks stay ticked after a reload.",
            check_type="deterministic",
            severity="hard",
        ),
        "Works without an internet connection.",
    ),
    constraints=("One HTML file, no server.",),
    out_of_scope=("User accounts or cloud sync.",),
    owner="luke",
    scope_key="todo-web",
)
print(goal.objective)
#> A to-do list web page where I can add tasks and tick them off.
```

Run it the same way, with `software.run_sync(goal, store=store)`. A goal is a frozen record with an `id`. The run keeps it as an artifact, named by `run.goal_ref`, and every artifact the run makes carries its id, so each output traces back to what it was for.

### Composing with Pydantic AI Harness `Goal`

When an agent station should verify its own progress before finishing, project the factory `Goal` into Pydantic AI Harness's native `Goal` capability with `goal.as_capability(verify=...)`:

```python
from pydantic_ai_harness import Goal as HarnessGoal

from pydantic_ai_factory import Goal

goal = Goal(
    "Fix the reload bug in the to-do page.",
    criteria=("All unit tests pass.",),
)
capability = goal.as_capability()
print(isinstance(capability, HarnessGoal))
#> True
```

Factory `Gate`s remain plain Python checks between stations, while `goal.as_capability(verify=...)` reuses Harness's durable in-agent verification loop. Human review answers at a `Checkpoint` (`approve`, `request_changes`, `reject`) are also recorded as structured `FeedbackUnit`s on `run.feedback_units`.

## Signals

Sometimes work arrives instead of being handed over: a bug report, a failing check, a message in a chat. A signal is that piece of data, and its type says what kind it is. A factory's intake reads signals and returns a goal, or declines with a reason.

```python
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel
from pydantic_ai import Agent

from pydantic_ai_factory import Declined, Factory, MemoryStore, Goal, Signal, station

designer = Agent("anthropic:claude-opus-5-5", name="designer", instructions="Write a short design.")
builder = Agent("anthropic:claude-opus-5-5", name="builder", instructions="Build what the design says.")
design = station(designer)
build = station(builder)


class BugReport(BaseModel):
    title: str


async def triage(signals: Sequence[Signal[Any]]) -> Goal | Declined:
    bugs = [s.payload for s in signals if isinstance(s.payload, BugReport)]
    if not bugs:
        return Declined("no bug report among the signals")
    return Goal(f"Fix the to-do list page: {bugs[0].title}")


software = Factory("software", [design, build], accept=triage)
store = MemoryStore()

report = Signal(BugReport(title="Ticked tasks come back after a reload"), source="github")
goal = software.intake_sync([report], store=store)
print(goal.objective)
#> Fix the to-do list page: Ticked tasks come back after a reload
print(len(goal.signals))
#> 1

run = software.run_sync(goal, store=store)
print(run.outcome)
#> passed
```

A signal's payload may be any value Pydantic can serialise. `source` says where it came from, and may be left out. `accept` may be an async function or a plain one.

Each signal is stored before intake decides, and the goal records which signals it came from in `goal.signals`. A `Declined` names them too. Intake does not start a run: you choose when to run the goal, as above. `intake` is the async form of `intake_sync`.

When a run of a goal made by intake ends, the factory emits an outcome signal, so a factory's results can become its next work. Its payload is an `Outcome`: the factory, the run, the goal, how the run ended and the ref of its output. The signal is stored, and `run.outcome_signal` names it. Read it back with `store.get_sync(run.outcome_signal, Signal[Outcome])`, and pass its payload to `intake` like any other signal.

A goal built by hand records no signals, and its runs emit nothing.
