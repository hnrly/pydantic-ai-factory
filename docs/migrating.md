---
title: Migrating from 0.2.0 to 1.0
description: How to upgrade a factory, its stores, and its extras from 0.2.0 to the 0.9.0-rc / 1.0.0 release candidate.
---

# Migrating from 0.2.0 to 1.0

This guide covers every breaking change, package addition, and operational upgrade step between `0.2.0` and the `0.9.0-rc` / `1.0.0` release candidate.

## Distributions and extras

Pydantic AI Factory ships as three version-locked distributions in one workspace, with optional extras on the core package so you install only what you run:

| Install target | What it provides |
|---|---|
| `pydantic-ai-factory` | Generic core: stations, gates, methodologies, `Factory`, `VersionedFactory`, `MemoryStore`, `LocalStore`, `SQLiteStore`, `SecretRedactor`. |
| `pydantic-ai-factory[software]` | Thin meta-extra pinning `pydantic-ai-factory-software` (Design, Build, Quality, Release stations, workspaces, presets, `factory` CLI). |
| `pydantic-ai-factory[evals]` | Thin meta-extra pinning `pydantic-ai-factory-evals` (replay benchmarks, Pareto frontier, continuous production scorers, `PaperCutCollector`). |
| `pydantic-ai-factory[postgres]` | `PostgresStore` backed by `asyncpg` (JSONB runs, indexed filters, CAS `put_run`, `prune()`, schema locks). |
| `pydantic-ai-factory[s3]` | `ObjectArtifactStore` composing with Pydantic AI Harness `S3MediaStore` (S3, R2, GCS). |
| `pydantic-ai-factory[dbos]` | `DBOSRuntime` durable execution on DBOS (Postgres or SQLite, zero broker). |
| `pydantic-ai-factory[temporal]` | `TemporalRuntime` durable execution on Temporal (workflows, activities, signals, updates, queries). |
| `pydantic-ai-factory[web]` | Board 1.0 (`board_app`, live SSE updates, RBAC, cost badges, default secret redaction) and FastAPI `trigger_router`. |
| `pydantic-ai-factory[ofs]` | Open Factory Spec `v0.1` YAML loader, compiler, and exporter (`pydantic_ai_factory.ofs`). |
| `pydantic-ai-factory[coder]` | Pydantic AI Harness `Coder` capability for file editing and shell tools. |

## Breaking changes since 0.2.0

### 1. `RunOutcome`: `"did_not_run"` is now `"errored"`

In `0.2.0`, a run that stopped on a station error or was abandoned carried `outcome == "did_not_run"`. In `0.9.0-rc` / `1.0.0`, `RunOutcome` (along with `Outcome.outcome` and Board `CardState`) uses `"errored"`, while `StationOutcome` keeps `"did_not_run"` for individual stations that did not execute.

- Update any code checking `run.outcome == "did_not_run"` to check `run.outcome == "errored"`.
- Existing stored runs from `0.2.0` do **not** require a manual rewrite: `DEFAULT_RUN_MIGRATIONS` automatically upcasts legacy `v0` runs with `"did_not_run"` to `v1` `"errored"` on read, and `SQLiteStore` / `PostgresStore` include legacy `"did_not_run"` rows when you filter by `outcome="errored"`.

### 2. Evaluation framework distribution

`pydantic-ai-factory-evals` is a standalone distribution imported as `pydantic_ai_factory_evals`. Install it directly or via `pip install "pydantic-ai-factory[evals]"`.

## Key additions to adopt

### Schema locks and custom upcasters

Stored `Run` and `Artifact` records carry explicit `schema_version` fields (`RUN_SCHEMA_VERSION = 1`, `ARTIFACT_SCHEMA_VERSION = 1`), and `SQLiteStore` (`SQLITE_SCHEMA_VERSION = 2`) and `PostgresStore` (`POSTGRES_SCHEMA_VERSION = 1`) expose `.schema_version()` and `.migrate()`. Unknown or future schema versions raise `StoreSchemaMismatch` instead of being misread silently.

```python
from pydantic_ai_factory import (
    DEFAULT_ARTIFACT_MIGRATIONS,
    DEFAULT_RUN_MIGRATIONS,
    RUN_SCHEMA_VERSION,
    ARTIFACT_SCHEMA_VERSION,
)

assert RUN_SCHEMA_VERSION == 1
assert ARTIFACT_SCHEMA_VERSION == 1
assert DEFAULT_RUN_MIGRATIONS.target_version == 1
assert DEFAULT_ARTIFACT_MIGRATIONS.target_version == 1
```

See [Stores](stores.md#schema-versioning-and-migrations) for registering custom `SchemaMigration` steps.

### Zero-downtime factory rollouts with `VersionedFactory`

When you change a factory's shape while runs are waiting on human approvals, wrap the new and previous factories in `VersionedFactory(current=v2, previous=(v1,))`. New runs start on `v2`, while `resume()`, `check()`, and `abandon()` route each in-flight run to its pinned `factory_digest`. Call `await versioned.drain_status(store)` to check when an older version has zero active runs and can be retired. See [Factories](factories.md#draining-versioned-factories).

### Budgets, checkpoints, and structured control flow

- **`Checkpoint(when=..., approvers=..., reason=...)`**: conditional plain-code human sign-offs on any station (`approval=True` remains shorthand for `Checkpoint()`).
- **`Budget` and `BudgetGuard`**: per-run token, cost, request, and wall-clock caps with Explore -> Wrap-up -> Submit-only phases and `Run.usage` USD accounting.
- **Control flow**: `Route` for statically-validated forward branching, `Parallel` for concurrent fan-out/fan-in, and `Factory.as_station()` for nested sub-factories.

### Durable runtimes and crash recovery

- **`InProcessRuntime(step_store=...)`**: local crash recovery backed by Pydantic AI Harness `StepPersistence` (`recover_run`).
- **`DBOSRuntime`** (`[dbos]`) and **`TemporalRuntime`** (`[temporal]`): durable execution composed on Pydantic AI's `DBOSDurability` and `TemporalDurability`. See [Runtime](runtime.md).

### Security hardening and secret redaction

- OpenTelemetry span attributes and error messages redact common credentials automatically via `DEFAULT_REDACTOR`.
- `board_app(..., redactor=DEFAULT_REDACTOR)` redacts secrets from Board API and SSE responses by default; pass `redactor=None` only for local raw debugging.
- Call `install_log_redaction()` at process start to scrub Python log records, and `redact_artifact(artifact)` before exporting artifacts externally. See [Operating a factory](operating.md#security-hardening-and-secret-redaction).

## Upgrade checklist

1. Pin all workspace packages to the same version (`pydantic-ai-factory`, plus `[software]` / `[evals]` if used) and install any new extras you need (`[postgres]`, `[s3]`, `[dbos]`, `[temporal]`, `[web]`, `[ofs]`).
2. Replace `run.outcome == "did_not_run"` checks with `run.outcome == "errored"`.
3. Run `store.migrate()` on `SQLiteStore` or `await store.migrate()` on `PostgresStore` during deployment startup to verify schema compatibility.
4. Wrap rolling factory shape changes in `VersionedFactory` and wait for `drain_status(store)` to report `can_retire=True` before removing old versions.
5. Enable `install_log_redaction()` in production workers and run `uv run python scripts/load_test.py --runs 100 --concurrency 25 --store sqlite` to verify concurrency and lock isolation on your target environment.
