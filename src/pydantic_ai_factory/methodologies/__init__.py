"""The methodologies this library ships.

Elephant Goldfish is Google's method for design-driven development: the author keeps the
whole conversation, and fresh reviewers, the goldfish, see only the finished work.
"""

from typing import Any

from ._elephant_goldfish import (
    Answer,
    ElephantGoldfish,
    ExplainBack,
    Finding,
    Goldfish,
    GoldfishFailed,
    GoldfishReport,
    GoldfishResult,
    PackageFolder,
    Severity,
    Stage,
    Standard,
    packaged_skills,
)
from ._resources import PackageResources, discover_skill_names, load_packaged_skills

BUILTIN_METHODOLOGIES: tuple[str, ...] = ("elephant_goldfish",)


def list_methodologies() -> tuple[str, ...]:
    """Return the names of the zero-config methodologies shipped in this package."""
    return BUILTIN_METHODOLOGIES


def elephant_goldfish(*, model: Any = None, **kwargs: Any) -> ElephantGoldfish:
    """Build a zero-config :class:`ElephantGoldfish` methodology backed by packaged skills."""
    if model is not None:
        kwargs["model"] = model
    return ElephantGoldfish(**kwargs)


__all__ = [
    "BUILTIN_METHODOLOGIES",
    "Answer",
    "ElephantGoldfish",
    "ExplainBack",
    "Finding",
    "Goldfish",
    "GoldfishFailed",
    "GoldfishReport",
    "GoldfishResult",
    "PackageFolder",
    "PackageResources",
    "Severity",
    "Stage",
    "Standard",
    "discover_skill_names",
    "elephant_goldfish",
    "list_methodologies",
    "load_packaged_skills",
    "packaged_skills",
]
