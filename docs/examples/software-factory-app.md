---
title: Software factory app
description: The software factory served as a board from one short file, with the work done by a separate worker that alone needs a model key.
---

# Software factory app

This example serves the [software factory](../software-factory.md) to other people as a [board](../board.md). A person types a goal into a web page, and the design waits on the board for them to approve it, ask for changes or reject it.

It runs as two processes that share one SQLite file. The web process serves the board and queues work. The worker does the work, so it is the only process that needs a model key. [Deploying a factory](../deploying.md) explains why it is shaped this way.

## Run it

You need [uv](https://docs.astral.sh/uv/). Build the board's page once first, from the root of the repository. This needs Node 22 or later:

```bash
(cd web/board && npm ci && npm run build)
```

Then, in `examples/software-factory-app`, start the worker and the web process in two terminals:

```bash
uv sync
uv run python . --offline          # terminal 1: the worker, on a scripted model
uv run uvicorn board:app           # terminal 2: the web process, on port 8000
```

Open <http://localhost:8000>, give your name and add a mission. Its card moves to the Design column and waits for you to approve it.

`python . --offline=asking` uses a scripted designer that asks one question first, so you can reply to it on the card. To use a real model, run the worker with `FACTORY_MODEL` and that provider's key:

```bash
FACTORY_MODEL=anthropic:claude-opus-5-5 ANTHROPIC_API_KEY=... uv run python .
```

## How it works

The whole service is `board.py`. This excerpt is that file without its docstring:

```python test="skip"
import os

from pydantic_ai_factory import SQLiteStore
from pydantic_ai_factory.serve import SQLiteDispatcher, board_app, work
from pydantic_ai_factory_software import SoftwareFactory

DB = os.environ.get("FACTORY_DB", "factory.db")
store = SQLiteStore(DB)
dispatcher = SQLiteDispatcher(DB)

app = board_app(SoftwareFactory, store, dispatcher)

if __name__ == "__main__":
    work(SoftwareFactory, store, dispatcher, model="anthropic:claude-opus-5-5")
```

- `SQLiteStore` keeps the runs. `SQLiteDispatcher` keeps the queue of jobs. Both use the same file.
- `board_app` builds the web app. It reads runs and queues jobs, and never runs the factory.
- `work` takes each queued job in turn. It starts a run, or carries a waiting run on with a person's answer.

`board_app` and `work` take a function that builds the factory from a model. `SoftwareFactory` is one. To serve your own factory, pass a function such as `build_factory(model) -> Factory` in its place. Its first station must take a `Mission` or a `str`.

`__main__.py` is the same worker with a choice of model. It reads `FACTORY_MODEL`, takes `--offline`, and stops once no job is queued when given `--until-idle`.

See the folder on GitHub: [examples/software-factory-app](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/software-factory-app).
