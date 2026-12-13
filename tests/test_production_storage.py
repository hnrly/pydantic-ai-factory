"""Tests for PostgresStore, ObjectArtifactStore, rich list_runs filters, and store.prune()."""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic_ai_harness.media import DiskMediaStore

from pydantic_ai_factory import (
    Artifact,
    ArtifactCorrupt,
    ArtifactNotFound,
    ArtifactStore,
    Factory,
    LocalStore,
    MemoryStore,
    Mission,
    ObjectArtifactStore,
    PruneResult,
    RunConflict,
    SQLiteStore,
    StationContext,
    station,
)
from pydantic_ai_factory.stores import PostgresStore, artifact_key_strategy

# ---------------------------------------------------------------------------
# In-memory asyncpg-compatible fake pool for deterministic PostgresStore tests
# ---------------------------------------------------------------------------


class _FakeTransaction:
    async def __aenter__(self) -> _FakeTransaction:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


class _FakePGConn:
    def __init__(self, state: _FakePGState) -> None:
        self._state = state

    def transaction(self) -> _FakeTransaction:
        return _FakeTransaction()

    async def execute(self, query: str, *args: Any) -> str:
        sql = " ".join(query.split())
        if sql.startswith("CREATE TABLE") or sql.startswith("CREATE INDEX"):
            self._state.ddl.append(sql)
            return "CREATE"
        if sql.startswith("INSERT INTO factory_schema_meta"):
            return "INSERT 0 1"
        if sql.startswith("INSERT INTO factory_artifacts"):
            digest, data = args
            self._state.artifacts.setdefault(str(digest), bytes(data))
            return "INSERT 0 1"
        if sql.startswith("DELETE FROM factory_artifacts"):
            for digest in args[0]:
                self._state.artifacts.pop(str(digest), None)
            return "DELETE"
        if sql.startswith("DELETE FROM factory_runs"):
            for run_id in args[0]:
                self._state.runs.pop(str(run_id), None)
            return "DELETE"
        raise AssertionError(f"Unexpected execute SQL: {sql}")

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any] | None:
        sql = " ".join(query.split())
        if sql.startswith("SELECT data FROM factory_artifacts"):
            data = self._state.artifacts.get(str(args[0]))
            return None if data is None else {"data": data}
        if sql.startswith("SELECT 1 FROM factory_artifacts"):
            return {"?column?": 1} if str(args[0]) in self._state.artifacts else None
        if sql.startswith("SELECT data FROM factory_runs WHERE run_id"):
            row = self._state.runs.get(str(args[0]))
            return None if row is None else {"data": row["data"]}
        if sql.startswith("INSERT INTO factory_runs"):
            (
                run_id,
                factory,
                outcome,
                revision,
                tenant,
                mission_id,
                tags_json,
                created_at,
                updated_at,
                data_text,
            ) = args
            if str(run_id) in self._state.runs:
                return None
            self._state.runs[str(run_id)] = {
                "run_id": str(run_id),
                "factory": str(factory),
                "outcome": str(outcome),
                "revision": int(revision),
                "tenant": tenant,
                "mission_id": mission_id,
                "tags": json.loads(tags_json),
                "created_at": created_at,
                "updated_at": updated_at,
                "data": data_text,
            }
            return {"run_id": str(run_id)}
        if sql.startswith("UPDATE factory_runs SET"):
            (
                run_id,
                factory,
                outcome,
                revision,
                tenant,
                mission_id,
                tags_json,
                updated_at,
                data_text,
                expected_rev,
            ) = args
            existing = self._state.runs.get(str(run_id))
            if existing is None or existing["revision"] != int(expected_rev):
                return None
            existing.update(
                {
                    "factory": str(factory),
                    "outcome": str(outcome),
                    "revision": int(revision),
                    "tenant": tenant,
                    "mission_id": mission_id,
                    "tags": json.loads(tags_json),
                    "updated_at": updated_at,
                    "data": data_text,
                }
            )
            return {"run_id": str(run_id)}
        raise AssertionError(f"Unexpected fetchrow SQL: {sql}")

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        sql = " ".join(query.split())
        if sql == "SELECT run_id, outcome, updated_at, data FROM factory_runs":
            return list(self._state.runs.values())
        if sql == "SELECT digest FROM factory_artifacts":
            return [{"digest": d} for d in self._state.artifacts]
        if sql == "SELECT digest, data FROM factory_artifacts":
            return [{"digest": d, "data": raw} for d, raw in self._state.artifacts.items()]
        if sql.startswith("SELECT data FROM factory_runs"):
            rows = list(self._state.runs.values())
            # Apply WHERE clauses matching the generated SQL parameters in order.
            arg_idx = 0
            if "outcome = ANY(" in sql:
                allowed = set(args[arg_idx])
                arg_idx += 1
                rows = [r for r in rows if r["outcome"] in allowed]
            if "factory = $" in sql:
                f_val = args[arg_idx]
                arg_idx += 1
                rows = [r for r in rows if r["factory"] == f_val]
            if "tenant = $" in sql:
                t_val = args[arg_idx]
                arg_idx += 1
                rows = [r for r in rows if r["tenant"] == t_val]
            if "mission_id = $" in sql:
                m_val = args[arg_idx]
                arg_idx += 1
                rows = [r for r in rows if r["mission_id"] == m_val]
            if "tags @>" in sql:
                req_tags = set(json.loads(args[arg_idx]))
                arg_idx += 1
                rows = [r for r in rows if req_tags.issubset(set(r["tags"]))]
            if "updated_at >" in sql:
                after = args[arg_idx]
                arg_idx += 1
                rows = [r for r in rows if r["updated_at"] > after]
            if "(updated_at, run_id) <" in sql:
                before_ts = args[arg_idx]
                before_id = args[arg_idx + 1]
                arg_idx += 2
                rows = [r for r in rows if (r["updated_at"], r["run_id"]) < (before_ts, before_id)]
            elif "updated_at <" in sql:
                before_ts = args[arg_idx]
                arg_idx += 1
                rows = [r for r in rows if r["updated_at"] < before_ts]
            limit = int(args[arg_idx])
            reverse = "ORDER BY updated_at DESC" in sql
            rows.sort(key=lambda r: (r["updated_at"], r["run_id"]), reverse=reverse)
            return [{"data": r["data"]} for r in rows[:limit]]
        raise AssertionError(f"Unexpected fetch SQL: {sql}")


