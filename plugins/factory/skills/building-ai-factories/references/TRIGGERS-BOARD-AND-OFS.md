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

Run the worker in a separate process (with model keys). `work(...)` is synchronous and takes the `build_factory` callable plus `model=`:

```python
work(build_factory, store=store, dispatcher=dispatcher, model="anthropic:claude-opus-5-5")
```

Use `install_log_redaction()` and `SecretRedactor` (`DEFAULT_REDACTOR`) to keep tokens and API keys out of OpenTelemetry spans, logs, and board responses.

## Open Factory Spec (`pydantic_ai_factory.ofs`)

Install `[ofs]` to load, run, and export **Warp Open Factory Spec (OFS) directories** (`schemaVersion: "0.2.0"`) as well as backwards-compatible **single-file YAML manifests** (`ofs_version: "0.1"`).

### Warp OFS Directories (`schemaVersion: "0.2.0"`)

`load_ofs(path)` auto-detects a Warp OFS directory (`factory.yaml`, `stages/*.md`, `workers/<name>/worker.md`, `skills/*/SKILL.md` and `workers/<name>/skills/*/SKILL.md` compiled with `pydantic_ai_harness.Skills(..., read_files=True)`, `automations/`, `webhooks/`, `runners/`, `scorers/`, `benchmarks/`) or a single-file YAML manifest:

```python
from pathlib import Path
from pydantic_ai_factory import Goal, MemoryStore
from pydantic_ai_factory.ofs import (
    export_ofs_directory,
    load_ofs,
    load_ofs_bundle,
    load_ofs_directory,
)

# Load just the runnable Factory (auto-detects directory vs single file):
factory = load_ofs(Path("briefs-factory"), model="anthropic:claude-opus-5-5", gates={"non_empty": non_empty})

# Or load the full OFSDirectoryBundle (factory + compiled triggers + worker agents + Warp metadata):
bundle = load_ofs_bundle(Path("briefs-factory"), model="anthropic:claude-opus-5-5", gates={"non_empty": non_empty})
run = bundle.factory.run_sync(Goal("Summarise Q4"), store=MemoryStore())

# Export a Python Factory or OFSDirectoryBundle back to a Warp OFS 0.2.0 directory:
export_ofs_directory(factory, Path("out/briefs-ofs"), default_model="anthropic:claude-opus-5-5")
reloaded = load_ofs_directory(Path("out/briefs-ofs"), model="anthropic:claude-opus-5-5")
```

Security defaults:
- **Registry-only resolution (`allow_imports=False`)**: gates and methodologies resolve strictly from explicit `gates={...}` / `methodologies={...}` registries and the seven built-in core methodologies (`elephant_goldfish`, `compartmentalized_review`, `holdout_verification`, `adversarial_refinement`, `verification_before_completion`, `compound_learning`, `fresh_context_loop`). Only pass `allow_imports=True` for trusted manifests using dotted `module:attr` paths.
- **Contained path resolution**: all directory file references are validated inside the OFS root (`OFSPathError` on `..` traversal, absolute paths, or escaping symlinks).

### Single-File YAML Manifests (`ofs_version: "0.1"`)

For lightweight single-file `factory.yaml` specs, station workers use Pydantic AI's native `AgentSpec` (`Agent.from_spec()`), while Python gates, methodologies, and output formats sit under `x-pydantic-factory:`:

```python
from pydantic_ai_factory import Gate, Verdict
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

Use `parse_ofs_directory` / `compile_ofs_bundle` (for directories) or `parse_ofs` / `compile_ofs` (for single files) to inspect validated specs before compiling.
