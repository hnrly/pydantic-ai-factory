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
from ._object import ObjectArtifactStore, artifact_key_strategy
from ._stores import (
    LocalStore,
    MemoryStore,
    SQLiteStore,
    StoreBusy,
    StoreSchemaMismatch,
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
    "Store",
    "StoreBusy",
    "StoreSchemaMismatch",
    "artifact_key_strategy",
    "decode_artifact",
    "decode_run",
    "encode_artifact",
    "encode_run",
]
