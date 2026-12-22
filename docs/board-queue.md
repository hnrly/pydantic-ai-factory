---
title: Your own queue
description: Serve a board on a runtime-backed dispatcher with no separate worker, or on a queue of your own.
---

# Your own queue

A [board](board.md) never runs the factory itself. It queues starts and answers on a dispatcher, and something else does the work. `SQLiteDispatcher` with `work` is one choice; this page covers the others.

## A runtime-backed dispatcher

Any `FactoryRuntime`, such as `InProcessRuntime`, `DBOSRuntime` or `TemporalRuntime`, can act as the dispatcher. Call `runtime.as_dispatcher(factory, store=store)`, or `runtime_dispatcher(runtime, factory, store=store)`. The runtime then does the work, with no separate worker:

```python
from fastapi.testclient import TestClient
from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import Factory, InProcessRuntime, MemoryStore, station
from pydantic_ai_factory.serve import board_app


def build_factory(model: Model | str) -> Factory:
    drafter = Agent(model, name="drafter", instructions="Draft a short note.")
    return Factory("reports", [station(drafter, name="draft", approval=True)])


store = MemoryStore()
dispatcher = InProcessRuntime().as_dispatcher(build_factory(TestModel()), store=store, background=False)
app = board_app(build_factory, store, dispatcher)

with TestClient(app) as browser:
    goal = {"goal": "A weekly report on the support queue."}
    run_id = browser.post("/api/runs", json=goal, headers={"X-Factory-Name": "Reviewer"}).json()["run_id"]
    card = browser.get(f"/api/runs/{run_id}").json()
    print(card["station"], card["state"])
    #> draft waiting
```

Every `as_dispatcher` takes `deps=`, `on_step=` and `budget=`, passed to every run. The `InProcessRuntime` dispatcher returns each job at once and does the work in a background `asyncio` task. `background=False` does the work before returning, as here.

The factory you give the dispatcher is the one that runs, so build it with your real model. The sample uses `TestModel` only so that it calls no model. [Runtimes](runtime.md) compares the runtimes.

## A dispatcher of your own

`board_app` takes any object that follows the `Dispatcher` protocol:

| Method | Does |
|---|---|
| `start(goal, *, by, restart_of=None)` | Queues a new run of `goal`, and chooses its run id now. With `restart_of`, starts that old run again, or raises `AlreadyRestarted`. |
| `answer(answer)` | Queues an answer for the run it names. |
| `job(job_id)` | Reads one job, or raises `JobNotFound`. |
| `list_jobs(...)` | Lists jobs, newest change first, filtered by kind, state, time, run and restart. |

All four are async.

So a queue that spans machines can serve the same board unchanged. But `work` drives only `SQLiteDispatcher`. A dispatcher of your own needs a worker of your own, which claims its jobs and runs or resumes the factory.

[Decisions](project/decisions.md#the-core-defines-a-dispatcher-and-serve-ships-one-simple-queue) says why the core defines this seam and ships one simple queue.
