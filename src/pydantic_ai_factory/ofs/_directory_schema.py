"""Frozen data models for Warp Open Factory Spec (OFS) directory trees.

Grounded in ``warpdotdev/open-factory-spec`` (``0.2.0``, plus ``0.1`` and ``v1alpha1``
conventions from ``warpdotdev/warp-factory-examples``):

- ``factory.yaml`` (root manifest + optional ``blueprint``)
- ``stages/<name>.md`` (stage prompt files referenced via ``prompt: { file: ... }``)
- ``workers/<name>/worker.md`` and ``workers/<name>/skills/**``
- ``skills/<name>/SKILL.md``
- ``automations/<name>/automation.md``
- ``webhooks/<name>.yaml``
- ``runners/<name>.yaml``
- ``scorers/<slug>/scorer.md``
- ``benchmarks/<suite-slug>/suite.yaml`` and ``benchmarks/<suite-slug>/tasks/<task-slug>.yaml``
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_ai import Agent

from ..factory import Factory
from ..triggers import CronTrigger, GitHubTrigger, SlackTrigger, WebhookTrigger
from ._schema import (
    OFSBudget,
    OFSCheckpoint,
    OFSFactoryExtensions,
    OFSRework,
    OFSStationExtensions,
    OFSValidationError,
)

WARP_OFS_SCHEMA_VERSION: Literal["0.2.0"] = "0.2.0"
"""The Warp Open Factory Spec version that exports write."""
SUPPORTED_WARP_SCHEMA_VERSIONS: frozenset[str] = frozenset({"0.2.0", "0.1", "v1alpha1"})
"""The Warp Open Factory Spec versions that loading accepts."""

WorkerRole = Literal["foreman", "triage", "spec", "implement", "review", "verify", "custom"]
WebhookAuthMode = Literal["token", "url-token", "signature"]
OFSTrigger = CronTrigger | GitHubTrigger | SlackTrigger | WebhookTrigger
"""Any trigger an Open Factory Spec directory can declare."""

_RESERVED_STAGE_NAMES: frozenset[str] = frozenset({"start", "end", "foreman"})
_CREDENTIAL_HEADERS: frozenset[str] = frozenset(
    {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key"}
)


class OFSPathError(OFSValidationError):
    """Raised when an OFS path or symlink attempts to escape the Factory root."""


def _check_extension_keys(
    model: BaseModel,
    *,
    allowed_legacy: frozenset[str] = frozenset(),
) -> None:
    """Enforce Warp OFS §1: unknown keys must be ``x-*`` extensions."""
    extra = model.model_extra or {}
    bad = [key for key in extra if not key.startswith("x-") and key not in allowed_legacy]
    if bad:
        raise ValueError(
            f"Unknown field(s) {', '.join(sorted(bad))}: custom fields must use an 'x-' prefix."
        )


class OFSRepository(BaseModel):
    """Repository attached to a Warp OFS Factory."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    owner: str = Field(min_length=1)
    name: str = Field(min_length=1)
    code_forge: str | None = Field(
        default=None,
        validation_alias="codeForge",
        serialization_alias="codeForge",
    )
    deferred: bool = False

    @model_validator(mode="after")
    def _validate_extra(self) -> OFSRepository:
        _check_extension_keys(self)
        return self


class OFSRequiredRepo(BaseModel):
    """Repository eagerly prepared for a worker or automation run."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    owner: str = Field(min_length=1)
    name: str = Field(min_length=1)
    code_forge: str | None = Field(
        default=None,
        validation_alias="codeForge",
        serialization_alias="codeForge",
    )

    @model_validator(mode="after")
    def _validate_extra(self) -> OFSRequiredRepo:
        _check_extension_keys(self)
        return self


class OFSMCPServer(BaseModel):
    """One MCP server definition (stdio ``command`` or remote HTTP ``url``)."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    command: str | None = None
    args: tuple[str, ...] | None = None
    env: dict[str, str] | None = None
    url: str | None = None
    headers: dict[str, str] | None = None

    @model_validator(mode="after")
    def _validate_transport(self) -> OFSMCPServer:
        _check_extension_keys(self)
        has_cmd = self.command is not None
        has_url = self.url is not None
        if has_cmd == has_url:
            raise ValueError("MCP server must declare exactly one of 'command' or 'url'.")
        if not has_cmd and (self.args is not None or self.env is not None):
            raise ValueError("'args' and 'env' are only valid alongside 'command'.")
        if not has_url and self.headers is not None:
            raise ValueError("'headers' is only valid alongside 'url'.")
        return self


