---
title: Triggers
description: Convert external webhooks, cron schedules, GitHub events, and Slack events into typed Signals and Goals.
---

# Triggers

A trigger turns an external event into a typed `Signal` and feeds it into `Factory.intake` (or a per-trigger mapper), optionally queueing a job on a `Dispatcher` or starting a run on a `FactoryRuntime`.

Every trigger is a frozen definition in `pydantic_ai_factory.triggers`:

- `WebhookTrigger`: generic HTTP JSON webhooks with optional constant-time HMAC-SHA256 verification and filtering.
- `CronTrigger`: standard 5-field cron schedules (`minute hour dom month dow`) with timezone support and an async `run_loop`.
- `GitHubTrigger`: GitHub webhooks with `X-Hub-Signature-256` verification and filtering by `events`, `actions`, `labels`, and `repositories`.
- `SlackTrigger`: Slack Events API webhooks with `X-Slack-Signature` (`v0`) verification, replay-window checking, `url_verification` handshake handling, and bot filtering.

## Handling a GitHub webhook

This example verifies a signed GitHub `issues` webhook, turns it into a `Signal[GitHubEvent]`, maps it to a `Goal`, and runs a one-station factory:

```python
import asyncio
import hashlib
import hmac
import json

from pydantic_ai_factory import Factory, MemoryStore, Goal, StationContext, station
from pydantic_ai_factory.triggers import GitHubTrigger, github_goal


@station
async def summarise(ctx: StationContext, goal: Goal) -> str:
    return f"Queued: {goal.objective.splitlines()[0]}"


factory = Factory("triage", [summarise])
trigger = GitHubTrigger(
    name="issues",
    secret="webhook-secret",
    events=("issues",),
    actions=("opened",),
    to_goal=github_goal,
)

payload = {
    "action": "opened",
    "repository": {"full_name": "acme/service"},
    "issue": {"number": 12, "title": "Fix retry loop"},
}
body = json.dumps(payload).encode()
sig = "sha256=" + hmac.new(b"webhook-secret", body, hashlib.sha256).hexdigest()
headers = {"X-GitHub-Event": "issues", "X-Hub-Signature-256": sig}

result = asyncio.run(
    trigger.handle(body, headers, factory=factory, store=MemoryStore(), start_run=True)
)
print(result.status, result.run.output if result.run else None)
#> accepted Queued: GitHub issues (opened) in acme/service #12: Fix retry loop
```

## Scheduling with `CronTrigger`

`CronTrigger` validates its 5-field cron expression at declaration time and emits `Signal[CronEvent]`:

```python
from datetime import UTC, datetime

from pydantic_ai_factory.triggers import CronTrigger

nightly = CronTrigger(schedule="0 2 * * 1-5", name="nightly-audit")
next_tick = nightly.next_run(datetime(2026, 12, 14, 1, 30, tzinfo=UTC))
print(next_tick.isoformat())
#> 2026-12-14T02:00:00+00:00
```

## Mounting HTTP triggers in FastAPI

With the `[web]` extra installed, `trigger_router` exposes each HTTP trigger at `POST /triggers/{trigger.name}` and queues accepted goals onto a `Dispatcher` so the web process never holds model keys:

```python test="skip"
from fastapi import FastAPI
from pydantic_ai_factory.triggers import GitHubTrigger, SlackTrigger, trigger_router

app = FastAPI()
app.include_router(
    trigger_router(
        [GitHubTrigger(name="github", secret="..."), SlackTrigger(name="slack", signing_secret="...")],
        factory=factory,
        store=store,
        dispatcher=dispatcher,
    )
)
```

## Delivering through a `SignalSink`

For durable deployments, decouple HTTP verification and event parsing from runtime execution by passing a `SignalSink`:

- **`InProcessSignalSink`** — delivers directly to `Factory.intake` with in-memory `idempotency_key` deduplication for local development and tests.
- **`TemporalSignalSink`** (`[temporal]` extra) — delivers via Temporal Signal-With-Start into `FactoryIntakeWorkflow` (`intake:{factory}:{scope_key}`), so the webhook process needs only a Temporal `Client` (no `Factory`, no `Store`, and no model API keys). Pair `CronTrigger` with `register_cron_schedule(client, trigger, factory_name=..., task_queue=...)` to run schedules natively on Temporal.
- **`DBOSSignalSink`** (`[dbos]` extra) — delivers through a durable DBOS workflow keyed with `SetWorkflowID` for exactly-once idempotency.

```python test="skip"
from fastapi import FastAPI
from pydantic_ai_factory.runtime import TemporalSignalSink
from pydantic_ai_factory.triggers import GitHubTrigger, WebhookTrigger, trigger_router

sink = TemporalSignalSink(temporal_client, factory_name="software", task_queue="factory")

app = FastAPI()
app.include_router(
    trigger_router(
        [WebhookTrigger(name="hooks", secret="..."), GitHubTrigger(name="github", secret="...")],
        sink=sink,
    )
)
```
