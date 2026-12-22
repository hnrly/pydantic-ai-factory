---
title: Stores
description: A store keeps everything a factory makes, and every run, so work can be resumed anywhere.
---

# Stores

A store keeps the artifacts a factory makes and the runs that made them. Nothing lives in the factory, so a run started in one process can be answered in another, days later.

| Store | Keeps things | Use it for |
|---|---|---|
| `MemoryStore()` | In memory | Tests and scripts. |
| `LocalStore(folder)` | As files in a folder | Real work on one machine, or shared disk. |
| `SQLiteStore(path)` | In one SQLite file | A service on one machine, such as a web app and its worker. |
| `PostgresStore` (`[postgres]`) | In PostgreSQL (`JSONB` + indexes) | Multi-worker production deployments, with optional `ObjectArtifactStore`. |
| `ObjectArtifactStore` (`[s3]`) | In S3 / R2 / GCS via Harness `MediaStore` | Offloading large artifacts to object storage. |

## Artifacts

An artifact is what a station handed on: a design, a review, an agent's conversation. It never changes, and it is named by a digest of its content, so a person approves one exact design. Each artifact names its inputs and the station, run and methodologies that made it, so any output traces back to its goal.

```python
from pydantic_ai import Agent

from pydantic_ai_factory import Factory, MemoryStore, station

designer = Agent("anthropic:claude-opus-5-5", name="designer", instructions="Write a short design.")
software = Factory("software", [station(designer)])
store = MemoryStore()
run = software.run_sync("A to-do list web page where I can add tasks and tick them off.", store=store)

step = run.steps[0]
design = store.get_sync(step.output_ref, str)
print(design.produced_by.station, design.inputs == (run.input_ref,))
#> designer True
```

## Runs

`run` and `resume` save the run after every step. Load it again by id:

```python
from pydantic_ai import Agent

from pydantic_ai_factory import Factory, MemoryStore, station

designer = Agent("anthropic:claude-opus-5-5", name="designer", instructions="Write a short design.")
software = Factory("software", [station(designer, approval=True)])
store = MemoryStore()
run_id = software.run_sync("A to-do list web page.", store=store).run_id

run = store.get_run_sync(run_id)
done = software.resume_sync(run.approve(by="reviewer"), store=store)
print(done.outcome)
#> passed
```

A run read from a store holds its payloads as plain JSON. Read one with its type: `store.get_sync(run.output_ref, str)`.

Each save is a compare-and-swap, and an answer is saved before the work it starts. If two people answer at once, one wins and the other gets `RunConflict` before anything runs. So approved work is never built twice.

## Listing runs

`list_runs` finds runs without knowing their ids. It sorts by `updated_at`, the last save, newest first; `order="oldest"` reverses it. Every filter given must match:

