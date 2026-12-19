---
title: Installation
description: Install the core, the extras you need, and a model provider.
---

# Installation

Pydantic AI Factory needs Python 3.11 or later. Install the core and one model provider:

```bash
pip install pydantic-ai-factory "pydantic-ai-slim[anthropic]"
export ANTHROPIC_API_KEY=...
```

Any [model Pydantic AI supports](https://pydantic.dev/docs/ai/models/) works. Install its provider extra on `pydantic-ai-slim` and set its key.

## Extras

The core holds factories, stations, gates, approvals, stores and the built-in methodologies. Everything else is an extra:

| Extra | Adds |
|---|---|
| `coder` | Pydantic AI Harness's `Coder`: file and shell tools for agents that write code. |
| `web` | The [web board](board.md): FastAPI and Uvicorn. |
| `dbos` | Durable runs on [DBOS](runtime.md). |
| `temporal` | Durable runs on [Temporal](runtime.md). |
| `postgres` | `PostgresStore`, a [store](stores.md) for production. |
| `s3` | `ObjectArtifactStore`, for artifacts in S3, R2 or GCS. |
| `ofs` | Loading and exporting [Open Factory Spec](ofs.md) files. |
| `software` | The experimental [software factory](software-factory.md) package. |
| `evals` | The [evaluation framework](evals.md) package. |

Name the extras you need:

```bash
pip install "pydantic-ai-factory[coder,web]"
```

## Pydantic AI Gateway

To route models through [Pydantic AI Gateway](https://ai.pydantic.dev/gateway/), set `PYDANTIC_AI_GATEWAY_API_KEY` and prefix the model name with `gateway/`, as in `"gateway/anthropic:claude-opus-5-5"`.

## Tracing

To trace every station, agent, gate and answer in Logfire, call `logfire.configure()` and `logfire.instrument_pydantic_ai()` at start-up. See [Observability](observability.md#switch-it-on-with-logfire).

## Next

[Getting started](getting-started.md) builds a first factory.
