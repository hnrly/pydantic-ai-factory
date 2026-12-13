"""Factory runtimes: in-process execution, local crash recovery, and durable engines."""

from __future__ import annotations

from ..factory._runner import CannotRecover
from ..factory._runtime import FactoryRuntime, InProcessRuntime
from ..stations import AgentCallContext, AgentCapabilityHook, AgentHistoryHook
from ._capabilities import (
    DurableCapabilityError,
    agent_capabilities,
    check_durable_capabilities,
    has_durability_capability,
)
from ._recovery import (
    UnresolvedToolEffectsError,
    recover_run,
    step_persistence_hook,
    step_run_id,
)

__all__ = [
    "AgentCallContext",
    "AgentCapabilityHook",
    "AgentHistoryHook",
    "CannotRecover",
    "DurableCapabilityError",
    "FactoryRuntime",
    "InProcessRuntime",
    "UnresolvedToolEffectsError",
    "agent_capabilities",
    "check_durable_capabilities",
    "has_durability_capability",
    "recover_run",
    "step_persistence_hook",
    "step_run_id",
]