class OFSNetworkPolicy(BaseModel):
    """Outbound network egress policy."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    allowed_hosts: tuple[str, ...] | None = Field(
        default=None,
        validation_alias="allowedHosts",
        serialization_alias="allowedHosts",
    )
    denied_hosts: tuple[str, ...] | None = Field(
        default=None,
        validation_alias="deniedHosts",
        serialization_alias="deniedHosts",
    )

    @model_validator(mode="after")
    def _validate_extra(self) -> OFSNetworkPolicy:
        _check_extension_keys(self)
        return self


class OFSHarnessAuth(BaseModel):
    """Credentials configuration for an explicit agent harness."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    source: Literal["secret", "managedSecret", "environment"]
    secret_name: str | None = Field(
        default=None,
        validation_alias="secretName",
        serialization_alias="secretName",
    )

    @model_validator(mode="after")
    def _validate_auth(self) -> OFSHarnessAuth:
        _check_extension_keys(self)
        if self.source in {"secret", "managedSecret"} and not self.secret_name:
            raise ValueError(f"harness.auth.secretName is required when source is {self.source!r}.")
        if self.source == "environment" and self.secret_name is not None:
            raise ValueError("harness.auth.secretName is disallowed when source is 'environment'.")
        return self


class OFSHarness(BaseModel):
    """Explicit agent harness declaration or sparse override."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    type: str | None = None
    model: str | None = None
    reasoning_level: str | None = Field(
        default=None,
        validation_alias="reasoningLevel",
        serialization_alias="reasoningLevel",
    )
    auth: OFSHarnessAuth | None = None

    @model_validator(mode="after")
    def _validate_extra(self) -> OFSHarness:
        _check_extension_keys(self)
        return self


class OFSHookSource(BaseModel):
    """Hook source entry declared in ``factory.yaml`` or ``worker.md``."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    format: str = Field(min_length=1)
    path: str = Field(min_length=1)
    repository: OFSRequiredRepo | None = None
    strict: bool = False
    on_ask: Literal["deny", "fail_run"] = Field(
        default="deny",
        validation_alias="onAsk",
        serialization_alias="onAsk",
    )
    allow_deferred: bool = Field(
        default=False,
        validation_alias="allowDeferred",
        serialization_alias="allowDeferred",
    )

    @model_validator(mode="after")
    def _validate_hook(self) -> OFSHookSource:
        _check_extension_keys(self)
        if self.allow_deferred and self.repository is None:
            raise ValueError("hooks[].allowDeferred requires 'repository'.")
        if self.repository is not None and ".." in self.path.split("/"):
            raise ValueError("hooks[].path must not contain '..' segments.")
        return self


class OFSWorkerDefaults(BaseModel):
    """Execution defaults inherited by workers and automations."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    model: str | None = None
    harness: OFSHarness | None = None
    runner: str | None = None
    worker_host: str | None = Field(
        default=None,
        validation_alias="workerHost",
        serialization_alias="workerHost",
    )
    secrets: tuple[str, ...] | None = None
    mcp_servers: dict[str, OFSMCPServer] | None = Field(
        default=None,
        validation_alias="mcpServers",
        serialization_alias="mcpServers",
    )
    hooks: tuple[OFSHookSource, ...] | None = None

    @model_validator(mode="after")
    def _validate_model_xor_harness(self) -> OFSWorkerDefaults:
        _check_extension_keys(self)
        has_model = self.model is not None
        has_harness = self.harness is not None
        if has_model == has_harness:
            raise ValueError("workerDefaults must declare exactly one of 'model' or 'harness'.")
        if self.harness is not None and (not self.harness.type or self.harness.model is None):
            raise ValueError("workerDefaults.harness requires both 'type' and 'model'.")
        return self


class OFSScorerDefaults(BaseModel):
    """Execution defaults inherited by scorers."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    model: str | None = None
    runner: str | None = None
    worker_host: str | None = Field(
        default=None,
        validation_alias="workerHost",
        serialization_alias="workerHost",
    )
    secrets: tuple[str, ...] | None = None
    mcp_servers: dict[str, OFSMCPServer] | None = Field(
        default=None,
        validation_alias="mcpServers",
        serialization_alias="mcpServers",
    )

    @model_validator(mode="after")
    def _validate_extra(self) -> OFSScorerDefaults:
        _check_extension_keys(self)
        return self


