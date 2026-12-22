---
title: Running in production
description: Find the runs waiting for a person, answer them from any process, hear when a run starts waiting, and spot a run that stalled.
---

# Running in production

Once a factory runs for real, some runs wait for a person and a few stop part-way. This page finds the waiting runs, answers them, and spots the stalled ones, all from code.

Everything goes through the [store](stores.md), so any process that shares it can do this work. The samples use `SQLiteStore`, which several processes on one machine can share. A [board](board.md) does the same work for people in a browser.

## Finding waiting runs

`list_runs` finds runs without knowing their ids. Ask for the waiting ones, oldest first, and you have an inbox:

```python
from pydantic_ai import Agent

from pydantic_ai_factory import Factory, Goal, SQLiteStore, station

designer = Agent("anthropic:claude-opus-5-5", name="designer", instructions="Write a short design.")
software = Factory("software", [station(designer, approval=True)])
store = SQLiteStore("factory.db")
software.run_sync("A to-do list web page.", store=store)
software.run_sync("A shopping list web page.", store=store)

for run in store.list_runs_sync(outcome="waiting", order="oldest"):
    goal = store.get_sync(run.goal_ref, Goal).payload
    print(run.waiting.kind, run.waiting.station, goal.objective)
    #> approval designer A to-do list web page.
    #> approval designer A shopping list web page.
```

