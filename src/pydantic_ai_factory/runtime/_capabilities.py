"""Capability inspection and durability validation for factory runtimes."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic_ai.agent import AbstractAgent
from pydantic_ai.capabilities import AbstractCapability, CombinedCapability

from ..contracts import FactoryError

if TYPE_CHECKING:
    from ..factory import Factory


class DurableCapabilityError(FactoryError):
    """A factory carries an agent capability that cannot run under a durable runtime."""


def _flatten(capability: AbstractCapability[Any] | None) -> list[AbstractCapability[Any]]:
    if capability is None:
        return []
    if isinstance(capability, CombinedCapability):
        found: list[AbstractCapability[Any]] = []
        for child in capability.capabilities:
            found.extend(_flatten(child))
        return found
    return [capability]


def agent_capabilities(agent: AbstractAgent[Any, Any]) -> tuple[AbstractCapability[Any], ...]:
    """Return every capability attached to ``agent``, flattening combined containers."""
    root = getattr(agent, "root_capability", None)
    return tuple(_flatten(root))


def has_durability_capability(agent: AbstractAgent[Any, Any]) -> bool:
    """Return ``True`` if ``agent`` already carries a Pydantic AI durability capability."""
    for cap in agent_capabilities(agent):
        cls_name = type(cap).__name__
        module = type(cap).__module__
        if "durable_exec" in module and cls_name.endswith("Durability"):
            return True
    return False


def check_durable_capabilities(factory: Factory) -> None:
    """Fail fast if any agent in ``factory`` carries a capability marked non-durable.

    Capabilities that cannot survive durable replay declare a non-empty
    ``durable_unsupported_reason`` string attribute. Durable runtimes call this at
    registration / start time so incompatibilities surface immediately rather than
    mid-workflow.
    """
    problems: list[str] = []
    for station_name, agents in factory.agents().items():
        for agent in agents:
            agent_name = agent.name or "<unnamed>"
            for cap in agent_capabilities(agent):
                reason = getattr(cap, "durable_unsupported_reason", None)
                if isinstance(reason, str) and reason.strip():
                    cap_name = cap.id or type(cap).__name__
                    problems.append(
                        f"station {station_name!r}, agent {agent_name!r}, "
                        f"capability {cap_name!r}: {reason}"
                    )
    if problems:
        joined = "; ".join(problems)
        raise DurableCapabilityError(
            f"factory {factory.name!r} has capabilities incompatible with durable execution: "
            f"{joined}"
        )
