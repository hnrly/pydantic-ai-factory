"""FreshContextLoop methodology: bounded iterative execution with a fresh context per iteration."""

from ._method import (
    FreshContextLoop,
    FreshContextLoopReport,
    HandoffNote,
    IterationRecord,
    fresh_context_loop,
)

__all__ = [
    "FreshContextLoop",
    "FreshContextLoopReport",
    "HandoffNote",
    "IterationRecord",
    "fresh_context_loop",
]
