"""Loader, compiler, and exporter for the OFS-inspired single-file ``factory.yaml`` manifest.

Inspired by Warp's Open Factory Spec, this codec parses and emits a single-file YAML
manifest (``ofs_version: "0.1"``); it is not yet wire-compatible with Warp's multi-file
OFS directory specification. Every station worker compiles onto Pydantic AI's native
:class:`pydantic_ai.AgentSpec` / :meth:`pydantic_ai.Agent.from_spec`.
"""

from __future__ import annotations

import importlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from pydantic import ValidationError
from pydantic_ai import Agent, AgentSpec
from pydantic_ai.agent.abstract import AbstractAgent
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model

from .._methodology import Methodology
from ..artifacts import OutputFormat
from ..factory import Factory, Rework
from ..gates import Gate
from ..methodologies import (
    AdversarialRefinement,
    CompartmentalizedReview,
    CompoundLearning,
    ElephantGoldfish,
    FreshContextLoop,
    HoldoutVerification,
    VerificationBeforeCompletion,
    adversarial_refinement,
    compartmentalized_review,
    compound_learning,
    elephant_goldfish,
    fresh_context_loop,
    holdout_verification,
    verification_before_completion,
)
from ..runtime._capabilities import agent_capabilities
from ..stations import Budget, Checkpoint, Station, station
from ._schema import (
    OFS_VERSION,
    OFSBudget,
    OFSCheckpoint,
    OFSError,
    OFSFactoryExtensions,
    OFSResolutionError,
    OFSRework,
    OFSSpec,
    OFSStation,
    OFSStationExtensions,
    OFSValidationError,
)


def _import_yaml() -> Any:
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError as exc:
        raise OFSError(
            "Open Factory Spec YAML support requires the [ofs] extra: "
            'pip install "pydantic-ai-factory[ofs]"'
        ) from exc
    return yaml


def _resolve_dotted(ref: str, *, kind: str, allow_imports: bool = False) -> Any:
    """Resolve ``module:attr`` or ``module.attr`` when ``allow_imports=True``."""
    if not allow_imports:
        raise OFSResolutionError(
            f"Unknown {kind} {ref!r}: pass it in the {kind}s registry "
            "(or set allow_imports=True to permit importing dotted Python paths)."
        )
    if ":" in ref:
        module_name, attr_path = ref.split(":", 1)
    elif "." in ref:
        module_name, attr_path = ref.rsplit(".", 1)
    else:
        raise OFSResolutionError(
            f"Unknown {kind} {ref!r}: pass it in the {kind}s registry or use 'module:name'."
        )
    try:
        obj: Any = importlib.import_module(module_name)
    except ImportError as exc:
        raise OFSResolutionError(f"Could not import {kind} module {module_name!r}: {exc}") from exc
    for part in attr_path.split("."):
        if not hasattr(obj, part):
            raise OFSResolutionError(
                f"{kind.capitalize()} {ref!r} not found (missing attribute {part!r})."
            )
        obj = getattr(obj, part)
    return obj


def _resolve_gate(
    ref: str,
    gates: Mapping[str, Gate[Any]] | None,
    *,
    allow_imports: bool = False,
) -> Gate[Any]:
    if gates is not None and ref in gates:
        return gates[ref]
    resolved = _resolve_dotted(ref, kind="gate", allow_imports=allow_imports)
    if isinstance(resolved, Gate):
        return cast(Gate[Any], resolved)
    if callable(resolved):
        gate_name = ref.split(":")[-1].split(".")[-1]
        return Gate(gate_name, "1", cast(Any, resolved))
    raise OFSResolutionError(f"Resolved gate {ref!r} is neither a Gate nor callable.")