| Filter | Lists only runs |
|---|---|
| `outcome` | With this outcome, or with any of several, such as `["running", "waiting"]`. |
| `factory` | Of the factory with this name. |
| `tenant` | Tagged with this `tenant` when started. |
| `tags` | Carrying every tag listed in `tags`. |
| `goal_id` | Started for this goal id. |
| `updated_after` | Last saved strictly after this moment. |
| `updated_before` | Last saved strictly before this moment. With `before_run_id`, a cursor that pages back exactly: see [paging back](#paging-back). |

The runs that have waited longest for a person:

```python
from pydantic_ai import Agent

from pydantic_ai_factory import Factory, MemoryStore, station

designer = Agent("anthropic:claude-opus-5-5", name="designer", instructions="Write a short design.")
software = Factory("software", [station(designer, approval=True)])
store = MemoryStore()
first = software.run_sync("A to-do list web page.", store=store)
second = software.run_sync("A shopping list web page.", store=store)
software.resume_sync(second.approve(by="reviewer"), store=store)

waiting = store.list_runs_sync(outcome="waiting", order="oldest")
print(len(waiting), waiting[0].run_id == first.run_id, waiting[0].waiting.station)
#> 1 True designer
```

A waiting run's `updated_at` is when it started waiting. Ties are sorted by `run_id` in the same direction.

### Polling for changes

`updated_after` asks only for what changed since a poller's last look. Do not pass your own clock's time: a save is stamped just before it is written, so it can appear after a look that began later, and you would miss it.

Ask from the newest `updated_at` you have seen, less an overlap longer than any save takes, and drop saves already seen. Ten seconds is plenty for the shipped stores. Ask oldest first, so a poll cut short by `limit` carries on next time. Both moments need a time zone, or `list_runs` raises `ValueError`.

```python
from datetime import datetime, timedelta

from pydantic_ai import Agent

from pydantic_ai_factory import Factory, MemoryStore, Run, station

OVERLAP = timedelta(seconds=10)


class Poller:
    """Asks a store for the runs saved since its last look."""

    def __init__(self, store: MemoryStore) -> None:
        self.store = store
        self.newest: datetime | None = None
        self.seen: set[tuple[str, datetime]] = set()

    def changed(self) -> list[Run]:
        since = None if self.newest is None else self.newest - OVERLAP
        runs = self.store.list_runs_sync(updated_after=since, order="oldest", limit=1000)
        fresh = [run for run in runs if (run.run_id, run.updated_at) not in self.seen]
        for run in fresh:
            self.seen.add((run.run_id, run.updated_at))
            self.newest = run.updated_at if self.newest is None else max(self.newest, run.updated_at)
        if self.newest is not None:
            # Saves older than the overlap will not be asked for again, so forget them.
            self.seen = {save for save in self.seen if save[1] > self.newest - OVERLAP}
        return fresh


designer = Agent("anthropic:claude-opus-5-5", name="designer", instructions="Write a short design.")
software = Factory("software", [station(designer, approval=True)])
store = MemoryStore()
poller = Poller(store)
first = software.run_sync("A to-do list web page.", store=store)
print([run.run_id == first.run_id for run in poller.changed()])
#> [True]
print(poller.changed())
#> []
second = software.run_sync("A shopping list web page.", store=store)
print([run.run_id == second.run_id for run in poller.changed()])
#> [True]
```

### Paging back

To get the next page, pass the last run's `updated_at` and `run_id` as `updated_before` and `before_run_id`. Together they are a cursor, so no run saved at the same moment is lost or shown twice. `before_run_id` alone raises `ValueError`.

```python
from pydantic_ai import Agent

from pydantic_ai_factory import Factory, MemoryStore, station

designer = Agent("anthropic:claude-opus-5-5", name="designer", instructions="Write a short design.")
software = Factory("software", [station(designer, approval=True)])
store = MemoryStore()
for goal in ("A to-do list.", "A shopping list.", "A reading list."):
    software.run_sync(goal, store=store)

sizes = []
page = store.list_runs_sync(limit=2)
while page:
    sizes.append(len(page))
    last = page[-1]
    page = store.list_runs_sync(limit=2, updated_before=last.updated_at, before_run_id=last.run_id)
print(sizes)
#> [2, 1]
```

`limit` is 50 by default and must be between 1 and 1000, or `list_runs` raises `ValueError`.

`LocalStore` reads every run file to answer, which is quick for hundreds of runs. `SQLiteStore` answers from an index.

## SQLiteStore

`SQLiteStore(path)` keeps artifacts and runs in one SQLite file, created on first use. It needs only Python's standard library.

Choose it when several processes on one machine share the work, such as a web app and its worker. Its write-ahead log lets one process read while another writes. Choose `LocalStore` to read runs as plain files, or to use a shared disk.

A save waits up to `busy_timeout` seconds, 5 by default, for another writer. Past that it raises `StoreBusy`, a kind of `RunConflict` that means "try again", not "someone answered first".

A file from another schema version, or with the store's tables but no version, is refused with `StoreSchemaMismatch`: see [Schema migrations](schema-migrations.md). Other tables may share the file, as the example app's jobs table does.

Do not keep the file on a network share: SQLite's locks are not reliable there.

## In a web app

A web app keeps nothing between requests, so give it a store that outlives the process, such as `SQLiteStore`. A `MemoryStore` is lost on restart, and each worker process would have its own. With any framework, the handler is a few lines:

```python
from pydantic_ai import Agent

from pydantic_ai_factory import Factory, SQLiteStore, station

designer = Agent("anthropic:claude-opus-5-5", name="designer", instructions="Write a short design.")
software = Factory("software", [station(designer, approval=True)])
store = SQLiteStore("factory.db")


async def approve(run_id: str, user_name: str) -> dict[str, str]:
    """Route POST /runs/{run_id}/approve here, after your sign-in has named the user."""
    run = await store.get_run(run_id)
    done = await software.resume(run.approve(by=user_name), store=store)
    return {"outcome": done.outcome}
```

A run makes several model requests, so start long runs in a background task and let the client poll.

## Your own store

A store is any object with the async methods of `ArtifactStore` (`put`, `get`, `exists`) and `RunStore` (`get_run`, `put_run`, `list_runs`). Artifacts and runs may live in different places. In `pydantic_ai_factory.stores`, `encode_artifact` and `decode_artifact` check each artifact against its digest, and `encode_run` and `decode_run` read and write runs.

Every store keeps these rules:

- An artifact comes back from `get` exactly as it was put.
- `put` refuses an artifact that does not match its digest, and `get` refuses one asked for under the wrong ref. Both raise `ArtifactCorrupt`.
- A run comes back from `get_run` exactly as it was saved.
- A stored run that this version cannot read, such as one saved by version 0.1, one that holds `approvals` instead of `answers`, or one without a `station`, raises `StoreSchemaMismatch`. `decode_run` does this for you.
- `put_run(run, replaces=previous)` saves only if the stored run is still `previous`. Otherwise it raises `RunConflict` and saves nothing.
- `put_run(run, replaces=None)` saves only if no run has that id. Otherwise it raises `RunConflict`.
- `list_runs` returns the latest save of each run, filtered by `outcome` (one or several), `factory`, `updated_after` and `updated_before` when given. The two moments are exclusive.
- Given `before_run_id` with `updated_before`, it returns only runs whose `(updated_at, run_id)` comes before `(updated_before, before_run_id)`.
- It raises `ValueError` for an empty list of outcomes, a moment without a time zone, or `before_run_id` without `updated_before`.
- It sorts by `updated_at`, newest first or oldest first, and runs saved at the same moment by `run_id` in the same direction.
- It returns at most `limit` runs, and raises `ValueError` when `limit` is not between 1 and 1000.

`tests/test_store_contract.py` checks these rules against every shipped store. Copy it to check your own.