class OFSBlueprintEdge(BaseModel):
    """One conditional transition in a Warp OFS blueprint."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    stage: str = Field(min_length=1)
    when: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_extra(self) -> OFSBlueprintEdge:
        _check_extension_keys(self)
        return self


class OFSBlueprintGate(BaseModel):
    """Human-in-the-loop pause point declared on a blueprint stage."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    when: str | None = None
    prompt: str = Field(min_length=1)
    outputs: str = Field(min_length=1)
    x_pydantic_factory: dict[str, Any] | None = Field(
        default=None,
        validation_alias="x-pydantic-factory",
        serialization_alias="x-pydantic-factory",
    )

    @model_validator(mode="after")
    def _validate_extra(self) -> OFSBlueprintGate:
        _check_extension_keys(self)
        return self


class OFSBlueprintStart(BaseModel):
    """Entry transitions for a blueprint scope."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    to: str | tuple[OFSBlueprintEdge, ...]

    @model_validator(mode="after")
    def _validate_start(self) -> OFSBlueprintStart:
        _check_extension_keys(self)
        if isinstance(self.to, str) and not self.to.strip():
            raise ValueError("blueprint.start.to must be non-empty.")
        if isinstance(self.to, tuple) and not self.to:
            raise ValueError("blueprint.start.to must list at least one transition.")
        return self


class OFSBlueprintStage(BaseModel):
    """One stage in a Warp OFS blueprint (leaf, inline nested scope, or imported scope)."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    name: str = Field(min_length=1)
    display_name: str | None = Field(
        default=None,
        validation_alias="displayName",
        serialization_alias="displayName",
    )
    description: str | None = None
    worker: str | None = None
    extends: str | None = None
    params: dict[str, Any] | None = None
    staffing: dict[str, str] | None = None
    workers: dict[str, str] | None = None
    gate_overrides: dict[str, Any] | None = Field(
        default=None,
        validation_alias="gateOverrides",
        serialization_alias="gateOverrides",
    )
    inputs: str | None = None
    outputs: str | None = None
    prompt: str | None = None
    prompt_file: str | None = None
    gates: dict[str, OFSBlueprintGate] = Field(default_factory=dict)
    to: str | tuple[OFSBlueprintEdge, ...]
    start: OFSBlueprintStart | None = None
    stages: dict[str, OFSBlueprintStage] | None = None
    x_pydantic_factory: OFSStationExtensions | None = Field(
        default=None,
        validation_alias="x-pydantic-factory",
        serialization_alias="x-pydantic-factory",
    )
    x_budget: OFSBudget | None = None
    x_rework: OFSRework | None = None
    x_approval: bool | OFSCheckpoint | None = None

    @field_validator("name")
    @classmethod
    def _validate_stage_name(cls, value: str) -> str:
        if "/" in value or not value.strip() or value in _RESERVED_STAGE_NAMES:
            raise ValueError(
                f"Invalid blueprint stage name {value!r}: must be non-empty, contain no '/', "
                "and not be 'start', 'end', or 'foreman'."
            )
        return value

    @model_validator(mode="after")
    def _validate_stage(self) -> OFSBlueprintStage:
        _check_extension_keys(self)
        if self.extends is not None:
            if any(x is not None for x in (self.worker, self.prompt, self.start, self.stages)):
                raise ValueError(
                    f"Stage {self.name!r} with 'extends' cannot also declare "
                    "'worker', 'prompt', 'start', or 'stages'."
                )
            return self
        if not self.worker:
            raise ValueError(f"Stage {self.name!r} must declare 'worker'.")
        is_leaf = self.prompt is not None
        is_scope = self.start is not None and self.stages is not None
        if is_leaf == is_scope:
            raise ValueError(
                f"Stage {self.name!r} must declare either 'prompt' (leaf) or "
                "both 'start' and 'stages' (nested scope)."
            )
        return self


