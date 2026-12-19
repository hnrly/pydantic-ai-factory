"""Data models for the OFS-inspired single-file ``factory.yaml`` manifest (``ofs_version: "0.1"``).

Inspired by Warp's Open Factory Spec, this module defines a single-file YAML manifest
for Pydantic AI Factory pipelines; it is not yet wire-compatible with Warp's multi-file
OFS directory specification. Workers use Pydantic AI's native
:class:`pydantic_ai.AgentSpec` directly so no custom agent configuration format is
invented. Python-native gates, methodologies, and output formatting live under
``x-pydantic-factory:``.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import AgentSpec

OFS_VERSION: Literal["0.1"] = "0.1"
"""The version of the single-file `factory.yaml` format."""


class OFSError(Exception):
    """Base error raised when loading, compiling, or exporting an OFS document."""


class OFSValidationError(OFSError):
    """Raised when an OFS YAML document fails schema validation."""


class OFSResolutionError(OFSError):
    """Raised when an ``x-pydantic-factory`` gate or methodology cannot be resolved."""


class OFSBudget(BaseModel):
    """Budget limits for a factory or station."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_tokens: int | None = None
    max_cost_usd: float | None = None
    max_wall_seconds: float | None = None
    max_requests: int | None = None
    max_tool_calls: int | None = None
    on_exceed: Literal["halt", "escalate", "submit_best_effort"] = "halt"


class OFSCheckpoint(BaseModel):
    """Human approval checkpoint on a station."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    approvers: tuple[str, ...] = ()
    reason: str | None = None


class OFSRework(BaseModel):
    """Bounded rework loop from a station back to an earlier station."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    to: str | None = None
    limit: int = Field(default=3, ge=1)
    on_limit: Literal["halt", "continue", "escalate"] = "escalate"
    identical_failure_limit: int | None = Field(default=2, ge=1)


class OFSStationExtensions(BaseModel):
    """``x-pydantic-factory:`` extensions attached to a single station."""

    model_config = ConfigDict(frozen=True, extra="allow")

    gate: str | None = None
    methodology: str | None = None
    methodologies: list[str] | None = None
    output_format: Literal["text", "markdown", "json"] | None = None


class OFSFactoryExtensions(BaseModel):
    """``x-pydantic-factory:`` extensions attached to the top-level factory."""

    model_config = ConfigDict(frozen=True, extra="allow")

    default_model: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class OFSStation(BaseModel):
    """One station in an OFS v0.1 ``factory.yaml`` document.

    ``worker`` is Pydantic AI's native :class:`AgentSpec`, compiled directly
    with :meth:`pydantic_ai.Agent.from_spec`.
    """

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="forbid")

    name: str
    version: str = "1"
    description: str | None = None
    worker: AgentSpec
    approval: bool | OFSCheckpoint = False
    rework: OFSRework | None = None
    budget: OFSBudget | None = None
    x_pydantic_factory: OFSStationExtensions | None = Field(
        default=None,
        validation_alias="x-pydantic-factory",
        serialization_alias="x-pydantic-factory",
    )


class OFSSpec(BaseModel):
    """Top-level OFS-inspired single-file ``factory.yaml`` manifest (``ofs_version: "0.1"``)."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="forbid")

    ofs_version: Literal["0.1"] = OFS_VERSION
    name: str
    version: str = "1"
    description: str | None = None
    budget: OFSBudget | None = None
    stations: list[OFSStation] = Field(min_length=1)
    x_pydantic_factory: OFSFactoryExtensions | None = Field(
        default=None,
        validation_alias="x-pydantic-factory",
        serialization_alias="x-pydantic-factory",
    )
