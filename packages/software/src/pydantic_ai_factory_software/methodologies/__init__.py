"""Zero-config software methodologies and convenient core methodology re-exports.

SDLC-specific methodologies (:class:`InnerLoopValidation`, :class:`TestDriven`,
:class:`SpecDriven`) bundle their default ``SKILL.md`` files via ``importlib.resources``
(no required ``skills_dir``). Domain-agnostic methodologies from
``pydantic_ai_factory.methodologies`` (:class:`ElephantGoldfish`, etc.) are re-exported
here so software-factory users have one import surface.
"""

from __future__ import annotations

from pydantic_ai_factory.methodologies import (
    Answer,
    ElephantGoldfish,
    ExplainBack,
    Finding,
    Goldfish,
    GoldfishFailed,
    GoldfishReport,
    GoldfishResult,
    PackageFolder,
    PackageResources,
    Severity,
    Stage,
    Standard,
    discover_skill_names,
    elephant_goldfish,
    list_methodologies,
    load_packaged_skills,
    packaged_skills,
)

from ._spec_driven import SpecCoverageReport, SpecCriterionStatus, SpecDriven
from ._tdd import (
    DEFAULT_TEST_COMMAND_PATTERNS,
    TestDriven,
    TestDrivenReport,
    TestRunObservation,
)
from ._validation import (
    VALIDATION_CONFIG_PATHS,
    InnerLoopValidation,
    ValidationCheck,
    ValidationConfig,
    discover_validation_config,
    inner_loop_validation,
    parse_validation_yaml,
)

SOFTWARE_METHODOLOGIES: tuple[str, ...] = (
    "inner_loop_validation",
    "test_driven",
    "spec_driven",
    *list_methodologies(),
)


def list_software_methodologies() -> tuple[str, ...]:
    """Return the names of all zero-config methodologies available to software stations."""
    return SOFTWARE_METHODOLOGIES


__all__ = [
    "DEFAULT_TEST_COMMAND_PATTERNS",
    "SOFTWARE_METHODOLOGIES",
    "VALIDATION_CONFIG_PATHS",
    "Answer",
    "ElephantGoldfish",
    "ExplainBack",
    "Finding",
    "Goldfish",
    "GoldfishFailed",
    "GoldfishReport",
    "GoldfishResult",
    "InnerLoopValidation",
    "PackageFolder",
    "PackageResources",
    "Severity",
    "SpecCoverageReport",
    "SpecCriterionStatus",
    "SpecDriven",
    "Stage",
    "Standard",
    "TestDriven",
    "TestDrivenReport",
    "TestRunObservation",
    "ValidationCheck",
    "ValidationConfig",
    "discover_skill_names",
    "discover_validation_config",
    "elephant_goldfish",
    "inner_loop_validation",
    "list_methodologies",
    "list_software_methodologies",
    "load_packaged_skills",
    "packaged_skills",
    "parse_validation_yaml",
]
