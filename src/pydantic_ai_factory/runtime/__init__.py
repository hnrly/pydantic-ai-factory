"""Factory runtimes: in-process execution, local crash recovery, and durable engines."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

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

if TYPE_CHECKING:
    from ._dbos import DBOSRuntime
    from ._temporal import TemporalRuntime


def __getattr__(name: str) -> Any:
    if name == "DBOSRuntime":
        from ._dbos import DBOSRuntime

        return DBOSRuntime
    if name == "TemporalRuntime":
        from ._temporal import TemporalRuntime

        return TemporalRuntime
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AgentCallContext",
    "AgentCapabilityHook",
    "AgentHistoryHook",
    "CannotRecover",
    "DBOSRuntime",
    "DurableCapabilityError",
    "FactoryRuntime",
    "InProcessRuntime",
    "TemporalRuntime",
    "UnresolvedToolEffectsError",
    "agent_capabilities",
    "check_durable_capabilities",
    "has_durability_capability",
    "recover_run",
    "step_persistence_hook",
    "step_run_id",
]
