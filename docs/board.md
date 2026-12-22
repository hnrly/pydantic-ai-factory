---
title: Serving a board
description: Serve any factory to other people from one short file, as a board of cards moving across its stations, with the work done by a separate worker.
---

# Serving a board

The board is a web page that shows a factory's work. Each run is a card that moves from Goals, through one column per station, to Done or Stopped. People add goals and answer the cards that wait for them.

[Deploying a factory](deploying.md) explains the split into a web process and a worker.

## One file serves a factory

Here is the whole service for a two-station factory. A drafter writes a report, a person approves it, and a checker checks its figures:

```python title="board.py"
from pydantic_ai import Agent
from pydantic_ai.models import Model

from pydantic_ai_factory import Factory, SQLiteStore, station
from pydantic_ai_factory.serve import SQLiteDispatcher, board_app, work


def build_factory(model: Model | str) -> Factory:
    drafter = Agent(model, name="drafter", instructions="Draft the report the goal asks for.")
    checker = Agent(model, name="checker", instructions="Check the draft's figures.")
    return Factory("reports", [station(drafter, name="draft", approval=True), station(checker, name="check")])


store = SQLiteStore("factory.db")
dispatcher = SQLiteDispatcher("factory.db")

app = board_app(build_factory, store, dispatcher)  # the web process: uvicorn board:app

if __name__ == "__main__":
    work(build_factory, store, dispatcher, model="anthropic:claude-opus-5-5")  # the worker
```

Run each half in its own terminal:

```bash
pip install "pydantic-ai-factory[web]"
uvicorn board:app          # the web process, on port 8000
python board.py            # the worker
```

Open <http://localhost:8000>, type your name, and the board shows Goals, Draft, Check, Done and Stopped.

`build_factory` takes a model and returns the factory. The [software factory example](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/software-factory-app) is this file with `SoftwareFactory` as `build_factory`.

## Trying it in one process

The API lives under `/api`. This sample drives it through FastAPI's `TestClient`: it starts a goal, runs the worker until idle, and approves the draft:

```python
from fastapi.testclient import TestClient
from pydantic_ai import Agent
from pydantic_ai.models import Model

from pydantic_ai_factory import Factory, OutputFormat, SQLiteStore, station
from pydantic_ai_factory.serve import SQLiteDispatcher, board_app, work


def build_factory(model: Model | str) -> Factory:
    drafter = Agent(model, name="drafter", instructions="Draft the report the goal asks for, in Markdown.")
    checker = Agent(model, name="checker", instructions="Check the draft's figures.")
    draft = station(drafter, name="draft", approval=True, output_format=OutputFormat.MARKDOWN)
    return Factory("reports", [draft, station(checker, name="check")])


store = SQLiteStore("factory.db")
dispatcher = SQLiteDispatcher("factory.db")
app = board_app(build_factory, store, dispatcher)
reviewer = {"X-Factory-Name": "Reviewer"}

with TestClient(app) as browser:
    board = browser.get("/api/board").json()
    print([station["name"] for station in board["shape"]["stations"]])
    #> ['draft', 'check']

    goal = {"goal": "A weekly report on the support queue."}
    run_id = browser.post("/api/runs", json=goal, headers=reviewer).json()["run_id"]
    card = browser.get(f"/api/runs/{run_id}").json()
    print(card["column"], card["state"])
    #> goals queued

    work(build_factory, store, dispatcher, model="anthropic:claude-opus-5-5", until_idle=True)
    card = browser.get(f"/api/runs/{run_id}").json()
    print(card["station"], card["state"], card["actions"])
    #> draft waiting ['approve', 'changes', 'reject']
    print([(stop["station"], stop["state"], stop["attempt"]) for stop in card["track"]])
    #> [('draft', 'here', 1), ('check', 'ahead', None)]
    print(card["output_format"])
    #> markdown
    print(card["output"])
    """
    # Support queue

    Tickets fell from 40 to 31 this week.
    """

    answer = {"kind": "approve", "revision": card["revision"]}
    browser.post(f"/api/runs/{run_id}/answer", json=answer, headers=reviewer)
    work(build_factory, store, dispatcher, model="anthropic:claude-opus-5-5", until_idle=True)
    card = browser.get(f"/api/runs/{run_id}").json()
    print(card["column"], card["state"])
    #> done passed
```

