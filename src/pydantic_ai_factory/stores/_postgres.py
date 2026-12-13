"""Production Postgres :class:`Store` with JSONB runs, indexed filters, CAS, and ``prune()``."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any, Literal, Protocol, TypeVar, runtime_checkable

from ..artifacts import (
    Artifact,
    ArtifactNotFound,
    ArtifactRef,
    ArtifactStore,
    encode_artifact,
)
from ..factory import PruneResult, Run, RunConflict, RunNotFound, RunOutcome
from ._migrations import (
    POSTGRES_SCHEMA_VERSION,
    SchemaRegistry,
    StoreSchemaMismatch,
    decode_artifact_migrated,
)
from ._stores import (
    DEFAULT_PRUNE_OUTCOMES,
    SyncReads,
    decode_run,
    encode_run,
    expand_referenced_digests,
    parse_listing,
    referenced_digests,
    validate_prune_args,
)

PayloadT = TypeVar("PayloadT")


@runtime_checkable
class _AsyncPGConnection(Protocol):
    async def execute(self, query: str, *args: Any) -> str: ...
    async def fetch(self, query: str, *args: Any) -> list[Any]: ...
    async def fetchrow(self, query: str, *args: Any) -> Any: ...
    def transaction(self) -> Any: ...


@runtime_checkable
class _AsyncPGPool(Protocol):
    def acquire(self) -> Any: ...
    async def close(self) -> None: ...


_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS factory_schema_meta (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        version INTEGER NOT NULL
    )
    """,
    f"""
    INSERT INTO factory_schema_meta (id, version)
    VALUES (1, {POSTGRES_SCHEMA_VERSION})
    ON CONFLICT (id) DO NOTHING
    """,
    """
    CREATE TABLE IF NOT EXISTS factory_artifacts (
        digest TEXT PRIMARY KEY,
        data BYTEA NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS factory_runs (
        run_id TEXT PRIMARY KEY,
        factory TEXT NOT NULL,
        outcome TEXT NOT NULL,
        revision INTEGER NOT NULL,
        tenant TEXT,
        mission_id TEXT,
        tags JSONB NOT NULL DEFAULT '[]'::jsonb,
        created_at TIMESTAMPTZ NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL,
        data JSONB NOT NULL
    )
    """,
    (
        "CREATE INDEX IF NOT EXISTS idx_factory_runs_updated "
        "ON factory_runs (updated_at DESC, run_id DESC)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS idx_factory_runs_outcome "
        "ON factory_runs (outcome, updated_at DESC, run_id DESC)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS idx_factory_runs_factory "
        "ON factory_runs (factory, updated_at DESC, run_id DESC)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS idx_factory_runs_tenant "
        "ON factory_runs (tenant, updated_at DESC, run_id DESC)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS idx_factory_runs_mission "
        "ON factory_runs (mission_id, updated_at DESC, run_id DESC)"
    ),
    "CREATE INDEX IF NOT EXISTS idx_factory_runs_tags ON factory_runs USING GIN (tags)",
)


def _decode_row_data(raw: Any) -> bytes:
    if isinstance(raw, bytes):
        return raw
    if isinstance(raw, memoryview):
        return raw.tobytes()
    if isinstance(raw, str):
        return raw.encode("utf-8")
    return json.dumps(raw).encode("utf-8")


async def _expand_postgres_digests(conn: Any, seeds: Iterable[str]) -> set[str]:
    visited: set[str] = set()
    queue = list(seeds)
    while queue:
        digest = queue.pop()
        if digest in visited:
            continue
        visited.add(digest)
        row = await conn.fetchrow("SELECT data FROM factory_artifacts WHERE digest = $1", digest)
        if row is None:
            continue
        raw = _decode_row_data(row["data"])
        nested = expand_referenced_digests((digest,), lambda _d, b=raw: b)
        for child in nested:
            if child not in visited:
                queue.append(child)
    return visited


