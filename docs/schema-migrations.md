---
title: Schema migrations
description: How stored runs and artifacts carry a schema version, and how to upgrade older records as they are read.
---

# Schema migrations

Every stored run and artifact records the schema version it was saved in. When a store reads an older record, it can upgrade it one version at a time, as it reads. A record it cannot upgrade is refused with `StoreSchemaMismatch`, never read wrongly.

```python
from pydantic_ai_factory import SchemaRegistry

registry = SchemaRegistry(kind="run", target_version=2).register(
    1,
    2,
    lambda record: {**record, "tags": [*record.get("tags", []), "v2"]},
    description="tag upgraded runs",
)
upgraded = registry.upcast({"schema_version": 1, "tags": []})
print(upgraded["schema_version"], upgraded["tags"])
#> 2 ['v2']
```

## The versions

| Constant | Versions | Now |
|---|---|---|
| `RUN_SCHEMA_VERSION` | Each stored `Run`, in its `schema_version` field. | 1 |
| `ARTIFACT_SCHEMA_VERSION` | Each stored `Artifact`, in its `schema_version` field. | 1 |
| `SQLITE_SCHEMA_VERSION` | A `SQLiteStore` file, in SQLite's `user_version`. | 2 |
| `POSTGRES_SCHEMA_VERSION` | A `PostgresStore` database, in its `factory_schema_meta` table. | 1 |

`SQLiteStore` refuses a file with another version, and `PostgresStore` a database with a newer one. Both raise `StoreSchemaMismatch`, naming the versions.

## Upgrading records as they are read

A `SchemaRegistry` is a chain of steps, each a pure function from one version's record dict to the next. Every step goes up by exactly one version. `upcast` runs the steps from the record's version to `target_version`, on a copy.

`upcast` raises `StoreSchemaMismatch` when a record:

- is newer than `target_version`,
- has no step for one of the versions it must pass through, or
- has a step that raises or returns something other than a dict.

Pass registries to a store as `run_migrations=` and `artifact_migrations=`. `MemoryStore`, `LocalStore`, `SQLiteStore` and `PostgresStore` take both; `ObjectArtifactStore` takes `artifact_migrations=`. A run registry you pass replaces the built-in one, which upgrades version 0 runs to version 1.

An artifact is named by the digest of its content. So a store checks the digest against the stored body first, then upgrades a copy. The artifact keeps its original body, so `artifact.verify()` still passes.
