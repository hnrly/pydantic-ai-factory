"""Zero-config software methodologies and convenient core methodology re-exports.

SDLC-specific methodologies (:class:`InnerLoopValidation`, :class:`TestDriven`,
:class:`SpecDriven`) bundle their default ``SKILL.md`` files via ``importlib.resources``
(no required ``skills_dir``). Domain-agnostic methodologies from
``pydantic_ai_factory.methodologies`` (:class:`ElephantGoldfish`, etc.) are re-exported
here so software-factory users have one import surface.
"""

from __future__ import annotations

from pydantic_ai_factory.methodologies import (
    DEFAULT_BLOCKING_SEVERITIES,
    DEFAULT_REVIEW_BUDGET,
    DEFAULT_STAGES,
    SEVERITY_ORDER,
    Answer,
    CompartmentalizedReview,
    ElephantGoldfish,
    ExplainBack,
    Finding,
    Goldfish,
    GoldfishFailed,
    GoldfishReport,
    GoldfishResult,
    HoldoutReport,
    HoldoutScenario,
    HoldoutScenarioCheck,
    HoldoutScenarioOutcome,
    HoldoutScenarioResult,
    HoldoutVerification,
    PackageFolder,
    PackageResources,
    ReviewFinding,
    ReviewSeverity,
    ReviewStage,
    ReviewStageReport,
    ReviewStageResult,
    ScopeFilter,
    Severity,
    Stage,
    StageStatus,
    Standard,
    compartmentalized_review,
    discover_skill_names,
    elephant_goldfish,
    holdout_verification,
    list_methodologies,
    load_packaged_skills,
    packaged_skills,
    post_filter_findings,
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
    "DEFAULT_BLOCKING_SEVERITIES",
    "DEFAULT_REVIEW_BUDGET",
    "DEFAULT_STAGES",
    "DEFAULT_TEST_COMMAND_PATTERNS",
    "SEVERITY_ORDER",
    "SOFTWARE_METHODOLOGIES",
    "VALIDATION_CONFIG_PATHS",
    "Answer",
    "CompartmentalizedReview",
    "ElephantGoldfish",
    "ExplainBack",
    "Finding",
    "Goldfish",
    "GoldfishFailed",
    "GoldfishReport",
    "GoldfishResult",
    "HoldoutReport",
    "HoldoutScenario",
    "HoldoutScenarioCheck",
    "HoldoutScenarioOutcome",
    "HoldoutScenarioResult",
    "HoldoutVerification",
    "InnerLoopValidation",
    "PackageFolder",
    "PackageResources",
    "ReviewFinding",
    "ReviewSeverity",
    "ReviewStage",
    "ReviewStageReport",
    "ReviewStageResult",
    "ScopeFilter",
    "Severity",
    "SpecCoverageReport",
    "SpecCriterionStatus",
    "SpecDriven",
    "Stage",
    "StageStatus",
    "Standard",
    "TestDriven",
    "TestDrivenReport",
    "TestRunObservation",
    "ValidationCheck",
    "ValidationConfig",
    "compartmentalized_review",
    "discover_skill_names",
    "discover_validation_config",
    "elephant_goldfish",
    "holdout_verification",
    "inner_loop_validation",
    "list_methodologies",
    "list_software_methodologies",
    "load_packaged_skills",
    "packaged_skills",
    "parse_validation_yaml",
    "post_filter_findings",
]