class OFSBlueprint(BaseModel):
    """Multi-stage workflow blueprint declared in ``factory.yaml``."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    extends: str | None = None
    params: dict[str, Any] | None = None
    staffing: dict[str, str] | None = None
    workers: dict[str, str] | None = None
    gate_overrides: dict[str, Any] | None = Field(
        default=None,
        validation_alias="gateOverrides",
        serialization_alias="gateOverrides",
    )
    worker: str | None = None
    start: OFSBlueprintStart | None = None
    stages: dict[str, OFSBlueprintStage] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_blueprint(self) -> OFSBlueprint:
        _check_extension_keys(self)
        if self.extends is not None:
            if self.worker is not None or self.start is not None or self.stages:
                raise ValueError(
                    "blueprint with 'extends' cannot also declare 'worker', 'start', or 'stages'."
                )
            return self
        if not self.worker or self.start is None or not self.stages:
            raise ValueError("Inline blueprint requires 'worker', 'start', and non-empty 'stages'.")
        return self


class OFSWorkerSpec(BaseModel):
    """Parsed ``workers/<name>/worker.md`` definition."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    name: str = Field(min_length=1)
    extends: str | None = None
    params: dict[str, Any] | None = None
    description: str | None = None
    worker_role: WorkerRole = Field(
        default="custom",
        validation_alias="workerRole",
        serialization_alias="workerRole",
    )
    spawnable_by: tuple[str, ...] | None = Field(
        default=None,
        validation_alias="spawnableBy",
        serialization_alias="spawnableBy",
    )
    model: str | None = None
    harness: OFSHarness | None = None
    runner: str | None = None
    worker_host: str | None = Field(
        default=None,
        validation_alias="workerHost",
        serialization_alias="workerHost",
    )
    secrets: tuple[str, ...] | None = None
    mcp_servers: dict[str, OFSMCPServer] | None = Field(
        default=None,
        validation_alias="mcpServers",
        serialization_alias="mcpServers",
    )
    required_repos: tuple[OFSRequiredRepo, ...] | None = Field(
        default=None,
        validation_alias="requiredRepos",
        serialization_alias="requiredRepos",
    )
    hooks: tuple[OFSHookSource, ...] | None = None
    network_policy: OFSNetworkPolicy | None = Field(
        default=None,
        validation_alias="networkPolicy",
        serialization_alias="networkPolicy",
    )
    prompt: str = ""
    skills_dir: Path | None = None
    skill_names: tuple[str, ...] = ()
    x_pydantic_factory: OFSStationExtensions | None = Field(
        default=None,
        validation_alias="x-pydantic-factory",
        serialization_alias="x-pydantic-factory",
    )

    @field_validator("worker_role", mode="before")
    @classmethod
    def _normalize_worker_role(cls, value: Any) -> str:
        if value is None:
            return "custom"
        if isinstance(value, str):
            return value.strip().lower()
        return str(value)

    @model_validator(mode="after")
    def _validate_worker(self) -> OFSWorkerSpec:
        _check_extension_keys(self)
        if self.model is not None and self.harness is not None:
            raise ValueError(f"Worker {self.name!r} cannot declare both 'model' and 'harness'.")
        if self.params is not None and self.extends is None:
            raise ValueError(f"Worker {self.name!r} cannot declare 'params' without 'extends'.")
        return self


class OFSAutomationSchedule(BaseModel):
    """Inline UTC cron schedule on an automation trigger."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    name: str | None = None
    cron: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_extra(self) -> OFSAutomationSchedule:
        _check_extension_keys(self)
        return self


class OFSAutomationTrigger(BaseModel):
    """One event or schedule trigger in ``automations/<name>/automation.md``."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    provider: str = Field(min_length=1)
    event: str = Field(min_length=1)
    filter: dict[str, Any] = Field(default_factory=dict)
    schedule: OFSAutomationSchedule | None = None

    @model_validator(mode="after")
    def _validate_trigger(self) -> OFSAutomationTrigger:
        _check_extension_keys(self)
        is_schedule = self.provider == "schedule" and self.event == "cron_fired"
        if is_schedule and self.schedule is None:
            raise ValueError("schedule/cron_fired trigger requires a 'schedule' block.")
        if not is_schedule and self.schedule is not None:
            raise ValueError("Non-schedule trigger cannot declare a 'schedule' block.")
        return self


