"""Stores: where a factory keeps its artifacts and its runs.

Built-in stores: ``MemoryStore`` in memory, ``LocalStore`` in a folder,
``SQLiteStore`` in one SQLite file, ``PostgresStore`` in PostgreSQL (``[postgres]``
extra), and ``ObjectArtifactStore`` on S3/R2/GCS via Pydantic AI Harness's
``MediaStore`` (``[s3]`` extra).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..artifacts import ArtifactNotFound, ArtifactStore, decode_artifact, encode_artifact
from ..factory import PruneResult, RunConflict, RunNotFound, RunStore, Store
from ._migrations import (
    ARTIFACT_SCHEMA_VERSION,
    DEFAULT_ARTIFACT_MIGRATIONS,
    DEFAULT_RUN_MIGRATIONS,
    POSTGRES_SCHEMA_VERSION,
    RUN_SCHEMA_VERSION,
    SQLITE_SCHEMA_VERSION,
    SchemaMigration,
    SchemaRegistry,
    StoreSchemaMismatch,
    Upcaster,
    decode_artifact_migrated,
    decode_run_migrated,
)
from ._object import ObjectArtifactStore, artifact_key_strategy
from ._stores import (
    LocalStore,
    MemoryStore,
    SQLiteStore,
    StoreBusy,
    decode_run,
    encode_run,
)

if TYPE_CHECKING:
    from ._postgres import PostgresStore


def __getattr__(name: str) -> Any:
    if name == "PostgresStore":
        from ._postgres import PostgresStore

        return PostgresStore
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ARTIFACT_SCHEMA_VERSION",
    "DEFAULT_ARTIFACT_MIGRATIONS",
    "DEFAULT_RUN_MIGRATIONS",
    "POSTGRES_SCHEMA_VERSION",
    "RUN_SCHEMA_VERSION",
    "SQLITE_SCHEMA_VERSION",
    "ArtifactNotFound",
    "ArtifactStore",
    "LocalStore",
    "MemoryStore",
    "ObjectArtifactStore",
    "PostgresStore",
    "PruneResult",
    "RunConflict",
    "RunNotFound",
    "RunStore",
    "SQLiteStore",
    "SchemaMigration",
    "SchemaRegistry",
    "Store",
    "StoreBusy",
    "StoreSchemaMismatch",
    "Upcaster",
    "artifact_key_strategy",
    "decode_artifact",
    "decode_artifact_migrated",
    "decode_run",
    "decode_run_migrated",
    "encode_artifact",
    "encode_run",
]
