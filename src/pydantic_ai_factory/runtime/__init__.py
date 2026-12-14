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
    from ._dbos import DBOSRuntime, DBOSSignalSink
    from ._temporal import TemporalRuntime
    from ._temporal_intake import (
        CronTickWorkflow,
        FactoryIntakeWorkflow,
        TemporalSignalSink,
        register_cron_schedule,
        register_temporal_intake,
        unregister_temporal_intake,
    )


def __getattr__(name: str) -> Any:
    if name in {"DBOSRuntime", "DBOSSignalSink"}:
        from . import _dbos

        return getattr(_dbos, name)
    if name == "TemporalRuntime":
        from ._temporal import TemporalRuntime

        return TemporalRuntime
    if name in {
        "CronTickWorkflow",
        "FactoryIntakeWorkflow",
        "TemporalSignalSink",
        "register_cron_schedule",
        "register_temporal_intake",
        "unregister_temporal_intake",
    }:
        from . import _temporal_intake

        return getattr(_temporal_intake, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AgentCallContext",
    "AgentCapabilityHook",
    "AgentHistoryHook",
    "CannotRecover",
    "CronTickWorkflow",
    "DBOSRuntime",
    "DBOSSignalSink",
    "DurableCapabilityError",
    "FactoryIntakeWorkflow",
    "FactoryRuntime",
    "InProcessRuntime",
    "TemporalRuntime",
    "TemporalSignalSink",
    "UnresolvedToolEffectsError",
    "agent_capabilities",
    "check_durable_capabilities",
    "has_durability_capability",
    "recover_run",
    "register_cron_schedule",
    "register_temporal_intake",
    "step_persistence_hook",
    "step_run_id",
    "unregister_temporal_intake",
]