class OFSAutomationSpec(BaseModel):
    """Parsed ``automations/<name>/automation.md`` definition."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    name: str = Field(min_length=1)
    display_name: str | None = Field(
        default=None,
        validation_alias="displayName",
        serialization_alias="displayName",
    )
    enabled: bool = True
    worker: str | None = None
    stage: str | None = None
    model: str | None = None
    harness: OFSHarness | None = None
    runner: str | None = None
    worker_host: str | None = Field(
        default=None,
        validation_alias="workerHost",
        serialization_alias="workerHost",
    )
    secrets: tuple[str, ...] | None = None
    mcp_servers: dict[str, OFSMCPServer] | None = Field(
        default=None,
        validation_alias="mcpServers",
        serialization_alias="mcpServers",
    )
    required_repos: tuple[OFSRequiredRepo, ...] | None = Field(
        default=None,
        validation_alias="requiredRepos",
        serialization_alias="requiredRepos",
    )
    triggers: tuple[OFSAutomationTrigger, ...] = Field(min_length=1)
    prompt: str = ""

    @model_validator(mode="after")
    def _validate_automation(self) -> OFSAutomationSpec:
        _check_extension_keys(self)
        if self.model is not None and self.harness is not None:
            raise ValueError(f"Automation {self.name!r} cannot declare both 'model' and 'harness'.")
        if self.stage is not None and any(
            x is not None
            for x in (
                self.worker,
                self.model,
                self.harness,
                self.runner,
                self.secrets,
                self.mcp_servers,
                self.required_repos,
            )
        ):
            raise ValueError(
                f"Automation {self.name!r} targeting 'stage' cannot declare 'worker' or "
                "per-run overrides ('model', 'harness', 'runner', 'secrets', 'mcpServers', "
                "'requiredRepos')."
            )
        return self


class OFSWebhookSpec(BaseModel):
    """Parsed ``webhooks/<name>.yaml`` ingress source."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    name: str = Field(min_length=1)
    auth_mode: WebhookAuthMode = Field(
        default="token",
        validation_alias="authMode",
        serialization_alias="authMode",
    )
    signature_scheme: str | None = Field(
        default=None,
        validation_alias="signatureScheme",
        serialization_alias="signatureScheme",
    )
    secret_name: str = Field(
        min_length=1,
        validation_alias="secretName",
        serialization_alias="secretName",
    )
    delivery_id_header: str | None = Field(
        default=None,
        validation_alias="deliveryIdHeader",
        serialization_alias="deliveryIdHeader",
    )
    enabled: bool = True

    @model_validator(mode="after")
    def _validate_webhook(self) -> OFSWebhookSpec:
        _check_extension_keys(self)
        if self.auth_mode == "signature" and not self.signature_scheme:
            raise ValueError(
                f"Webhook {self.name!r} with authMode 'signature' requires 'signatureScheme'."
            )
        if self.auth_mode != "signature" and self.signature_scheme is not None:
            raise ValueError(
                f"Webhook {self.name!r} with authMode {self.auth_mode!r} forbids 'signatureScheme'."
            )
        if (
            self.delivery_id_header is not None
            and self.delivery_id_header.strip().lower() in _CREDENTIAL_HEADERS
        ):
            raise ValueError(
                f"Webhook {self.name!r} deliveryIdHeader cannot name credential header "
                f"{self.delivery_id_header!r}."
            )
        return self


class OFSRunnerSpec(BaseModel):
    """Parsed ``runners/<name>.yaml`` execution environment metadata."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    name: str = Field(min_length=1)
    description: str | None = None
    setup_commands: tuple[str | None, ...] = Field(
        default=(),
        validation_alias="setupCommands",
        serialization_alias="setupCommands",
    )
    instance_shape: dict[str, int] | None = Field(
        default=None,
        validation_alias="instanceShape",
        serialization_alias="instanceShape",
    )
    capabilities: dict[str, Any] = Field(default_factory=dict)
    platform: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_runner(self) -> OFSRunnerSpec:
        _check_extension_keys(self)
        os_name = str(self.platform.get("os", "linux")).lower()
        if os_name == "linux":
            linux_cfg = self.platform.get("linux")
            if not isinstance(linux_cfg, dict) or not cast(dict[str, Any], linux_cfg).get(
                "dockerImage"
            ):
                raise ValueError(f"Linux runner {self.name!r} requires platform.linux.dockerImage.")
            if "mac" in self.platform:
                raise ValueError(f"Linux runner {self.name!r} cannot declare platform.mac.")
        elif os_name == "macos":
            if "linux" in self.platform:
                raise ValueError(f"macOS runner {self.name!r} cannot declare platform.linux.")
        elif os_name == "windows" and ("linux" in self.platform or "mac" in self.platform):
            raise ValueError(
                f"Windows runner {self.name!r} cannot declare platform.linux or platform.mac."
            )
        return self


class OFSScorerLabel(BaseModel):
    """One classification label in ``scorers/<slug>/scorer.md``."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    value: str = Field(min_length=1)
    score: float = Field(ge=0.0, le=1.0)
    description: str | None = None

    @model_validator(mode="after")
    def _validate_extra(self) -> OFSScorerLabel:
        _check_extension_keys(self)
        return self


