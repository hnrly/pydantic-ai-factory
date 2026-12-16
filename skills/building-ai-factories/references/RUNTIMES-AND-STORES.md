# Runtimes & Stores

A `Factory` holds no execution engine or live state. Choose the `Store` and `FactoryRuntime` at call time.

## Choosing a `Store`

Every store saves content-addressed `Artifact` records and `Run` records using compare-and-swap (`RunConflict` on concurrent writes), supports `list_runs` filters (`outcome`, `factory`, `tenant`, `tags`, `goal_id`, `updated_after`, `updated_before`), schema migrations (`v1`), and `prune()` (preserving active runs and referenced artifacts).

| Store | Install extra | Use for |
|---|---|---|
| `MemoryStore()` | Core | Unit tests and ephemeral scripts. |
| `LocalStore(path)` | Core | Single-machine workflows or shared filesystem. |
| `SQLiteStore(path)` | Core | Single-node service (web board + worker process). |
| `PostgresStore(dsn, ...)` | `[postgres]` | Multi-worker production deployments (JSONB + indexed filters). |
| `ObjectArtifactStore(media_store)` | `[s3]` | Offloading large artifacts to S3 / R2 / GCS via Harness `S3MediaStore`. |

```python
from pydantic_ai_factory import SQLiteStore

store = SQLiteStore("factory.db")
run = factory.run_sync("Build report", store=store, tenant="acme", tags=("q4",))
waiting = store.list_runs_sync(outcome="waiting", tenant="acme", order="oldest")
```

## Choosing a `FactoryRuntime`

### 1. `InProcessRuntime` + Local Crash Recovery (`StepPersistence`)

Default runtime for `Factory.run(...)`. Pass a Pydantic AI Harness `StepStore` (`SqliteStepStore` or `FileStepStore`) to survive mid-station crashes without DBOS or Temporal:

```python
from pydantic_ai_harness.step_persistence import SqliteStepStore
from pydantic_ai_factory import InProcessRuntime, SQLiteStore

store = SQLiteStore("factory.db")
runtime = InProcessRuntime(step_store=SqliteStepStore(database="steps.db"))

run = await factory.run("Process batch", store=store, runtime=runtime)

# After a crash mid-station:
recovered = await runtime.recover(factory, run.run_id, store=store)
```

If an interrupted tool call left an unresolved side effect, recovery raises `UnresolvedToolEffectsError` unless you opt in with `allow_interrupted=True` (for idempotent tools).

### 2. `DBOSRuntime` (`[dbos]` extra)

Durable workflows on Postgres or SQLite with zero separate broker, composing natively with Pydantic AI `DBOSDurability`:

```python
from dbos import DBOS, DBOSConfig
from pydantic_ai_factory import SQLiteStore
from pydantic_ai_factory.runtime import DBOSRuntime, register_dbos_factory

DBOS(config=DBOSConfig(name="my-factory", system_database_url="sqlite:///dbos.sqlite"))
DBOS.launch()

store = SQLiteStore("factory.db")
register_dbos_factory(factory, store)  # startup registry keyed by factory.name

runtime = DBOSRuntime()
run = await factory.run("Ship release", store=store, runtime=runtime)
```

- Register factories and stores at startup with `register_dbos_factory(factory, store)` (and `unregister_dbos_factory(factory.name)` for teardown) so DBOS workflows and `DBOSSignalSink` recover cleanly across process restarts with JSON-serialisable workflow inputs.
- `await runtime.start_durable(...)` suspends on `DBOS.recv_async()` at human `Waiting` pauses and resumes immediately when `await runtime.resume(...)` delivers the `Answer` via `DBOS.send_async()`.
- Use `runtime.as_dispatcher(factory, store=store)` to back `board_app` or `trigger_router`.

### 3. `TemporalRuntime` (`[temporal]` extra)

Workflow-level durable execution via `FactoryRunWorkflow` (`factory:<name>:<run_id>`), composing natively with Pydantic AI `TemporalDurability`, `PydanticAIPlugin`, and `AgentPlugin`:

```python
from temporalio.client import Client
from pydantic_ai_factory import SQLiteStore
from pydantic_ai_factory.runtime import TemporalRuntime, register_temporal_factory

client = await Client.connect(
    "localhost:7233",
    data_converter=TemporalRuntime.data_converter(),
)
store = SQLiteStore("factory.db")
register_temporal_factory(factory, store)

runtime = TemporalRuntime(client=client)
async with runtime.worker(agents=[my_durable_agent]):
    run = await factory.run("Ship release", store=store, runtime=runtime)
```

- `await runtime.start_durable(...)` pauses on human `Waiting` checkpoints and accepts answers via Temporal signals (`answer` / `runtime.signal_answer(...)`) or synchronous updates (`submit_answer` / `runtime.resume(...)`), cooperative `cancel` signals, and live `status` queries.
- Register factories and stores on the worker at startup with `register_temporal_factory(factory, store)` so replay never depends on caller-local bindings. Artifact payloads are offloaded via the worker's `ArtifactStore` (passing lightweight `ArtifactRef` handles through workflow history), and `runtime.worker(..., workflow_runner=...)` accepts a custom Temporal workflow runner.

## Durable Capability Preflight

Durable runtimes automatically run `check_durable_capabilities(factory)` before starting. Any agent capability declaring `durable_unsupported_reason` fails fast with `DurableCapabilityError` instead of crashing mid-workflow.
