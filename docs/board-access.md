---
title: Board access control
description: Decide who may start and answer runs on a board, and take each person's name from your own sign-in.
---

# Board access control

A [board](board.md) records who starts, answers and restarts every run. By default anyone may do any of these. A station can name the people or roles who may answer it, and the board refuses everyone else.

## Naming who may answer

Give a station `approval=Checkpoint(approvers=...)`. The board then answers `403` to anyone who does not match:

```python
from fastapi.testclient import TestClient
from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import (
    Checkpoint,
    Factory,
    InProcessRuntime,
    MemoryStore,
    station,
)
from pydantic_ai_factory.serve import board_app


def build_factory(model: Model | str) -> Factory:
    drafter = Agent(model, name="drafter", instructions="Draft a short note.")
    return Factory("reports", [station(drafter, name="draft", approval=Checkpoint(approvers=("security",)))])


store = MemoryStore()
dispatcher = InProcessRuntime().as_dispatcher(build_factory(TestModel()), store=store, background=False)
app = board_app(build_factory, store, dispatcher)

with TestClient(app) as browser:
    started = browser.post("/api/runs", json={"goal": "Weekly brief"}, headers={"X-Factory-Name": "maintainer"}).json()
    run_id = started["run_id"]
    rev = browser.get(f"/api/runs/{run_id}").json()["revision"]
    denied = browser.post(
        f"/api/runs/{run_id}/answer",
        json={"kind": "approve", "revision": rev},
        headers={"X-Factory-Name": "maintainer", "X-Factory-Roles": "dev"},
    )
    print(denied.status_code)
    #> 403
    allowed = browser.post(
        f"/api/runs/{run_id}/answer",
        json={"kind": "approve", "revision": rev},
        headers={"X-Factory-Name": "carol", "X-Factory-Roles": "security"},
    )
    print(allowed.status_code)
    #> 202
```

The sample uses a [runtime-backed dispatcher](board-queue.md), so it needs no separate worker.

## Actors and roles

The board sees each caller as an `Actor(id, roles)`. By default it reads `id` from `X-Factory-Name` and `roles` from the comma-separated `X-Factory-Roles` header. Any client can send any headers, so these defaults are not a sign-in. Behind a real one, pass `actor_of=`.

An approver entry matches an actor when it equals the actor's id or one of its roles. Write `"user:<id>"` or `"role:<name>"` to say which you mean.

`board_app` enforces approvers with `CheckpointAuthorizer` unless you pass your own. Its options:

| Option | Effect |
|---|---|
| `allowed_starters` | Only matching actors may start or restart runs. Empty means anyone. |
| `admin_roles` | Actors with any of these roles may do anything. |
| `allow_open` | Whether anyone may answer a station that names no approvers. `True` by default. |

To change the policy, pass `authorizer=` an object with an `authorize(actor, action, run, *, approvers)` method, where `action` is `"start"`, `"answer"` or `"restart"`. It may return a bool or an awaitable bool.

`actor_of=` takes the request and returns an `Actor`, or `None` to refuse it with `400`. Read the actor from your own auth middleware there.

## Who is answering

By default the board's first screen asks for a name. The browser keeps it and sends it in `X-Factory-Name`. It is a name, not a sign-in: anyone can type any name, and the board says so. A request with no name gets `400`, "Type your name first".

To use a real sign-in, pass `who=`. It takes the request and returns the person's name, or `None` to refuse:

```python
from fastapi import Request
from fastapi.testclient import TestClient
from pydantic_ai import Agent
from pydantic_ai.models import Model

from pydantic_ai_factory import Factory, SQLiteStore, station
from pydantic_ai_factory.serve import SQLiteDispatcher, board_app


def build_factory(model: Model | str) -> Factory:
    drafter = Agent(model, name="drafter", instructions="Draft the report the goal asks for.")
    return Factory("reports", [station(drafter, name="draft", approval=True)])


def signed_in(request: Request) -> str | None:
    return request.headers.get("X-Forwarded-User")  # set by the sign-in proxy in front


app = board_app(build_factory, SQLiteStore("factory.db"), SQLiteDispatcher("factory.db"), who=signed_in)
goal = {"goal": "A weekly report on the support queue."}

with TestClient(app) as browser:
    print(browser.post("/api/runs", json=goal).status_code)
    #> 400
    print(browser.post("/api/runs", json=goal, headers={"X-Forwarded-User": "reviewer"}).status_code)
    #> 202
```

`who=` gives a name only. Use `actor_of=` when you also need roles.
