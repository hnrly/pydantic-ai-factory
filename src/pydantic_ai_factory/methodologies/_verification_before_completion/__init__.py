"""VerificationBeforeCompletion methodology: requires fresh evidence before claiming completion."""

from ._method import (
    DEFAULT_MUTATING_TOOL_PATTERNS,
    VerificationBeforeCompletion,
    VerificationCheckRecord,
    VerificationReport,
    verification_before_completion,
)

__all__ = [
    "DEFAULT_MUTATING_TOOL_PATTERNS",
    "VerificationBeforeCompletion",
    "VerificationCheckRecord",
    "VerificationReport",
    "verification_before_completion",
]