A waiting run's `updated_at` is when it started waiting. Pass `factory="software"` to list one factory's runs. [Listing runs](stores.md#listing-runs) has the other filters.

## Answering a waiting run

Load the run, answer it, and pass the answer to `factory.resume`. Any process can do this, given the same store and a factory of the same shape.

`run.waiting.kind` says what the run waits for:

| Kind | Why it waits | Answer with |
|---|---|---|
| `"approval"` | A station with `approval=True` passed its checks. | `run.approve`, `run.request_changes` or `run.reject`. |
| `"escalation"` | Something only a person should settle, such as a check still failing after its retries. Approving accepts the work as it stands. | The same three. |
| `"tool-calls"` | An agent asked a question, or asked before an action. | `run.reply("...", by=...)` with an option's label or your own words; `run.allow` or `run.deny` for an action. |

For a question, `run.question` holds the text, and its `options` the choices, recommended first.

Here the designer can ask questions through [`AskPerson`](approvals.md#asking-a-person), and its design needs approval. Each answer comes from a fresh store object, as it would in another process:

```python
from pydantic_ai import Agent

from pydantic_ai_factory import AskPerson, Factory, SQLiteStore, station

designer = Agent(
    "anthropic:claude-opus-5-5",
    name="designer",
    instructions="Write a short design.",
    capabilities=[AskPerson()],
)
software = Factory("software", [station(designer, approval=True)])
run_id = software.run_sync("A to-do list web page.", store=SQLiteStore("factory.db")).run_id

# Later, in another process: a web request, a worker or a command.
store = SQLiteStore("factory.db")
run = store.get_run_sync(run_id)
print(run.waiting.kind)
#> tool-calls
print(run.question)
#> Should ticked tasks stay after a reload?
print([option.label for option in run.question.options])
#> ['Keep them (Recommended)', 'Drop them']
answer = run.reply("Keep them (Recommended)", by="reviewer")
run = software.resume_sync(answer, store=store)

store = SQLiteStore("factory.db")
run = store.get_run_sync(run_id)
print(run.waiting.kind)
#> approval
answer = run.approve(by="reviewer")
done = software.resume_sync(answer, store=store)
print(done.outcome)
#> passed
```

Every answer is recorded in `run.answers`. [Approvals](approvals.md) says what each one does.

## Hearing when a run starts waiting

Pass `on_step=` to `run` or `resume`. It is awaited with the run after each save. When the outcome is `"waiting"`, tell someone:

```python
from pydantic_ai import Agent

from pydantic_ai_factory import Factory, Run, SQLiteStore, station

designer = Agent("anthropic:claude-opus-5-5", name="designer", instructions="Write a short design.")
software = Factory("software", [station(designer, approval=True)])


async def tell_when_waiting(run: Run) -> None:
    if run.outcome == "waiting":
        # Send this to your chat tool or email instead.
        print(f"A run waits for {run.waiting.kind} at {run.waiting.station}.")
        #> A run waits for approval at designer.


software.run_sync("A to-do list web page.", store=SQLiteStore("factory.db"), on_step=tell_when_waiting)
```

In a real message, include `run.run_id` so the person can open the run.

Keep `on_step` short and catch your own errors in it. The next station waits for it. If it raises, the run stays saved as `"running"` and [stalls](#stalled-runs). See [Watching a run](factories.md#watching-a-run).

## When two people answer at once

Each answer carries the run revision its person saw. The first answer is saved. The second gets `RunConflict` before any of its work runs, so a design is never both approved and rejected. `factory.check(run, answer)` finds this without running anything: its problem has `stale=True`. On a conflict, load the run again to show what happened:

```python
from pydantic_ai import Agent

from pydantic_ai_factory import Factory, RunConflict, SQLiteStore, StoreBusy, station

designer = Agent("anthropic:claude-opus-5-5", name="designer", instructions="Write a short design.")
software = Factory("software", [station(designer, approval=True)])
store = SQLiteStore("factory.db")
run_id = software.run_sync("A to-do list web page.", store=store).run_id

reviewers_page = store.get_run_sync(run_id)
maintainers_page = store.get_run_sync(run_id)
software.resume_sync(reviewers_page.approve(by="reviewer"), store=store)

try:
    software.resume_sync(maintainers_page.reject(by="maintainer", note="Not now."), store=store)
except StoreBusy:
    print("The store was busy. Try again.")
except RunConflict:
    latest = store.get_run_sync(run_id)
    print(f"Someone answered first. The run has {latest.outcome}.")
    #> Someone answered first. The run has passed.
```

Catch `StoreBusy` first: it is a kind of `RunConflict`, but it means another process held the store longer than `busy_timeout`. Nothing was saved, and trying again is safe. See [SQLiteStore](stores.md#sqlitestore).

## Stalled runs

A run stalls when something stops it without a save: its process died part-way through a station, or an `on_step` raised.

Call a run stalled when its outcome is `"running"` and its `updated_at` is older than a threshold you choose. Runs are saved between stations, not during one, so a slow station looks stalled until it finishes. Choose a threshold above your slowest station, and say "no change since" rather than "dead".

List them by asking for running runs last saved before the threshold:

```python
from datetime import UTC, datetime, timedelta

from pydantic_ai import Agent

from pydantic_ai_factory import Factory, Run, SQLiteStore, station

STALLED_AFTER = timedelta(minutes=10)


def stalled_runs(store: SQLiteStore, now: datetime | None = None) -> list[Run]:
    cutoff = (now or datetime.now(UTC)) - STALLED_AFTER
    return store.list_runs_sync(outcome="running", updated_before=cutoff, order="oldest")


designer = Agent("anthropic:claude-opus-5-5", name="designer", instructions="Write a short design.")
builder = Agent("anthropic:claude-opus-5-5", name="builder", instructions="Build what the design says.")
software = Factory("software", [station(designer), station(builder)])
store = SQLiteStore("factory.db")


async def broken_notifier(run: Run) -> None:
    if run.steps:
        raise ConnectionError("the chat tool did not answer")


try:
    software.run_sync("A to-do list web page.", store=store, on_step=broken_notifier)
except ConnectionError:
    pass

print(len(stalled_runs(store)))
#> 0
later = datetime.now(UTC) + timedelta(minutes=11)
print(len(stalled_runs(store, now=later)))
#> 1

for run in stalled_runs(store, now=later):
    ended = software.abandon_sync(run, reason="Its worker died.", by="reviewer", store=store)
    print(ended.outcome, ended.abandoned.reason)
    #> errored Its worker died.
```

[`factory.abandon`](factories.md#ending-a-run-that-is-stuck) ends a stalled run as `"errored"` with your reason. If its worker was only slow, the worker's next save gets `RunConflict`, so nothing it does reaches the store.

A stalled run cannot be resumed: `factory.resume` carries on only a run waiting for a person. Carrying on part-way needs [durable runs](project/roadmap.md#next). Until then, start the goal again as a new run.

### Stalled runs on the board

A [board](board.md) needs no threshold. Its worker renews its claim on a job every quarter of its lease, two minutes by default. When the claim lapses, the card moves to Stopped, marked stalled. A worker that catches an error abandons its own run first, so that card shows the error as the reason.

"Start again" on a stalled card abandons the old run and queues a new one: see [Start again](board.md#start-again). If a slow worker later saves a duplicate run, both cards show; reject the one you do not want.

On every poll, the board reads every running run and open job, because a claim can lapse with no new save. Stalled cards left alone keep that set growing. Start them again, or abandon their runs from code, to keep it small.

## Before changing a factory's shape

A run records its factory's digest, which covers the stations, their versions and the rework rules. `factory.resume` refuses a run from another digest with `ApprovalRefused`. So answer or reject the waiting runs before you add a station, change a version or change an agent:

```python
from pydantic_ai import Agent

from pydantic_ai_factory import ApprovalRefused, Factory, SQLiteStore, station

designer = Agent("anthropic:claude-opus-5-5", name="designer", instructions="Write a short design.")
builder = Agent("anthropic:claude-opus-5-5", name="builder", instructions="Build what the design says.")
store = SQLiteStore("factory.db")

before = Factory("software", [station(designer, approval=True)])
run = before.run_sync("A to-do list web page.", store=store)

after = Factory("software", [station(designer, approval=True), station(builder)])
try:
    after.resume_sync(run.approve(by="reviewer"), store=store)
except ApprovalRefused as error:
    print("refused:", "another shape" in str(error))
    #> refused: True
```

The old factory can still answer it, so keep it until its waiting runs are done.

## Load testing

From a checkout of the repository, a load harness checks a store under concurrent traffic:

```bash
uv run python scripts/load_test.py --runs 100 --concurrency 25 --store sqlite
```

It runs concurrent multi-station runs with approvals and resumes. It checks that tight budgets on sibling runs stay separate. It races 8 resumes against one waiting run, and checks that exactly one succeeds.
