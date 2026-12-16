# Triggers, Web Board & Open Factory Spec

## External Triggers (`pydantic_ai_factory.triggers`)

Triggers verify incoming events, wrap them as typed `Signal`s, and deliver them to `Factory.intake` or a `SignalSink`:

- `WebhookTrigger(name, secret=..., ...)` — JSON HTTP webhook with constant-time HMAC-SHA256 verification.
- `CronTrigger(schedule="0 2 * * 1-5", name=...)` — validated 5-field cron with timezone support (`next_run`, `run_loop`).
- `GitHubTrigger(name, secret=..., events=..., actions=..., labels=..., repositories=...)` — `X-Hub-Signature-256` verification + `github_goal` helper.
- `SlackTrigger(name, signing_secret=...)` — `X-Slack-Signature` (`v0`) verification, replay check, `url_verification`, and `slack_goal` helper.

### Mounting Triggers in FastAPI with a `SignalSink`

Decouple HTTP webhook verification from workers (so the web tier needs no model API keys):

```python
from fastapi import FastAPI
from pydantic_ai_factory.runtime import TemporalSignalSink
from pydantic_ai_factory.triggers import GitHubTrigger, WebhookTrigger, trigger_router

sink = TemporalSignalSink(temporal_client, factory_name="triage", task_queue="factory")

app = FastAPI()
app.include_router(
    trigger_router(
        [
            WebhookTrigger(name="hooks", secret=WEBHOOK_SECRET),
            GitHubTrigger(name="github", secret=GITHUB_SECRET, events=("issues",), actions=("opened",)),
        ],
        sink=sink,
    )
)
```

Available sinks:
- `InProcessSignalSink` — direct delivery with in-memory `idempotency_key` deduplication.
- `DBOSSignalSink` (`[dbos]`) — durable DBOS workflow keyed by `SetWorkflowID`.
- `TemporalSignalSink` (`[temporal]`) — Temporal Signal-With-Start into `FactoryIntakeWorkflow` (`intake:{factory}:{scope_key}`). Pair `CronTrigger` with `register_cron_schedule(...)`.

## Serving the Web Board (`pydantic_ai_factory.serve`)

Install `[web]` to serve a FastAPI Kanban board with live Server-Sent Events (`GET /api/board/events`), RBAC, cost/budget badges, and automatic secret redaction. The web process never holds model keys; it queues work on a `Dispatcher` (`SQLiteDispatcher` or `runtime.as_dispatcher()`) consumed by `work(...)`.

```python
from fastapi import Request
from pydantic_ai_factory import Actor, CheckpointAuthorizer, SQLiteStore
from pydantic_ai_factory.serve import SQLiteDispatcher, board_app, work

store = SQLiteStore("factory.db")
dispatcher = SQLiteDispatcher("factory.db")


def actor_from_verified_session(req: Request) -> Actor | None:
    """Read the verified user attached by your auth middleware (never trust raw client headers)."""
    user = getattr(req.state, "user", None)
    if user is None:
        return None
    return Actor(id=user.id, roles=tuple(user.roles))


app = board_app(
    build_factory,  # Callable[[Model | str], Factory]
    store=store,
    dispatcher=dispatcher,
    actor_of=actor_from_verified_session,
    authorizer=CheckpointAuthorizer(),  # enforces Checkpoint(approvers=...) -> HTTP 403
)
```

Run the worker in a separate process (with model keys):

```python
await work(build_factory("anthropic:claude-opus-5-5"), store=store, dispatcher=dispatcher)
```

Use `install_log_redaction()` and `SecretRedactor` (`DEFAULT_REDACTOR`) to keep tokens and API keys out of OpenTelemetry spans, logs, and board responses.

## Open Factory Spec (`pydantic_ai_factory.ofs`)

Install `[ofs]` to load or export Open Factory Spec `v0.1` (`factory.yaml`) documents. Station workers use Pydantic AI's native `AgentSpec` (`Agent.from_spec()`), while Python gates, methodologies, and output formats sit under `x-pydantic-factory:`:

```python
from pydantic_ai_factory import Gate, MemoryStore, Verdict
from pydantic_ai_factory.ofs import dumps_ofs, loads_ofs

SPEC = """
ofs_version: "0.1"
name: briefs
stations:
  - name: draft
    worker:
      name: drafter
      instructions: Draft a concise brief.
    x-pydantic-factory:
      gate: non_empty
      output_format: markdown
"""

non_empty = Gate(
    "non_empty",
    "1",
    lambda art, _ev: Verdict(judgement="passed", reasons=("Non-empty.",))
    if str(art.payload).strip()
    else Verdict(judgement="failed", reasons=("Empty.",)),
)

factory = loads_ofs(SPEC, model="anthropic:claude-opus-5-5", gates={"non_empty": non_empty})
yaml_out = dumps_ofs(factory)
```

Use `load_ofs(path, ...)` / `dump_ofs(factory, path)` for files, or `parse_ofs` + `compile_ofs` to inspect the validated `OFSSpec` before compiling.