_BUILTIN_METHODOLOGIES: dict[str, Any] = {
    "elephant_goldfish": elephant_goldfish,
    "compartmentalized_review": compartmentalized_review,
    "holdout_verification": holdout_verification,
    "adversarial_refinement": adversarial_refinement,
    "verification_before_completion": verification_before_completion,
    "compound_learning": compound_learning,
    "fresh_context_loop": fresh_context_loop,
}

_BUILTIN_METHODOLOGY_NAMES: dict[type[Any], str] = {
    ElephantGoldfish: "elephant_goldfish",
    CompartmentalizedReview: "compartmentalized_review",
    HoldoutVerification: "holdout_verification",
    AdversarialRefinement: "adversarial_refinement",
    VerificationBeforeCompletion: "verification_before_completion",
    CompoundLearning: "compound_learning",
    FreshContextLoop: "fresh_context_loop",
}


def _resolve_methodology(
    ref: str,
    methodologies: Mapping[str, AbstractCapability[Any]] | None,
    *,
    allow_imports: bool = False,
) -> AbstractCapability[Any]:
    if methodologies is not None and ref in methodologies:
        return methodologies[ref]
    if ref in _BUILTIN_METHODOLOGIES:
        factory_fn = _BUILTIN_METHODOLOGIES[ref]
        return cast(AbstractCapability[Any], factory_fn())
    resolved = _resolve_dotted(ref, kind="methodology", allow_imports=allow_imports)
    if isinstance(resolved, AbstractCapability):
        return cast(AbstractCapability[Any], resolved)
    if callable(resolved):
        built = resolved()
        if isinstance(built, AbstractCapability):
            return cast(AbstractCapability[Any], built)
    raise OFSResolutionError(
        f"Resolved methodology {ref!r} is not an AbstractCapability (or factory returning one)."
    )


def _to_budget(spec: OFSBudget | None) -> Budget | None:
    if spec is None:
        return None
    return Budget(
        max_tokens=spec.max_tokens,
        max_cost_usd=spec.max_cost_usd,
        max_wall_seconds=spec.max_wall_seconds,
        max_requests=spec.max_requests,
        max_tool_calls=spec.max_tool_calls,
        on_exceed=spec.on_exceed,
    )


def _from_budget(budget: Budget | None) -> OFSBudget | None:
    if budget is None:
        return None
    return OFSBudget(
        max_tokens=budget.max_tokens,
        max_cost_usd=budget.max_cost_usd,
        max_wall_seconds=budget.max_wall_seconds,
        max_requests=budget.max_requests,
        max_tool_calls=budget.max_tool_calls,
        on_exceed=budget.on_exceed,
    )


def _to_approval(spec: bool | OFSCheckpoint) -> bool | Checkpoint:
    if isinstance(spec, bool):
        return spec
    return Checkpoint(approvers=spec.approvers, reason=spec.reason)


def _from_approval(approval: bool | Checkpoint | None) -> bool | OFSCheckpoint:
    if approval is None or approval is False:
        return False
    if approval is True:
        return True
    if not approval.approvers and approval.reason is None:
        return True
    return OFSCheckpoint(
        approvers=approval.approvers,
        reason=approval.reason,
    )