class OFSScorerSpec(BaseModel):
    """Parsed ``scorers/<slug>/scorer.md`` quality evaluator metadata."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    slug: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str | None = None
    workers: tuple[str, ...] | None = None
    stages: tuple[str, ...] | None = None
    scope_mode: Literal["task"] | None = Field(
        default=None,
        validation_alias="scopeMode",
        serialization_alias="scopeMode",
    )
    output: Literal["classification"] = "classification"
    labels: tuple[OFSScorerLabel, ...] = Field(min_length=2)
    passing_score: float = Field(
        ge=0.0,
        le=1.0,
        validation_alias="passingScore",
        serialization_alias="passingScore",
    )
    sampling_rate: float = Field(
        default=100.0,
        ge=0.0,
        le=100.0,
        validation_alias="samplingRate",
        serialization_alias="samplingRate",
    )
    self_improvement: bool | None = Field(
        default=None,
        validation_alias="selfImprovement",
        serialization_alias="selfImprovement",
    )
    model: str | None = None
    runner: str | None = None
    worker_host: str | None = Field(
        default=None,
        validation_alias="workerHost",
        serialization_alias="workerHost",
    )
    secrets: tuple[str, ...] | None = None
    mcp_servers: dict[str, OFSMCPServer] | None = Field(
        default=None,
        validation_alias="mcpServers",
        serialization_alias="mcpServers",
    )
    rubric: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_scorer(self) -> OFSScorerSpec:
        _check_extension_keys(self)
        targets = sum(x is not None for x in (self.workers, self.stages, self.scope_mode))
        if targets != 1:
            raise ValueError(
                f"Scorer {self.name!r} must target exactly one of 'workers', 'stages', or "
                "'scopeMode'."
            )
        label_values = [lbl.value for lbl in self.labels]
        if len(set(label_values)) != len(label_values):
            raise ValueError(f"Scorer {self.name!r} has duplicate label values.")
        has_pass = any(lbl.score >= self.passing_score for lbl in self.labels)
        has_fail = any(lbl.score < self.passing_score for lbl in self.labels)
        if not (has_pass and has_fail):
            raise ValueError(
                f"Scorer {self.name!r} labels must include at least one score >= passingScore "
                "and at least one score < passingScore."
            )
        return self


class OFSBenchmarkTaskSpec(BaseModel):
    """Parsed ``benchmarks/<suite-slug>/tasks/<task-slug>.yaml`` task."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    slug: str = Field(min_length=1)
    title: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    success_criteria: str = Field(
        min_length=1,
        validation_alias="successCriteria",
        serialization_alias="successCriteria",
    )
    tags: tuple[str, ...] = ()
    starting_repo_refs: tuple[str | dict[str, Any], ...] = Field(
        default=(),
        validation_alias="startingRepoRefs",
        serialization_alias="startingRepoRefs",
    )

    @model_validator(mode="after")
    def _validate_extra(self) -> OFSBenchmarkTaskSpec:
        _check_extension_keys(self)
        return self