class PostgresStore(SyncReads):
    """Production :class:`Store` backed by PostgreSQL (``asyncpg``).

    Runs are stored in ``factory_runs`` as JSONB alongside indexed ``factory``, ``outcome``,
    ``tenant``, ``mission_id``, ``tags`` (JSONB GIN), and ``updated_at`` columns.
    Compare-and-swap on ``(run_id, revision)`` guarantees race-free concurrent answers.

    Pass ``artifact_store=ObjectArtifactStore.s3(...)`` to offload artifact payloads to S3/R2/GCS
    while keeping run records and indexes in PostgreSQL.
    """

    def __init__(
        self,
        pool: _AsyncPGPool,
        *,
        artifact_store: ArtifactStore | None = None,
        run_migrations: SchemaRegistry | None = None,
        artifact_migrations: SchemaRegistry | None = None,
    ) -> None:
        self._pool = pool
        self._artifacts = artifact_store
        self._run_migrations = run_migrations
        self._artifact_migrations = artifact_migrations

    @classmethod
    async def connect(
        cls,
        dsn: str,
        *,
        artifact_store: ArtifactStore | None = None,
        run_migrations: SchemaRegistry | None = None,
        artifact_migrations: SchemaRegistry | None = None,
        ensure_schema: bool = True,
        **pool_kwargs: Any,
    ) -> PostgresStore:
        """Create an ``asyncpg`` connection pool for ``dsn`` and return a ready store."""
        try:
            import asyncpg  # type: ignore[import-untyped]
        except ImportError as error:  # pragma: no cover - covered when [postgres] is absent
            raise ImportError(
                "PostgresStore requires the [postgres] extra: "
                'install with `pip install "pydantic-ai-factory[postgres]"`'
            ) from error
        asyncpg_mod: Any = asyncpg
        pool: _AsyncPGPool = await asyncpg_mod.create_pool(dsn, **pool_kwargs)
        store = cls(
            pool,
            artifact_store=artifact_store,
            run_migrations=run_migrations,
            artifact_migrations=artifact_migrations,
        )
        if ensure_schema:
            await store.ensure_schema()
        return store

    async def close(self) -> None:
        """Close the underlying connection pool."""
        await self._pool.close()

    async def ensure_schema(self) -> None:
        """Create ``factory_schema_meta``, ``factory_runs``, ``factory_artifacts``, and indexes."""
        async with self._pool.acquire() as conn:
            for statement in _SCHEMA_STATEMENTS:
                await conn.execute(statement.strip())

    async def schema_version(self) -> int:
        """Return the stored PostgreSQL schema version from ``factory_schema_meta``, or ``0``."""
        async with self._pool.acquire() as conn:
            try:
                row = await conn.fetchrow("SELECT version FROM factory_schema_meta WHERE id = 1")
            except Exception as error:
                if (
                    getattr(error, "sqlstate", None) == "42P01"
                    or type(error).__name__ == "UndefinedTableError"
                ):
                    return 0
                raise
        if row is None:
            return 0
        return int(row["version"])

    async def migrate(self) -> int:
        """Ensure PostgreSQL tables exist and validate the locked schema version.

        Raises :class:`StoreSchemaMismatch` if the database carries a schema version
        newer than :data:`POSTGRES_SCHEMA_VERSION`.
        """
        await self.ensure_schema()
        version = await self.schema_version()
        if version > POSTGRES_SCHEMA_VERSION:
            raise StoreSchemaMismatch(
                f"the Postgres store has schema version {version}, but this version of "
                f"the library reads up to schema version {POSTGRES_SCHEMA_VERSION}"
            )
        return version

    async def put(self, artifact: Artifact[Any]) -> ArtifactRef:
        if self._artifacts is not None:
            return await self._artifacts.put(artifact)
        data = encode_artifact(artifact)
        async with self._pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO factory_artifacts (digest, data) VALUES ($1, $2) "
                "ON CONFLICT (digest) DO NOTHING",
                artifact.ref.digest,
                data,
            )
        return artifact.ref

    async def get(self, ref: ArtifactRef, payload_type: Any) -> Artifact[Any]:
        if self._artifacts is not None:
            return await self._artifacts.get(ref, payload_type)
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT data FROM factory_artifacts WHERE digest = $1",
                ref.digest,
            )
        if row is None:
            raise ArtifactNotFound(f"no artifact is filed under {ref}")
        return decode_artifact_migrated(
            ref,
            _decode_row_data(row["data"]),
            payload_type,
            registry=self._artifact_migrations,
        )

    async def exists(self, ref: ArtifactRef) -> bool:
        if self._artifacts is not None:
            return await self._artifacts.exists(ref)
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT 1 FROM factory_artifacts WHERE digest = $1",
                ref.digest,
            )
        return row is not None

    async def get_run(self, run_id: str) -> Run:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT data FROM factory_runs WHERE run_id = $1",
                run_id,
            )
        if row is None:
            raise RunNotFound(f"no run is stored under {run_id!r}")
        return decode_run(_decode_row_data(row["data"]), registry=self._run_migrations)

    async def put_run(self, run: Run, *, replaces: Run | None) -> None:
        if replaces is not None and replaces.run_id != run.run_id:
            raise RunConflict(f"run {run.run_id!r} cannot replace run {replaces.run_id!r}")
        data_text = encode_run(run).decode("utf-8")
        tags_json = json.dumps(list(run.tags))
        async with self._pool.acquire() as conn:
            if replaces is None:
                row = await conn.fetchrow(
                    "INSERT INTO factory_runs "
                    "(run_id, factory, outcome, revision, tenant, mission_id, tags, "
                    "created_at, updated_at, data) "
                    "VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, $9, $10::jsonb) "
                    "ON CONFLICT (run_id) DO NOTHING RETURNING run_id",
                    run.run_id,
                    run.factory,
                    run.outcome,
                    run.revision,
                    run.tenant,
                    run.mission_id,
                    tags_json,
                    run.created_at,
                    run.updated_at,
                    data_text,
                )
                if row is None:
                    raise RunConflict(
                        f"run {run.run_id!r} is already stored; its id was used twice"
                    )
            else:
                row = await conn.fetchrow(
                    "UPDATE factory_runs SET "
                    "factory = $2, outcome = $3, revision = $4, tenant = $5, "
                    "mission_id = $6, tags = $7::jsonb, updated_at = $8, data = $9::jsonb "
                    "WHERE run_id = $1 AND revision = $10 RETURNING run_id",
                    run.run_id,
                    run.factory,
                    run.outcome,
                    run.revision,
                    run.tenant,
                    run.mission_id,
                    tags_json,
                    run.updated_at,
                    data_text,
                    replaces.revision,
                )
                if row is None:
                    raise RunConflict(
                        f"run {run.run_id!r} has moved on since it was read; "
                        "load it again with get_run"
                    )

    async def list_runs(
        self,
        *,
        outcome: RunOutcome | Sequence[RunOutcome] | None = None,
        factory: str | None = None,
        tenant: str | None = None,
        tags: Sequence[str] | None = None,
        mission_id: str | None = None,
        order: Literal["newest", "oldest"] = "newest",
        limit: int = 50,
        updated_after: datetime | None = None,
        updated_before: datetime | None = None,
        before_run_id: str | None = None,
    ) -> list[Run]:
        listing = parse_listing(
            outcome=outcome,
            factory=factory,
            tenant=tenant,
            tags=tags,
            mission_id=mission_id,
            order=order,
            limit=limit,
            updated_after=updated_after,
            updated_before=updated_before,
            before_run_id=before_run_id,
        )
        direction = "DESC" if listing.order == "newest" else "ASC"
        conditions: list[str] = []
        args: list[Any] = []

        def _arg(value: Any) -> str:
            args.append(value)
            return f"${len(args)}"

        if listing.outcomes is not None:
            outcomes = set(listing.outcomes)
            if "errored" in outcomes:
                outcomes.add("did_not_run")
            conditions.append(f"outcome = ANY({_arg(sorted(outcomes))}::text[])")
        if listing.factory is not None:
            conditions.append(f"factory = {_arg(listing.factory)}")
        if listing.tenant is not None:
            conditions.append(f"tenant = {_arg(listing.tenant)}")
        if listing.mission_id is not None:
            conditions.append(f"mission_id = {_arg(listing.mission_id)}")
        if listing.tags is not None:
            conditions.append(f"tags @> {_arg(json.dumps(sorted(listing.tags)))}::jsonb")
        if listing.updated_after is not None:
            conditions.append(f"updated_at > {_arg(listing.updated_after)}")
        if listing.updated_before is not None and listing.before_run_id is None:
            conditions.append(f"updated_at < {_arg(listing.updated_before)}")
        elif listing.updated_before is not None:
            before_ts = _arg(listing.updated_before)
            before_id = _arg(listing.before_run_id)
            conditions.append(f"(updated_at, run_id) < ({before_ts}, {before_id})")

        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        limit_param = _arg(listing.limit)
        query = (
            f"SELECT data FROM factory_runs{where} "
            f"ORDER BY updated_at {direction}, run_id {direction} LIMIT {limit_param}"
        )
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(query, *args)
        return [
            decode_run(_decode_row_data(row["data"]), registry=self._run_migrations) for row in rows
        ]

    async def prune(
        self,
        *,
        older_than: datetime,
        outcomes: Sequence[RunOutcome] = DEFAULT_PRUNE_OUTCOMES,
        dry_run: bool = False,
    ) -> PruneResult:
        """Delete terminal runs older than ``older_than`` and any unreferenced artifacts.

        Active runs (``running``, ``waiting``) are never pruned. Artifacts still referenced by
        any remaining run are preserved. When an external ``artifact_store`` is configured,
        only runs are pruned in PostgreSQL (object-storage lifecycle rules govern external buckets).
        """
        target_outcomes = validate_prune_args(older_than, outcomes)
        async with self._pool.acquire() as conn, conn.transaction():
            rows = await conn.fetch("SELECT run_id, outcome, updated_at, data FROM factory_runs")
            to_delete: list[str] = []
            pruned_runs: list[Run] = []
            remaining: list[Run] = []
            for row in rows:
                run = decode_run(_decode_row_data(row["data"]), registry=self._run_migrations)
                if run.outcome in target_outcomes and run.updated_at < older_than:
                    to_delete.append(run.run_id)
                    pruned_runs.append(run)
                else:
                    remaining.append(run)

            if not to_delete:
                return PruneResult(runs_deleted=0, artifacts_deleted=0, dry_run=dry_run)

            artifacts_deleted = 0
            if self._artifacts is None:
                pruned_digests = await _expand_postgres_digests(
                    conn, referenced_digests(pruned_runs)
                )
                keep_digests = await _expand_postgres_digests(conn, referenced_digests(remaining))
                candidates = pruned_digests - keep_digests
                stale_digests: list[str] = []
                for digest in candidates:
                    row = await conn.fetchrow(
                        "SELECT 1 FROM factory_artifacts WHERE digest = $1", digest
                    )
                    if row is not None:
                        stale_digests.append(digest)
                artifacts_deleted = len(stale_digests)
                if not dry_run and stale_digests:
                    await conn.execute(
                        "DELETE FROM factory_artifacts WHERE digest = ANY($1::text[])",
                        stale_digests,
                    )

            if not dry_run and to_delete:
                await conn.execute(
                    "DELETE FROM factory_runs WHERE run_id = ANY($1::text[])",
                    to_delete,
                )

            return PruneResult(
                runs_deleted=len(to_delete),
                artifacts_deleted=artifacts_deleted,
                dry_run=dry_run,
            )
