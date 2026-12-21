"""Versioned schema lock and pure upcaster framework for stored runs and artifacts.

Every stored ``Run`` and ``Artifact`` carries an integer ``schema_version``. For 1.0
(locked at ``v1``), :class:`SchemaRegistry` applies deterministic, pure step-by-step
upcasters (``v -> v + 1``) when reading older records, while refusing unknown or future
versions with :class:`StoreSchemaMismatch`.

Artifacts are content-addressed: :func:`decode_artifact_migrated` always verifies the
original stored bytes against ``ref.digest`` before upcasting a copy of the body, and
preserves the original verified body on the loaded :class:`Artifact` so ``verify()``
continues to pass.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, TypeVar, cast

from pydantic import ValidationError

from ..artifacts import Artifact, ArtifactCorrupt, ArtifactRef
from ..artifacts._artifact import SCHEMA_VERSION as ARTIFACT_SCHEMA_VERSION
from ..artifacts._artifact import verify_body
from ..contracts import FactoryError
from ..factory import RUN_SCHEMA_VERSION, Run

PayloadT = TypeVar("PayloadT")

SQLITE_SCHEMA_VERSION = 2
"""The version of the database layout `SQLiteStore` writes."""
POSTGRES_SCHEMA_VERSION = 1
"""The version of the database layout `PostgresStore` writes."""

Upcaster = Callable[[dict[str, Any]], dict[str, Any]]


class StoreSchemaMismatch(FactoryError):
    """The store holds data in a shape this version of the library does not read.

    Another version of the library wrote it, or no migration path exists from its
    ``schema_version`` to the current schema version.
    """


@dataclass(frozen=True)
class SchemaMigration:
    """One pure step upgrading a stored record dict from ``from_version`` to ``to_version``."""

    from_version: int
    to_version: int
    upcast: Upcaster
    description: str = ""

    def __post_init__(self) -> None:
        if self.from_version < 0:
            raise ValueError(f"from_version must be >= 0, got {self.from_version}")
        if self.to_version != self.from_version + 1:
            raise ValueError(
                f"migrations must advance by 1 (got {self.from_version} -> {self.to_version})"
            )
        if not callable(self.upcast):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError(f"upcast must be callable, got {self.upcast!r}")


@dataclass(frozen=True)
class SchemaRegistry:
    """Immutable chain of pure step-by-step upcasters up to ``target_version``."""

    kind: Literal["run", "artifact"]
    target_version: int
    migrations: tuple[SchemaMigration, ...] = ()

    def __post_init__(self) -> None:
        if self.target_version < 1:
            raise ValueError(f"target_version must be >= 1, got {self.target_version}")
        seen: set[int] = set()
        for step in self.migrations:
            if step.from_version in seen:
                raise ValueError(
                    f"duplicate {self.kind} migration starting at version {step.from_version}"
                )
            if step.to_version > self.target_version:
                raise ValueError(
                    f"{self.kind} migration {step.from_version}->{step.to_version} "
                    f"exceeds target_version {self.target_version}"
                )
            seen.add(step.from_version)

    def register(
        self,
        from_version: int,
        to_version: int,
        upcast: Upcaster,
        *,
        description: str = "",
    ) -> SchemaRegistry:
        """Return a new :class:`SchemaRegistry` with an additional upcaster step."""
        step = SchemaMigration(
            from_version=from_version,
            to_version=to_version,
            upcast=upcast,
            description=description,
        )
        ordered = tuple(sorted((*self.migrations, step), key=lambda m: m.from_version))
        return SchemaRegistry(
            kind=self.kind,
            target_version=self.target_version,
            migrations=ordered,
        )

    def _by_from(self) -> dict[int, SchemaMigration]:
        return {step.from_version: step for step in self.migrations}

    def can_migrate(self, from_version: int) -> bool:
        """Say whether a record at ``from_version`` can reach ``target_version``."""
        if from_version == self.target_version:
            return True
        if from_version < 0 or from_version > self.target_version:
            return False
        steps = self._by_from()
        version = from_version
        while version < self.target_version:
            if version not in steps:
                return False
            version += 1
        return True

    def upcast(
        self,
        record: dict[str, Any],
        *,
        default_version: int | None = None,
    ) -> dict[str, Any]:
        """Upgrade a copied ``record`` dict to ``target_version``.

        Raises :class:`StoreSchemaMismatch` when ``schema_version`` is invalid, newer
        than ``target_version``, or lacks a migration path.
        """
        raw_version = record.get("schema_version")
        if raw_version is None:
            if default_version is None:
                raise StoreSchemaMismatch(
                    f"a stored {self.kind} has no schema_version; another version may have saved it"
                )
            version = default_version
        elif isinstance(raw_version, bool) or not isinstance(raw_version, int):
            raise StoreSchemaMismatch(
                f"a stored {self.kind} has invalid schema_version {raw_version!r}; "
                "another version may have saved it"
            )
        else:
            version = raw_version

        if version > self.target_version:
            raise StoreSchemaMismatch(
                f"a stored {self.kind} has schema version {version}, but this version of "
                f"the library reads up to schema version {self.target_version}; "
                "another version may have saved it"
            )
        if version < 0:
            raise StoreSchemaMismatch(
                f"a stored {self.kind} has invalid schema version {version}; "
                "another version may have saved it"
            )

        current = copy.deepcopy(record)
        if version == self.target_version:
            current["schema_version"] = self.target_version
            return current

        steps = self._by_from()
        while version < self.target_version:
            step = steps.get(version)
            if step is None:
                raise StoreSchemaMismatch(
                    f"no {self.kind} schema migration registered from version {version} "
                    f"to {version + 1} (target {self.target_version}); "
                    "another version may have saved it"
                )
            try:
                upgraded = step.upcast(copy.deepcopy(current))
            except Exception as error:
                raise StoreSchemaMismatch(
                    f"{self.kind} schema migration {step.from_version}->{step.to_version} "
                    f"failed: {error}"
                ) from error
            if not isinstance(upgraded, dict):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise StoreSchemaMismatch(
                    f"{self.kind} schema migration {step.from_version}->{step.to_version} "
                    f"returned {type(upgraded).__name__}, expected dict"
                )
            upgraded["schema_version"] = step.to_version
            current = upgraded
            version = step.to_version
        return current


def _upcast_run_v0_to_v1(record: dict[str, Any]) -> dict[str, Any]:
    """Upcast pre-1.0 (v0) run records to the locked v1 schema.

    Renames legacy ``RunOutcome`` ``"did_not_run"`` to ``"errored"`` and stamps
    ``schema_version = 1``.
    """
    if record.get("outcome") == "did_not_run":
        record["outcome"] = "errored"
    record["schema_version"] = 1
    return record


DEFAULT_RUN_MIGRATIONS: SchemaRegistry = SchemaRegistry(
    kind="run",
    target_version=RUN_SCHEMA_VERSION,
).register(
    0,
    1,
    _upcast_run_v0_to_v1,
    description="Upcast pre-1.0 run records (outcome 'did_not_run' -> 'errored') to v1.",
)
"""The upgrades stores apply to older stored runs. It upgrades version 0 runs to version 1."""

DEFAULT_ARTIFACT_MIGRATIONS: SchemaRegistry = SchemaRegistry(
    kind="artifact",
    target_version=ARTIFACT_SCHEMA_VERSION,
)
"""The upgrades stores apply to older stored artifacts. It holds none yet."""


def decode_run_migrated(
    data: bytes,
    *,
    registry: SchemaRegistry | None = None,
) -> Run:
    """Decode stored run bytes, applying ``registry`` upcasters before validation.

    Bytes that are not valid JSON, carry an unsupported ``schema_version``, or do not
    validate as a :class:`Run` raise :class:`StoreSchemaMismatch`.
    """
    active_registry = DEFAULT_RUN_MIGRATIONS if registry is None else registry
    try:
        parsed: object = json.loads(data)
    except (ValueError, UnicodeDecodeError) as error:
        raise StoreSchemaMismatch(
            "a stored run does not read as a run of this version of the library; "
            f"another version may have saved it: {error}"
        ) from error
    if not isinstance(parsed, dict):
        raise StoreSchemaMismatch(
            "a stored run does not read as a run of this version of the library; "
            "another version may have saved it: expected a JSON object"
        )
    record = cast("dict[str, Any]", parsed)
    # Pre-1.0 runs omitted schema_version; if outcome is legacy 'did_not_run', treat as v0,
    # otherwise default to v1 so existing v1 records without the key read cleanly.
    default_version = 0 if record.get("outcome") == "did_not_run" else RUN_SCHEMA_VERSION
    upgraded = active_registry.upcast(record, default_version=default_version)
    try:
        return Run.model_validate(upgraded)
    except ValidationError as error:
        raise StoreSchemaMismatch(
            "a stored run does not read as a run of this version of the library; "
            f"another version may have saved it: {error}"
        ) from error


def decode_artifact_migrated(
    ref: ArtifactRef,
    data: bytes,
    payload_type: type[PayloadT],
    *,
    registry: SchemaRegistry | None = None,
) -> Artifact[PayloadT]:
    """Verify stored artifact bytes against ``ref``, upcast if needed, and return the artifact.

    The SHA-256 digest is always checked against the original stored body before any
    upcaster runs, and the original verified body is kept on the returned artifact so
    :meth:`Artifact.verify` remains valid.
    """
    active_registry = DEFAULT_ARTIFACT_MIGRATIONS if registry is None else registry
    try:
        stored: object = json.loads(data)
        if not isinstance(stored, dict) or "ref" not in stored:
            raise TypeError("the content is not an artifact record")
        record = cast("dict[str, Any]", stored)
        original_body = {key: value for key, value in record.items() if key != "ref"}
        stored_ref = ArtifactRef.model_validate(record["ref"])
    except (ValueError, TypeError, RecursionError) as error:
        raise ArtifactCorrupt(f"artifact {ref} cannot be read: {error}") from error
    if stored_ref != ref:
        raise ArtifactCorrupt(f"artifact {ref} is filed under the wrong ref: {stored_ref}")
    verify_body(ref, original_body)

    upgraded_body = active_registry.upcast(original_body, default_version=ARTIFACT_SCHEMA_VERSION)
    artifact = Artifact.from_stored(ref, upgraded_body, payload_type)
    # Preserve the original verified body so artifact.verify() checks the immutable digest.
    artifact._body = original_body  # pyright: ignore[reportPrivateUsage]
    return artifact


__all__ = [
    "ARTIFACT_SCHEMA_VERSION",
    "DEFAULT_ARTIFACT_MIGRATIONS",
    "DEFAULT_RUN_MIGRATIONS",
    "POSTGRES_SCHEMA_VERSION",
    "RUN_SCHEMA_VERSION",
    "SQLITE_SCHEMA_VERSION",
    "SchemaMigration",
    "SchemaRegistry",
    "StoreSchemaMismatch",
    "Upcaster",
    "decode_artifact_migrated",
    "decode_run_migrated",
]
