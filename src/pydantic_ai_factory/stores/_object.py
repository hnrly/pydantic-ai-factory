"""Object-storage :class:`ArtifactStore` built natively on Harness ``MediaStore``."""

from __future__ import annotations

from typing import Any, TypeVar

from pydantic_ai_harness.media import (
    MediaContext,
    MediaStore,
    S3MediaStore,
    default_key_strategy,
)

from ..artifacts import Artifact, ArtifactNotFound, ArtifactRef, encode_artifact
from ..contracts import run_sync
from ._migrations import SchemaRegistry, decode_artifact_migrated

PayloadT = TypeVar("PayloadT")

_DIGEST_META_KEY = "artifact-digest"


def artifact_key_strategy(uri: str, context: MediaContext) -> str:
    """Deterministic object key for a factory artifact: ``<sha256>.json``.

    Uses the ``artifact_digest`` metadata field when present so ``put``, ``get``,
    and ``exists`` address the exact same object key statelessly across workers.
    """
    digest = context.metadata.get(_DIGEST_META_KEY)
    if digest:
        return f"{digest.removeprefix('sha256:')}.json"
    return default_key_strategy(uri, context)


def _ref_uri(ref: ArtifactRef) -> str:
    return f"media+sha256://{ref.digest.removeprefix('sha256:')}"


def _ref_context(ref: ArtifactRef) -> MediaContext:
    return MediaContext(
        media_type="application/json",
        filename=f"{ref.digest.removeprefix('sha256:')}.json",
        metadata={_DIGEST_META_KEY: ref.digest},
    )


class ObjectArtifactStore:
    """Content-addressed :class:`ArtifactStore` backed by a Pydantic AI Harness :class:`MediaStore`.

    Composes natively with :class:`pydantic_ai_harness.media.S3MediaStore` (S3, Cloudflare R2,
    MinIO, GCS S3-interop), :class:`DiskMediaStore`, :class:`PostgresMediaStore`, or any custom
    :class:`MediaStore`. Every artifact is verified against its SHA-256 digest on write and read.

    Use :meth:`s3` for one-line S3/R2/GCS setup, and pass the resulting store as
    ``artifact_store=`` to :class:`PostgresStore` to pair Postgres runs with object-storage
    artifacts.
    """

    def __init__(
        self,
        media_store: MediaStore,
        *,
        artifact_migrations: SchemaRegistry | None = None,
    ) -> None:
        self._media = media_store
        self._uris: dict[str, str] = {}
        self._artifact_migrations = artifact_migrations

    @classmethod
    def s3(
        cls,
        *,
        bucket: str,
        endpoint: str,
        region: str,
        access_key_id: str,
        secret_access_key: str,
        key_prefix: str = "artifacts/",
        client: Any = None,
        artifact_migrations: SchemaRegistry | None = None,
    ) -> ObjectArtifactStore:
        """Build an :class:`ObjectArtifactStore` backed by Harness's :class:`S3MediaStore`."""
        media = S3MediaStore(
            bucket=bucket,
            endpoint=endpoint,
            region=region,
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
            key_prefix=key_prefix,
            client=client,
            key_strategy=artifact_key_strategy,
        )
        return cls(media, artifact_migrations=artifact_migrations)

    async def put(self, artifact: Artifact[Any]) -> ArtifactRef:
        data = encode_artifact(artifact)
        uri = await self._media.put(data, context=_ref_context(artifact.ref))
        if uri != _ref_uri(artifact.ref):
            self._uris[artifact.ref.digest] = uri
        return artifact.ref

    async def get(self, ref: ArtifactRef, payload_type: type[PayloadT]) -> Artifact[PayloadT]:
        uri = self._uris.get(ref.digest, _ref_uri(ref))
        try:
            data = await self._media.get(uri, context=_ref_context(ref))
        except (FileNotFoundError, KeyError, LookupError) as error:
            raise ArtifactNotFound(f"no artifact is filed under {ref}") from error
        except RuntimeError as error:
            if "404" in str(error) or "not found" in str(error).lower():
                raise ArtifactNotFound(f"no artifact is filed under {ref}") from error
            raise
        return decode_artifact_migrated(ref, data, payload_type, registry=self._artifact_migrations)

    async def exists(self, ref: ArtifactRef) -> bool:
        uri = self._uris.get(ref.digest, _ref_uri(ref))
        return await self._media.exists(uri, context=_ref_context(ref))

    def get_sync(self, ref: ArtifactRef, payload_type: type[PayloadT]) -> Artifact[PayloadT]:
        """Read an artifact back, from code that is not async."""
        return run_sync(self.get(ref, payload_type))