class OFSBenchmarkSuiteSpec(BaseModel):
    """Parsed ``benchmarks/<suite-slug>/suite.yaml`` benchmark suite."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    slug: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str | None = None
    worker: str | None = None
    stage: str | None = None
    scope_mode: Literal["task"] | None = Field(
        default=None,
        validation_alias="scopeMode",
        serialization_alias="scopeMode",
    )
    correctness_scorer: dict[str, Any] | None = Field(
        default=None,
        validation_alias="correctnessScorer",
        serialization_alias="correctnessScorer",
    )
    configurations: tuple[dict[str, Any], ...] = ()
    tasks: tuple[OFSBenchmarkTaskSpec, ...] = ()

    @model_validator(mode="after")
    def _validate_suite(self) -> OFSBenchmarkSuiteSpec:
        _check_extension_keys(self)
        targets = sum(x is not None for x in (self.worker, self.stage, self.scope_mode))
        if targets != 1:
            raise ValueError(
                f"Benchmark suite {self.name!r} must target exactly one of 'worker', 'stage', "
                "or 'scopeMode'."
            )
        return self


class OFSFactoryDirectorySpec(BaseModel):
    """Full parsed representation of a Warp Open Factory Spec directory tree."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="allow")

    root: Path
    schema_version: str = Field(
        default=WARP_OFS_SCHEMA_VERSION,
        validation_alias="schemaVersion",
        serialization_alias="schemaVersion",
    )
    name: str = Field(min_length=1)
    description: str | None = None
    code_forges: tuple[str, ...] = Field(
        default=(),
        validation_alias="codeForges",
        serialization_alias="codeForges",
    )
    repositories: tuple[OFSRepository, ...] = ()
    secrets: tuple[str, ...] = ()
    mcp_servers: dict[str, OFSMCPServer] = Field(
        default_factory=dict,
        validation_alias="mcpServers",
        serialization_alias="mcpServers",
    )
    hooks: tuple[OFSHookSource, ...] = ()
    network_policy: OFSNetworkPolicy | None = Field(
        default=None,
        validation_alias="networkPolicy",
        serialization_alias="networkPolicy",
    )
    cloud_providers: dict[str, Any] = Field(
        default_factory=dict,
        validation_alias="cloudProviders",
        serialization_alias="cloudProviders",
    )
    integrations: tuple[dict[str, Any], ...] = ()
    worker_defaults: OFSWorkerDefaults = Field(
        validation_alias="workerDefaults",
        serialization_alias="workerDefaults",
    )
    scorer_defaults: OFSScorerDefaults | None = Field(
        default=None,
        validation_alias="scorerDefaults",
        serialization_alias="scorerDefaults",
    )
    blueprint: OFSBlueprint | None = None
    workers: dict[str, OFSWorkerSpec] = Field(default_factory=dict)
    skills_dir: Path | None = None
    skill_names: tuple[str, ...] = ()
    automations: dict[str, OFSAutomationSpec] = Field(default_factory=dict)
    webhooks: dict[str, OFSWebhookSpec] = Field(default_factory=dict)
    runners: dict[str, OFSRunnerSpec] = Field(default_factory=dict)
    scorers: dict[str, OFSScorerSpec] = Field(default_factory=dict)
    benchmarks: dict[str, OFSBenchmarkSuiteSpec] = Field(default_factory=dict)
    x_pydantic_factory: OFSFactoryExtensions | None = Field(
        default=None,
        validation_alias="x-pydantic-factory",
        serialization_alias="x-pydantic-factory",
    )

    @field_validator("schema_version")
    @classmethod
    def _validate_schema_version(cls, value: str) -> str:
        if value not in SUPPORTED_WARP_SCHEMA_VERSIONS:
            supported = ", ".join(sorted(SUPPORTED_WARP_SCHEMA_VERSIONS))
            raise ValueError(
                f"Unsupported Warp OFS schemaVersion {value!r}; expected one of: {supported}."
            )
        return value

    @model_validator(mode="after")
    def _validate_extra(self) -> OFSFactoryDirectorySpec:
        # Allow legacy v1alpha1 top-level fields used in warp-factory-examples.
        legacy: frozenset[str] = (
            frozenset({"alias", "credentialStrategy", "github"})
            if self.schema_version == "v1alpha1"
            else frozenset()
        )
        _check_extension_keys(self, allowed_legacy=legacy)
        return self


@dataclass(frozen=True)
class OFSDirectoryBundle:
    """Compiled Warp OFS directory: runnable :class:`Factory` plus typed triggers and metadata."""

    factory: Factory
    spec: OFSFactoryDirectorySpec
    triggers: tuple[OFSTrigger, ...] = ()
    workers: Mapping[str, Agent[Any, Any]] = field(default_factory=dict[str, Agent[Any, Any]])
    runners: Mapping[str, OFSRunnerSpec] = field(default_factory=dict[str, OFSRunnerSpec])
    scorers: Mapping[str, OFSScorerSpec] = field(default_factory=dict[str, OFSScorerSpec])
    benchmarks: Mapping[str, OFSBenchmarkSuiteSpec] = field(
        default_factory=dict[str, OFSBenchmarkSuiteSpec]
    )
    webhooks: Mapping[str, OFSWebhookSpec] = field(default_factory=dict[str, OFSWebhookSpec])
    automations: Mapping[str, OFSAutomationSpec] = field(
        default_factory=dict[str, OFSAutomationSpec]
    )
