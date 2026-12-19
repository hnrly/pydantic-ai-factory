---
title: Runtimes
description: Run factories in-process with StepPersistence, or durably with DBOSRuntime or TemporalRuntime.
---

# Runtimes & Local Crash Recovery

A `Factory` is frozen declaration data: it never imports a workflow engine or holds live worker state. How a factory executes is chosen at call time through a `FactoryRuntime`.

## `InProcessRuntime` and `StepPersistence`

By default, `Factory.run(...)` uses `InProcessRuntime()`, which runs stations in the current process and saves the `Run` record after every station boundary.

For zero-engine local crash recovery — surviving a killed process mid-station without running DBOS or Temporal — pass a Pydantic AI Harness `StepStore` (`FileStepStore` or `SqliteStepStore`) to `InProcessRuntime`:

```python test="skip"
from pydantic_ai_harness.step_persistence import SqliteStepStore
from pydantic_ai_factory import InProcessRuntime, SQLiteStore

store = SQLiteStore("factory.db")
runtime = InProcessRuntime(step_store=SqliteStepStore(database="steps.db"))

run = await factory.run("Build feature X", store=store, runtime=runtime)
```

Every `ctx.run_agent(...)` call receives a native `StepPersistence` capability from `pydantic_ai_harness.step_persistence`, keyed deterministically by `(run_id, station, attempt, call_index, agent_name)`.

If the process dies mid-station, call `await runtime.recover(factory, run_id, store=store)` after restart:

1. Completed stations are never re-run — execution resumes at the saved `run.station`.
2. Settled agent turns persisted in `step_store` are restored via `continue_run()` before the interrupted agent call continues.
3. If an interrupted tool call left an unresolved tool effect, recovery raises `UnresolvedToolEffectsError` unless you explicitly opt in with `allow_interrupted=True` (for idempotent tools).

## `DBOSRuntime` (`[dbos]` extra)

Install the `[dbos]` extra for durable execution backed by DBOS (Postgres or SQLite system database, zero separate broker) composing natively with Pydantic AI's `DBOSDurability`:

```bash
pip install "pydantic-ai-factory[dbos]"
```

```python test="skip"
from dbos import DBOS, DBOSConfig
from pydantic_ai_factory import SQLiteStore
from pydantic_ai_factory.runtime import DBOSRuntime, register_dbos_factory

store = SQLiteStore("factory.db")
register_dbos_factory(factory, store)

DBOS(config=DBOSConfig(name="my-factory", system_database_url="sqlite:///dbos.sqlite"))
DBOS.launch()

runtime = DBOSRuntime()
run = await factory.run("Build feature X", store=store, runtime=runtime)
```

- Each factory run executes inside a DBOS workflow (`factory:<name>:<run_id>`) using JSON-serialisable workflow inputs.
- Register factories and stores at process startup with `register_dbos_factory(factory, store)` before calling `DBOS.launch()` so DBOS workflows recovered after a process restart resolve them by `factory.name` without process-local bindings.
- Every `ctx.run_agent(...)` call automatically receives Pydantic AI's `DBOSDurability` unless the agent already carries a durability capability.
- `await runtime.start_durable(...)` launches a workflow that suspends on `DBOS.recv_async()` when a station waits for a human and wakes immediately when `await runtime.resume(...)` delivers the `Answer` via `DBOS.send_async()`.

## `TemporalRuntime` (`[temporal]` extra)

Install the `[temporal]` extra for durable execution backed by Temporal, composing natively with Pydantic AI's `TemporalDurability`, `PydanticAIPlugin`, and `AgentPlugin`:

```bash
pip install "pydantic-ai-factory[temporal]"
```

```python test="skip"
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
    run = await factory.run("Build feature X", store=store, runtime=runtime)
```

- Each factory run maps to one workflow-level `FactoryRunWorkflow` (`factory:<name>:<run_id>`), running `run_factory`, `recover_factory`, and `resume_factory` directly in workflow code while routing `Store` I/O through deterministic Temporal activities. Only lightweight `ArtifactRef` handles flow through Temporal workflow history; full artifact payloads are read and written directly via the worker's registered `ArtifactStore`.
- Register factories and stores on the worker at startup with `register_temporal_factory(factory, store)` so workflow executions and activities resolve them by `factory.name` without process-local caller bindings. Pass `workflow_runner=...` to `runtime.worker(...)` to override the default `UnsandboxedWorkflowRunner`.
- `await runtime.start_durable(...)` suspends on human `Waiting` pauses and accepts answers via Temporal signals (`answer` / `runtime.signal_answer(...)`) or synchronous updates (`submit_answer` / `runtime.resume(...)`), supports cooperative cancellation via the `cancel` signal, and exposes live workflow state via the `status` query. Only permanent answer-validation errors (`ApprovalRefused`, `RunConflict`, `ValidationError`, `ValueError`) are recorded as answer rejections; transient activity or network failures propagate to Temporal for retry.
- Agents carrying `TemporalDurability` dispatch model requests and tool calls as native Pydantic AI Temporal activities and register automatically through `TemporalRuntime.worker_plugins(*agents)` (`PydanticAIPlugin` + `AgentPlugin`). Pass `data_converter=TemporalRuntime.data_converter()` (or `plugins=[PydanticAIPlugin()]`) when connecting the Temporal client.

## Durable capability checks

Durable runtimes call `check_durable_capabilities(factory)` before starting work so any agent capability declaring `durable_unsupported_reason` fails fast with `DurableCapabilityError` rather than mid-workflow.