def parse_ofs_yaml(yaml_text: str) -> OFSSpec:
    """Parse and validate an OFS v0.1 YAML string into an :class:`OFSSpec`."""
    yaml = _import_yaml()
    try:
        raw = yaml.safe_load(yaml_text)
    except Exception as exc:
        raise OFSValidationError(f"Invalid YAML in OFS document: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise OFSValidationError("OFS document must be a YAML mapping.")
    try:
        return OFSSpec.model_validate(raw)
    except ValidationError as exc:
        raise OFSValidationError(f"OFS schema validation failed: {exc}") from exc


def parse_ofs(source: str | Path) -> OFSSpec:
    """Read and validate an OFS v0.1 ``factory.yaml`` file."""
    path = Path(source)
    return parse_ofs_yaml(path.read_text(encoding="utf-8"))


def compile_ofs(
    spec: OFSSpec,
    *,
    model: Model | str | None = None,
    gates: Mapping[str, Gate[Any]] | None = None,
    methodologies: Mapping[str, AbstractCapability[Any]] | None = None,
    custom_capability_types: Sequence[type[AbstractCapability[Any]]] = (),
    allow_imports: bool = False,
) -> Factory:
    """Compile an :class:`OFSSpec` into a runnable :class:`Factory`.

    Each station's ``worker`` is instantiated with Pydantic AI's native
    :meth:`Agent.from_spec`, preserving native ``AgentSpec`` semantics.

    By default (``allow_imports=False``), gates and methodologies resolve only
    from the explicit ``gates`` / ``methodologies`` registries and built-in core
    methodologies. Set ``allow_imports=True`` only for trusted manifests that
    reference dotted Python import paths.
    """
    default_model: Model | str | None = model
    if default_model is None and spec.x_pydantic_factory is not None:
        default_model = spec.x_pydantic_factory.default_model

    compiled_stations: list[Station[Any, Any]] = []
    stations_by_name: dict[str, Station[Any, Any]] = {}
    pending_rework: list[tuple[Station[Any, Any], OFSRework]] = []

    for st_spec in spec.stations:
        ext = st_spec.x_pydantic_factory
        resolved_gate = (
            _resolve_gate(ext.gate, gates, allow_imports=allow_imports)
            if ext and ext.gate
            else None
        )
        extra_caps: list[AbstractCapability[Any]] = []
        if ext:
            method_refs: list[str] = []
            if ext.methodology:
                method_refs.append(ext.methodology)
            if ext.methodologies:
                for ref in ext.methodologies:
                    if ref not in method_refs:
                        method_refs.append(ref)
            for ref in method_refs:
                extra_caps.append(
                    _resolve_methodology(ref, methodologies, allow_imports=allow_imports)
                )

        worker_spec = st_spec.worker
        if worker_spec.name is None:
            worker_spec = worker_spec.model_copy(update={"name": st_spec.name})

        effective_model: Model | str | None
        if model is not None:
            effective_model = model
        elif worker_spec.model is not None:
            effective_model = None
        else:
            effective_model = default_model

        agent = Agent.from_spec(
            worker_spec,
            model=effective_model,
            capabilities=extra_caps or None,
            custom_capability_types=custom_capability_types,
            defer_model_check=True,
        )

        output_fmt = OutputFormat(ext.output_format) if ext and ext.output_format else None
        compiled = station(
            agent,
            name=st_spec.name,
            gate=resolved_gate,
            version=st_spec.version,
            approval=_to_approval(st_spec.approval),
            budget=_to_budget(st_spec.budget),
            output_format=output_fmt,
        )
        compiled_stations.append(compiled)
        stations_by_name[st_spec.name] = compiled

        if st_spec.rework is not None:
            pending_rework.append((compiled, st_spec.rework))

    rework_rules: list[Rework] = []
    for src_station, rw in pending_rework:
        target: Station[Any, Any] | None = None
        if rw.to is not None:
            target = stations_by_name.get(rw.to)
            if target is None:
                raise OFSResolutionError(
                    f"Rework target {rw.to!r} on station {src_station.name!r} does not exist."
                )
        rework_rules.append(
            Rework(
                station=src_station,
                to=target,
                limit=rw.limit,
                on_limit=rw.on_limit,
                identical_failure_limit=rw.identical_failure_limit,
            )
        )

    return Factory(
        spec.name,
        compiled_stations,
        rework=rework_rules,
        version=spec.version,
        budget=_to_budget(spec.budget),
    )


def loads_ofs(
    yaml_text: str,
    *,
    model: Model | str | None = None,
    gates: Mapping[str, Gate[Any]] | None = None,
    methodologies: Mapping[str, AbstractCapability[Any]] | None = None,
    custom_capability_types: Sequence[type[AbstractCapability[Any]]] = (),
    allow_imports: bool = False,
) -> Factory:
    """Parse an OFS-inspired ``factory.yaml`` string and compile it into a :class:`Factory`."""
    return compile_ofs(
        parse_ofs_yaml(yaml_text),
        model=model,
        gates=gates,
        methodologies=methodologies,
        custom_capability_types=custom_capability_types,
        allow_imports=allow_imports,
    )


def load_ofs(
    source: str | Path,
    *,
    model: Model | str | None = None,
    gates: Mapping[str, Gate[Any]] | None = None,
    methodologies: Mapping[str, AbstractCapability[Any]] | None = None,
    custom_capability_types: Sequence[type[AbstractCapability[Any]]] = (),
    allow_imports: bool = False,
) -> Factory:
    """Load either a Warp OFS directory or a single-file ``factory.yaml`` into a :class:`Factory`.

    When ``source`` is a directory, delegates to :func:`load_ofs_directory`.
    When ``source`` is a file, parses the single-file YAML manifest (``ofs_version: "0.1"``).
    """
    path = Path(source)
    if path.is_dir():
        from ._directory import load_ofs_directory

        return load_ofs_directory(
            path,
            model=model,
            gates=gates,
            methodologies=methodologies,
            allow_imports=allow_imports,
        )
    return compile_ofs(
        parse_ofs(source),
        model=model,
        gates=gates,
        methodologies=methodologies,
        custom_capability_types=custom_capability_types,
        allow_imports=allow_imports,
    )


def _agent_model_name(agent: AbstractAgent[Any, Any], default_model: str | None) -> str | None:
    model_obj = getattr(agent, "model", None)
    if isinstance(model_obj, str):
        return model_obj
    if model_obj is not None:
        model_id = getattr(model_obj, "model_id", None)
        if isinstance(model_id, str) and model_id:
            return "test" if model_id == "test:test" else model_id
        model_name = getattr(model_obj, "model_name", None)
        if isinstance(model_name, str) and model_name:
            return model_name
    return default_model


def _agent_instructions(agent: AbstractAgent[Any, Any]) -> str | None:
    raw: Any = getattr(agent, "_instructions", None)
    if isinstance(raw, str):
        return raw
    if isinstance(raw, Sequence):
        parts: list[str] = []
        for item in cast(Sequence[Any], raw):
            if isinstance(item, str):
                parts.append(item)
            else:
                text = getattr(item, "instruction", None)
                if isinstance(text, str):
                    parts.append(text)
        if parts:
            return "\n\n".join(parts)
    return None


def _export_gate_ref(gate: Gate[Any] | None) -> str | None:
    if gate is None:
        return None
    return gate.name


def _export_methodology_refs(agent: AbstractAgent[Any, Any] | None) -> list[str]:
    if agent is None:
        return []
    refs: list[str] = []
    for cap in agent_capabilities(agent):
        if not isinstance(cap, Methodology):
            continue
        builtin = _BUILTIN_METHODOLOGY_NAMES.get(type(cap))
        if builtin is not None:
            ref = builtin
        elif isinstance(cap.id, str) and cap.id:
            ref = cap.id
        else:
            cls = type(cap)
            mod = getattr(cls, "__module__", "")
            qual = getattr(cls, "__qualname__", cls.__name__)
            if (
                mod not in ("", "__main__", "builtins")
                and "<locals>" not in qual
                and "<lambda>" not in qual
            ):
                ref = f"{mod}:{qual}"
            else:
                ref = cls.__name__
        if ref not in refs:
            refs.append(ref)
    return refs


def export_ofs(factory: Factory, *, default_model: str | None = None) -> OFSSpec:
    """Export a :class:`Factory` to an OFS-inspired :class:`OFSSpec` manifest.

    Each station's primary Pydantic AI :class:`Agent` is exported directly as
    a native :class:`AgentSpec`, preserving station gates, methodologies, output
    format, approvals, rework rules, and budgets.
    """
    rework_by_station: dict[str, Rework] = {rule.station.name: rule for rule in factory.rework}
    exported_stations: list[OFSStation] = []

    for st in factory.stations:
        primary_agent = st.agents[0] if st.agents else None
        worker_name = (
            primary_agent.name if primary_agent is not None and primary_agent.name else st.name
        )
        worker_model = (
            _agent_model_name(primary_agent, default_model)
            if primary_agent is not None
            else default_model
        )
        worker_instructions = (
            _agent_instructions(primary_agent) if primary_agent is not None else None
        )
        worker_description = (
            getattr(primary_agent, "description", None) if primary_agent is not None else None
        )
        worker = AgentSpec(
            name=worker_name,
            model=worker_model,
            instructions=worker_instructions,
            description=worker_description if isinstance(worker_description, str) else None,
        )

        gate_ref = _export_gate_ref(st.gate)
        method_refs = _export_methodology_refs(primary_agent)
        single_method = method_refs[0] if len(method_refs) == 1 else None
        multi_methods = method_refs if len(method_refs) > 1 else None
        out_fmt = st.output_format.value if st.output_format is not None else None
        ext = (
            OFSStationExtensions(
                gate=gate_ref,
                methodology=single_method,
                methodologies=multi_methods,
                output_format=out_fmt,
            )
            if (
                gate_ref is not None
                or single_method is not None
                or multi_methods is not None
                or out_fmt is not None
            )
            else None
        )

        rule = rework_by_station.get(st.name)
        ofs_rework = (
            OFSRework(
                to=rule.to.name if rule.to is not None else None,
                limit=rule.limit,
                on_limit=rule.on_limit,
                identical_failure_limit=rule.identical_failure_limit,
            )
            if rule is not None
            else None
        )

        exported_stations.append(
            OFSStation.model_validate(
                {
                    "name": st.name,
                    "version": st.version,
                    "worker": worker,
                    "approval": _from_approval(st.approval),
                    "rework": ofs_rework,
                    "budget": _from_budget(st.budget),
                    "x-pydantic-factory": ext,
                }
            )
        )

    factory_ext = (
        OFSFactoryExtensions(default_model=default_model) if default_model is not None else None
    )
    return OFSSpec.model_validate(
        {
            "ofs_version": OFS_VERSION,
            "name": factory.name,
            "version": factory.version,
            "budget": _from_budget(factory.budget),
            "stations": exported_stations,
            "x-pydantic-factory": factory_ext,
        }
    )


def dumps_ofs(target: Factory | OFSSpec, *, default_model: str | None = None) -> str:
    """Serialise a :class:`Factory` or :class:`OFSSpec` to OFS v0.1 YAML."""
    yaml = _import_yaml()
    spec = (
        target if isinstance(target, OFSSpec) else export_ofs(target, default_model=default_model)
    )
    payload = spec.model_dump(mode="json", by_alias=True, exclude_none=True, exclude_defaults=False)
    return cast(str, yaml.safe_dump(payload, sort_keys=False))


def dump_ofs(
    target: Factory | OFSSpec,
    path: str | Path,
    *,
    default_model: str | None = None,
) -> Path:
    """Write a :class:`Factory` or :class:`OFSSpec` to an OFS v0.1 ``factory.yaml`` file."""
    dest = Path(path)
    dest.write_text(dumps_ofs(target, default_model=default_model), encoding="utf-8")
    return dest


# Internal package-level aliases shared with ``_directory.py``.
import_yaml = _import_yaml
resolve_gate = _resolve_gate
resolve_methodology = _resolve_methodology
to_budget = _to_budget
from_budget = _from_budget
to_approval = _to_approval
from_approval = _from_approval
agent_model_name = _agent_model_name
agent_instructions = _agent_instructions
export_gate_ref = _export_gate_ref
export_methodology_refs = _export_methodology_refs