class _FakePGState:
    def __init__(self) -> None:
        self.ddl: list[str] = []
        self.runs: dict[str, dict[str, Any]] = {}
        self.artifacts: dict[str, bytes] = {}


class _FakePGPool:
    def __init__(self) -> None:
        self.state = _FakePGState()
        self.closed = False

    @contextlib.asynccontextmanager
    async def acquire(self) -> AsyncGenerator[_FakePGConn]:
        yield _FakePGConn(self.state)

    async def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# Rich list_runs filters (tenant, tags, mission_id) & prune() across stores
# ---------------------------------------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["memory", "local", "sqlite", "postgres"])
async def test_rich_list_runs_filters_and_prune_across_all_stores(
    kind: str, tmp_path: Path
) -> None:
    store: Any
    if kind == "memory":
        store = MemoryStore()
    elif kind == "local":
        store = LocalStore(tmp_path / "local")
    elif kind == "sqlite":
        store = SQLiteStore(tmp_path / "factory.db")
    else:
        pool = _FakePGPool()
        store = PostgresStore(pool)
        await store.ensure_schema()
        assert len(pool.state.ddl) == 9

    @station
    async def echo(ctx: StationContext, prompt: str) -> str:
        return f"done:{prompt}"

    @station(approval=True)
    async def gated(ctx: StationContext, prompt: str) -> str:
        return f"wait:{prompt}"

    f_fast = Factory("fast", [echo])
    f_gate = Factory("gated", [gated])

    m_alpha = Mission("ship alpha", id="m-alpha")
    m_beta = Mission("ship beta", id="m-beta")

    r1 = await f_fast.run(
        m_alpha, store=store, run_id="r1", tenant="acme", tags=("prod", "nightly")
    )
    r2 = await f_fast.run(m_beta, store=store, run_id="r2", tenant="acme", tags=("staging",))
    r3 = await f_gate.run(
        m_alpha, store=store, run_id="r3", tenant="globex", tags=("prod", "urgent")
    )

    assert r1.tenant == "acme"
    assert r1.tags == ("prod", "nightly")
    assert r1.mission_id == "m-alpha"
    assert r3.outcome == "waiting"

    # Filter by tenant
    acme_runs = await store.list_runs(tenant="acme")
    assert {r.run_id for r in acme_runs} == {"r1", "r2"}

    # Filter by tags (subset match)
    prod_runs = await store.list_runs(tags=["prod"])
    assert {r.run_id for r in prod_runs} == {"r1", "r3"}
    nightly_prod = await store.list_runs(tags=["prod", "nightly"])
    assert [r.run_id for r in nightly_prod] == ["r1"]

    # Filter by mission_id
    alpha_runs = await store.list_runs(mission_id="m-alpha")
    assert {r.run_id for r in alpha_runs} == {"r1", "r3"}

    # Combined filters
    combo = await store.list_runs(tenant="acme", tags=["prod"], mission_id="m-alpha")
    assert [r.run_id for r in combo] == ["r1"]

    # Prune refuses active outcomes
    cutoff = datetime.now(UTC) + timedelta(seconds=10)
    with pytest.raises(ValueError, match="active runs"):
        await store.prune(older_than=cutoff, outcomes=("waiting",))

    # Dry-run reports counts without deleting anything
    dry = await store.prune(older_than=cutoff, dry_run=True)
    assert isinstance(dry, PruneResult)
    assert dry.dry_run is True
    assert dry.runs_deleted == 2  # r1 and r2; r3 is waiting and protected!
    assert len(await store.list_runs()) == 3

    # Real prune removes terminal r1 & r2, preserves active r3 and r3's artifacts!
    pruned = await store.prune(older_than=cutoff)
    assert pruned.dry_run is False
    assert pruned.runs_deleted == 2
    assert pruned.artifacts_deleted >= 1
    remaining = await store.list_runs()
    assert [r.run_id for r in remaining] == ["r3"]
    assert await store.exists(r3.input_ref)
    assert r3.mission_ref is not None
    assert await store.exists(r3.mission_ref)
    assert not await store.exists(r2.output_ref)  # type: ignore[arg-type]