The card sits in Goals until the worker saves the run, then moves to Draft. `OutputFormat.MARKDOWN` makes the board show the draft as a document: see [Stations](stations.md#how-a-stations-output-looks).

## The web process and the worker

`board_app` builds the factory with Pydantic AI's `TestModel` and never runs it, so it needs no model key. Building an `Agent` on a model name calls nothing, so ordinary factories build fine without one. The first station must take a `Goal` or a `str`; otherwise `board_app` raises `BoardUnsupported`.

`work(build_factory, store, dispatcher, model=...)` runs the factory, so it alone needs a key. It takes the oldest queued job: a start job runs a goal, and an answer job resumes a waiting run.

- It renews its claim on a job every quarter of the `lease`, two minutes by default.
- `deps=` is passed to every run.
- The first Ctrl+C or SIGTERM finishes the current job, then stops.
- `until_idle=True` stops once no job is queued.

Several workers can share one file. `SQLiteDispatcher` hands each job to only one.

## The columns and the cards

Every run, and every goal not yet started, is one card in one column. Cards are never dragged. To add a goal, type it at the top of Goals and press Enter; Shift+Enter starts a new line.

A card's column follows its run:

- **Queued or starting goal**: in Goals until the worker saves the run.
- **Running or waiting**: in its station's column. A waiting card says what it waits for and for how long. After a rework it shows "Rework 1 of 2".
- **Passed**: in Done.
- **Failed or did not run**: in Stopped, with the reason.
- **Stalled**: in Stopped. Its job failed, or its worker stopped renewing its claim.
- **Made by an earlier factory shape**: in Stopped. Nobody can answer it. If it was running or waiting, it can be started again.

Done and Stopped show their latest 20 cards; "See all" pages through the rest.

## Opening a run

Choose a card to open its run in a panel. The address becomes `#/runs/<id>`, so the run can be linked to. The panel shows:

- **The state**, how long it has waited, and who started it.
- **The goal** and **the station track**, marking the current station and attempt.
- **The one thing to do**, if any: approve, ask for changes or reject; answer an agent's questions and sign off its tool calls; or Start again a stalled run.
- **The work**, as Markdown or formatted JSON.
- **The history**: decisions, review rounds, answers and attempts, with who and when. An event with no recorded time shows none, never a guessed one.

`GET /api/runs/{id}` returns everything the panel shows.

## Answering

A card that waits for a person has a pink edge, and the header counts them. Anyone may answer, unless the station names its approvers: see [Board access control](board-access.md).

The page sends the decision and the run revision the person saw. The web process builds the answer from the stored run, checks it with [`factory.check`](approvals.md#answers), and queues it:

- **It fits**: it is queued, and the card is marked queued until the worker applies it.
- **Someone answered first**: the run has moved on. The request gets `409`, with the current run, and nothing is queued.
- **It does not fit**, such as a reply that leaves a question unanswered: the request gets `422`, with the reason.

If two answers are queued at once, the worker applies the first, and the second fails. Only one answer is ever applied.

## Start again

A card in Stopped offers "Start again", once. It queues a new run of the same goal, and the old card links to it.

A stalled run may still be saved as running. Start again first ends it with [`factory.abandon`](factories.md#ending-a-run-that-is-stuck), as `"errored"`, with "Started again by" and the person's name. The panel warns that the worker may only be slow, and offers Keep waiting. A slow worker's next save then fails, so nothing it does reaches the store.

- **The new run begins at the first station.** Carrying on part-way needs [durable runs](project/roadmap.md#next).
- **Earlier answers stay on the old run.**
- **A duplicate is possible.** A worker that stalled before saving any run has nothing to conflict with. If it was only slow, it saves its run beside the new one.

A run that waits for a person cannot be started again; reject it instead.

## Live updates

The page listens to `GET /api/board/events` (Server-Sent Events), and falls back to polling `GET /api/board?since=` every 3 seconds. `sse_interval=` on `board_app` sets how often the stream checks for changes.

## Cost badges

Each card reports its `cost`: `cost_usd`, `budget_usd` from `Factory.budget`, token and request counts, and `over_budget`. The card shows a badge, highlighted when over budget.

## The `[web]` extra

The board needs FastAPI and Uvicorn, from the `[web]` extra; without it, `board_app` raises an error naming it. The worker needs only the core. The page ships built in the wheel, so no Node is needed. Its source is in `web/board/`.

## Next

- [Board access control](board-access.md): who may start and answer runs, and real sign-in.
- [Your own queue](board-queue.md): a dispatcher backed by a runtime, or one of your own.
