"""Tests for the v1 schema lock and pure upcaster framework across all stores."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from pydantic_ai_harness.media import DiskMediaStore

from pydantic_ai_factory import (
    ARTIFACT_SCHEMA_VERSION,
    DEFAULT_ARTIFACT_MIGRATIONS,
    DEFAULT_RUN_MIGRATIONS,
    POSTGRES_SCHEMA_VERSION,
    RUN_SCHEMA_VERSION,
    SQLITE_SCHEMA_VERSION,
    Artifact,
    ArtifactCorrupt,
    ArtifactRef,
    Factory,
    LocalStore,
    MemoryStore,
    ObjectArtifactStore,
    Run,
    SchemaRegistry,
    SQLiteStore,
    StationContext,
    StoreSchemaMismatch,
    station,
)
from pydantic_ai_factory.artifacts import encode_artifact
from pydantic_ai_factory.stores import (
    PostgresStore,
    decode_artifact_migrated,
    decode_run,
    encode_run,
)


class _Note(BaseModel):
    title: str
    body: str


class _UndefinedTableError(Exception):
    sqlstate = "42P01"


class _FakePGConn:
    def __init__(self, state: dict[str, Any]) -> None:
        self._state = state

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncGenerator[_FakePGConn, None]:
        yield self

    async def execute(self, query: str, *args: Any) -> str:
        sql = " ".join(query.split())
        if sql.startswith("CREATE TABLE IF NOT EXISTS factory_schema_meta"):
            self._state["meta_table_exists"] = True
            return "CREATE"
        if sql.startswith("INSERT INTO factory_schema_meta"):
            self._state["meta_table_exists"] = True
            self._state.setdefault("schema_version", POSTGRES_SCHEMA_VERSION)
            return "INSERT 0 1"
        if sql.startswith("INSERT INTO factory_artifacts"):
            digest, data = args
            self._state["artifacts"].setdefault(digest, data)
            return "INSERT 0 1"
        return "OK"

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any] | None:
        sql = " ".join(query.split())
        if "FROM factory_schema_meta" in sql:
            if not self._state.get("meta_table_exists"):
                raise _UndefinedTableError('relation "factory_schema_meta" does not exist')
            version = self._state.get("schema_version")
            return None if version is None else {"version": version}
        if "FROM factory_artifacts WHERE digest = $1" in sql:
            data = self._state["artifacts"].get(args[0])
            return None if data is None else {"data": data}
        if "FROM factory_runs WHERE run_id = $1" in sql:
            data = self._state["runs"].get(args[0])
            return None if data is None else {"data": data}
        return None

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        return [{"data": data} for data in self._state["runs"].values()]


class _FakePGPool:
    def __init__(self) -> None:
        self.state: dict[str, Any] = {"artifacts": {}, "runs": {}}

    @contextlib.asynccontextmanager
    async def acquire(self) -> AsyncGenerator[_FakePGConn, None]:
        yield _FakePGConn(self.state)

    async def close(self) -> None:
        return None


def _sample_run() -> Run:
    @station
    async def echo(ctx: StationContext, text: str) -> str:
        return text.upper()

    factory = Factory("demo", [echo])
    return factory.run_sync("hello", store=MemoryStore())


async def _sample_run_async() -> Run:
    @station
    async def echo(ctx: StationContext, text: str) -> str:
        return text.upper()

    factory = Factory("demo", [echo])
    return await factory.run("hello", store=MemoryStore())


def test_v1_schema_constants_are_locked() -> None:
    assert RUN_SCHEMA_VERSION == 1
    assert ARTIFACT_SCHEMA_VERSION == 1
    assert SQLITE_SCHEMA_VERSION == 2
    assert POSTGRES_SCHEMA_VERSION == 1
    assert DEFAULT_RUN_MIGRATIONS.target_version == 1
    assert DEFAULT_ARTIFACT_MIGRATIONS.target_version == 1
    assert DEFAULT_RUN_MIGRATIONS.can_migrate(0)
    assert DEFAULT_RUN_MIGRATIONS.can_migrate(1)
    assert not DEFAULT_RUN_MIGRATIONS.can_migrate(2)


def test_run_records_carry_v1_schema_version_on_encode_and_decode() -> None:
    run = _sample_run()
    assert run.schema_version == 1
    raw = encode_run(run)
    payload = json.loads(raw)
    assert payload["schema_version"] == 1
    loaded = decode_run(raw)
    assert loaded.schema_version == 1
    assert loaded.run_id == run.run_id


def test_default_run_upcaster_upgrades_legacy_v0_did_not_run_outcome() -> None:
    run = _sample_run()
    raw = json.loads(encode_run(run))
    raw.pop("schema_version", None)
    raw["outcome"] = "did_not_run"
    raw["finished"] = False
    raw["output_ref"] = None
    raw["output"] = None
    raw["station"] = None
    raw["stopped_at"] = "echo"

    upgraded = decode_run(json.dumps(raw).encode("utf-8"))
    assert upgraded.schema_version == 1
    assert upgraded.outcome == "errored"


def test_future_run_schema_version_raises_store_schema_mismatch() -> None:
    run = _sample_run()
    raw = json.loads(encode_run(run))
    raw["schema_version"] = RUN_SCHEMA_VERSION + 1

    with pytest.raises(StoreSchemaMismatch, match="another version"):
        decode_run(json.dumps(raw).encode("utf-8"))


def test_multi_step_schema_registry_upcasts_in_order() -> None:
    def step_1_to_2(record: dict[str, Any]) -> dict[str, Any]:
        record["tags"] = [*record.get("tags", []), "migrated-v2"]
        return record

    def step_2_to_3(record: dict[str, Any]) -> dict[str, Any]:
        record["tags"] = [*record.get("tags", []), "migrated-v3"]
        return record

    registry = (
        SchemaRegistry(kind="run", target_version=3)
        .register(1, 2, step_1_to_2, description="add v2 tag")
        .register(2, 3, step_2_to_3, description="add v3 tag")
    )
    assert registry.can_migrate(1)
    assert registry.can_migrate(2)
    assert registry.can_migrate(3)
    assert not registry.can_migrate(0)

    result = registry.upcast({"schema_version": 1, "tags": []})
    assert result["schema_version"] == 3
    assert result["tags"] == ["migrated-v2", "migrated-v3"]

    with pytest.raises(StoreSchemaMismatch, match="no run schema migration"):
        registry.upcast({"schema_version": 0, "tags": []})


def test_artifact_upcaster_verifies_original_digest_before_migrating() -> None:
    # Build a stored artifact whose payload uses a legacy key ("summary") instead of "body".
    legacy_artifact = Artifact.create(
        {"title": "Spec", "summary": "Legacy field"},
        type="_Note",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    stored_bytes = encode_artifact(legacy_artifact)

    # Corrupting the stored bytes must still fail with ArtifactCorrupt before upcasting.
    tampered = stored_bytes.replace(b"Legacy field", b"Tampered txt")
    with pytest.raises(ArtifactCorrupt):
        decode_artifact_migrated(legacy_artifact.ref, tampered, _Note)

    def upcast_note(body: dict[str, Any]) -> dict[str, Any]:
        payload = dict(body["payload"])
        if "summary" in payload and "body" not in payload:
            payload["body"] = payload.pop("summary")
        body["payload"] = payload
        return body

    # Simulate a future target_version=2 upcaster reading a v1 artifact.
    registry = SchemaRegistry(kind="artifact", target_version=2).register(
        1, 2, upcast_note, description="rename summary to body"
    )
    loaded = decode_artifact_migrated(legacy_artifact.ref, stored_bytes, _Note, registry=registry)
    assert loaded.payload == _Note(title="Spec", body="Legacy field")
    assert loaded.schema_version == 2
    # Immutable digest verification still succeeds against the original stored body.
    loaded.verify()


@pytest.mark.anyio
async def test_sqlite_store_upcasts_stored_runs_and_artifacts_and_locks_schema(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "factory.db"
    store = SQLiteStore(db_path)
    assert store.schema_version() == 0
    assert store.migrate() == SQLITE_SCHEMA_VERSION
    assert store.schema_version() == SQLITE_SCHEMA_VERSION

    # Seed a legacy v0 run directly into SQLite and verify SQLiteStore upcasts it on read.
    run = await _sample_run_async()
    legacy_run = json.loads(encode_run(run))
    legacy_run["schema_version"] = 0
    legacy_run["outcome"] = "did_not_run"
    legacy_run["finished"] = False
    legacy_run["output_ref"] = None
    legacy_run["output"] = None
    legacy_run["station"] = None
    legacy_run["stopped_at"] = "echo"

    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO runs (run_id, factory, outcome, revision, created_at, updated_at, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                run.run_id,
                run.factory,
                "did_not_run",
                run.revision,
                "2026-01-01T00:00:00.000000Z",
                "2026-01-01T00:00:00.000000Z",
                json.dumps(legacy_run).encode("utf-8"),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    loaded = await store.get_run(run.run_id)
    assert loaded.schema_version == 1
    assert loaded.outcome == "errored"

    errored = await store.list_runs(outcome="errored")
    assert [r.run_id for r in errored] == [run.run_id]
    assert errored[0].outcome == "errored"


@pytest.mark.anyio
async def test_postgres_store_locks_schema_version_and_upcasts_runs() -> None:
    pool = _FakePGPool()
    store = PostgresStore(pool)
    assert await store.schema_version() == 0
    assert await store.migrate() == POSTGRES_SCHEMA_VERSION
    assert await store.schema_version() == POSTGRES_SCHEMA_VERSION

    # Seed a legacy v0 run into PostgresStore and verify upcast on get_run and list_runs.
    run = await _sample_run_async()
    legacy_run = json.loads(encode_run(run))
    legacy_run["schema_version"] = 0
    legacy_run["outcome"] = "did_not_run"
    legacy_run["finished"] = False
    legacy_run["output_ref"] = None
    legacy_run["output"] = None
    legacy_run["station"] = None
    legacy_run["stopped_at"] = "echo"
    pool.state["runs"][run.run_id] = json.dumps(legacy_run)

    loaded = await store.get_run(run.run_id)
    assert loaded.schema_version == 1
    assert loaded.outcome == "errored"

    listed = await store.list_runs()
    assert len(listed) == 1
    assert listed[0].outcome == "errored"

    # A future Postgres schema version is refused by migrate().
    pool.state["schema_version"] = POSTGRES_SCHEMA_VERSION + 1
    with pytest.raises(StoreSchemaMismatch, match="schema version"):
        await store.migrate()


@pytest.mark.anyio
async def test_object_artifact_store_applies_artifact_upcaster(tmp_path: Path) -> None:
    legacy = Artifact.create({"title": "RFC", "summary": "Stored in S3"}, type="_Note")
    media = DiskMediaStore(tmp_path / "media")

    def upcast_note(body: dict[str, Any]) -> dict[str, Any]:
        payload = dict(body["payload"])
        payload["body"] = payload.pop("summary")
        body["payload"] = payload
        return body

    registry = SchemaRegistry(kind="artifact", target_version=2).register(1, 2, upcast_note)
    store = ObjectArtifactStore(media, artifact_migrations=registry)
    await store.put(legacy)

    loaded = await store.get(legacy.ref, _Note)
    assert loaded.payload == _Note(title="RFC", body="Stored in S3")
    loaded.verify()

    # Newly written v2 artifacts stamp schema_version=2 and bypass the v1->v2 upcaster.
    modern = Artifact.create(_Note(title="RFC2", body="Already v2"), schema_version=2)
    await store.put(modern)
    loaded_modern = await store.get(modern.ref, _Note)
    assert loaded_modern.payload == _Note(title="RFC2", body="Already v2")
    assert loaded_modern.schema_version == 2
    loaded_modern.verify()


@pytest.mark.anyio
async def test_local_store_upcasts_legacy_v0_run(tmp_path: Path) -> None:
    store = LocalStore(tmp_path)
    run = await _sample_run_async()
    legacy = json.loads(encode_run(run))
    legacy["schema_version"] = 0
    legacy["outcome"] = "did_not_run"
    legacy["finished"] = False
    legacy["output_ref"] = None
    legacy["output"] = None
    legacy["station"] = None
    legacy["stopped_at"] = "echo"

    path = store.run_path_for(run.run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(legacy), encoding="utf-8")

    loaded = await store.get_run(run.run_id)
    assert loaded.schema_version == 1
    assert loaded.outcome == "errored"


def test_artifact_future_schema_version_raises_store_schema_mismatch() -> None:
    art = Artifact.create("hello")
    raw = json.loads(encode_artifact(art))
    raw["schema_version"] = ARTIFACT_SCHEMA_VERSION + 1
    # Recompute a valid digest for the future-version body so verify_body passes first.
    from pydantic_ai_factory.artifacts._artifact import body_digest

    body = {k: v for k, v in raw.items() if k != "ref"}
    future_ref = ArtifactRef(type=art.ref.type, digest=body_digest(art.ref.type, body))
    raw["ref"] = future_ref.model_dump(mode="json")

    with pytest.raises(StoreSchemaMismatch, match="another version"):
        decode_artifact_migrated(future_ref, json.dumps(raw).encode("utf-8"), str)