@pytest.mark.anyio
async def test_postgres_store_cas_and_object_artifact_store_composition(tmp_path: Path) -> None:
    # ObjectArtifactStore over Harness DiskMediaStore
    disk = DiskMediaStore(tmp_path / "media", key_strategy=artifact_key_strategy)
    obj_store: ArtifactStore = ObjectArtifactStore(disk)

    art = Artifact.create("hello object store")
    ref = await obj_store.put(art)
    assert await obj_store.exists(ref)
    loaded = await obj_store.get(ref, str)
    assert loaded.payload == "hello object store"

    missing = Artifact.create("never stored").ref
    assert not await obj_store.exists(missing)
    with pytest.raises(ArtifactNotFound):
        await obj_store.get(missing, str)

    # Corruption detection via decode_artifact
    for file in (tmp_path / "media").glob("*.json"):
        file.write_bytes(b'{"corrupt": true}')
    with pytest.raises(ArtifactCorrupt):
        await obj_store.get(ref, str)

    # Pair PostgresStore (runs) with ObjectArtifactStore (artifacts)
    clean_obj = ObjectArtifactStore(
        DiskMediaStore(tmp_path / "media2", key_strategy=artifact_key_strategy)
    )
    pool = _FakePGPool()
    pg = PostgresStore(pool, artifact_store=clean_obj)
    await pg.ensure_schema()

    @station
    async def step(ctx: StationContext, prompt: str) -> str:
        return f"pg:{prompt}"

    factory = Factory("pg-s3", [step])
    run = await factory.run("test", store=pg, run_id="pg-1", tenant="t1", tags=("s3",))
    assert run.outcome == "passed"
    assert run.output == "pg:test"
    assert run.output_ref is not None
    assert await clean_obj.exists(run.output_ref)
    assert pool.state.artifacts == {}  # artifacts went to ObjectArtifactStore, not Postgres!

    # Compare-and-swap conflict checks
    with pytest.raises(RunConflict):
        await pg.put_run(run, replaces=None)
    stale = run.model_copy(update={"revision": run.revision + 5})
    with pytest.raises(RunConflict):
        await pg.put_run(run, replaces=stale)


@pytest.mark.anyio
async def test_object_artifact_store_s3_round_trip_with_harness_s3_media_store() -> None:
    bucket_objects: dict[str, bytes] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        key = request.url.path
        if request.method == "PUT":
            assert "authorization" in {k.lower() for k in request.headers}
            bucket_objects[key] = request.content
            return httpx2.Response(200)
        if request.method == "GET":
            data = bucket_objects.get(key)
            if data is None:
                return httpx2.Response(404)
            return httpx2.Response(200, content=data)
        if request.method == "HEAD":
            return httpx2.Response(200 if key in bucket_objects else 404)
        return httpx2.Response(405)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        store = ObjectArtifactStore.s3(
            bucket="factory-artifacts",
            endpoint="https://s3.example.test",
            region="us-east-1",
            access_key_id="AKIAEXAMPLE",
            secret_access_key="secret-example",
            key_prefix="prod/",
            client=client,
        )
        art = Artifact.create({"plan": "ship 0.4.0"})
        ref = await store.put(art)
        assert any(k.endswith(".json") and "/prod/" in k for k in bucket_objects)
        assert await store.exists(ref)
        fetched = await store.get(ref, dict[str, str])
        assert fetched.payload == {"plan": "ship 0.4.0"}

        missing = Artifact.create("missing").ref
        assert not await store.exists(missing)
        with pytest.raises(ArtifactNotFound):
            await store.get(missing, str)
