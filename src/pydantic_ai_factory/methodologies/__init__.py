"""The methodologies this library ships.

Domain-agnostic methodologies built on :class:`~pydantic_ai_factory.Methodology` with
zero-config packaged Agent Skills via :mod:`importlib.resources`:

- :class:`ElephantGoldfish`: fresh-context multi-perspective review with author revisions.
- :class:`CompartmentalizedReview`: 3-stage read-only review harness with fixed budget and
  deterministic severity/deduplication post-filtering.
- :class:`HoldoutVerification`: hidden verification scenarios executed outside the worker
  agent's context.
"""

from typing import Any

from ._adversarial_refinement import (
    AdversarialCase,
    AdversarialCaseKind,
    AdversarialCaseResult,
    AdversarialJudgement,
    AdversarialRefinement,
    AdversarialTrial,
    AdversaryCheck,
    adversarial_refinement,
)
from ._compartmentalized_review import (
    DEFAULT_BLOCKING_SEVERITIES,
    DEFAULT_REVIEW_BUDGET,
    DEFAULT_STAGES,
    SEVERITY_ORDER,
    CompartmentalizedReview,
    ReviewFinding,
    ReviewSeverity,
    ReviewStage,
    ReviewStageReport,
    ReviewStageResult,
    ScopeFilter,
    StageStatus,
    compartmentalized_review,
    post_filter_findings,
)
from ._compound_learning import (
    CompoundLearning,
    CompoundLearningReport,
    LearningEntry,
    compound_learning,
)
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
from ._fresh_context_loop import (
    FreshContextLoop,
    FreshContextLoopReport,
    HandoffNote,
    IterationRecord,
    fresh_context_loop,
)
from ._holdout_verification import (
    HoldoutReport,
    HoldoutScenario,
    HoldoutScenarioCheck,
    HoldoutScenarioOutcome,
    HoldoutScenarioResult,
    HoldoutVerification,
    holdout_verification,
)
from ._resources import (
    PackageResources,
    apply_with_skills,
    attach_skills,
    discover_directory_skill_names,
    discover_skill_names,
    load_directory_skills,
    load_layered_skills,
    load_packaged_skills,
    toolset_with_skills,
    visit_and_replace_skills,
)
from ._verification_before_completion import (
    DEFAULT_MUTATING_TOOL_PATTERNS,
    VerificationBeforeCompletion,
    VerificationCheckRecord,
    VerificationReport,
    verification_before_completion,
)

BUILTIN_METHODOLOGIES: tuple[str, ...] = (
    "elephant_goldfish",
    "compartmentalized_review",
    "holdout_verification",
    "adversarial_refinement",
    "verification_before_completion",
    "compound_learning",
    "fresh_context_loop",
)
"""The names of the seven built-in methodologies, as `list_methodologies()` returns them."""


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
    "DEFAULT_BLOCKING_SEVERITIES",
    "DEFAULT_MUTATING_TOOL_PATTERNS",
    "DEFAULT_REVIEW_BUDGET",
    "DEFAULT_STAGES",
    "SEVERITY_ORDER",
    "AdversarialCase",
    "AdversarialCaseKind",
    "AdversarialCaseResult",
    "AdversarialJudgement",
    "AdversarialRefinement",
    "AdversarialTrial",
    "AdversaryCheck",
    "Answer",
    "CompartmentalizedReview",
    "CompoundLearning",
    "CompoundLearningReport",
    "ElephantGoldfish",
    "ExplainBack",
    "Finding",
    "FreshContextLoop",
    "FreshContextLoopReport",
    "Goldfish",
    "GoldfishFailed",
    "GoldfishReport",
    "GoldfishResult",
    "HandoffNote",
    "HoldoutReport",
    "HoldoutScenario",
    "HoldoutScenarioCheck",
    "HoldoutScenarioOutcome",
    "HoldoutScenarioResult",
    "HoldoutVerification",
    "IterationRecord",
    "LearningEntry",
    "PackageFolder",
    "PackageResources",
    "ReviewFinding",
    "ReviewSeverity",
    "ReviewStage",
    "ReviewStageReport",
    "ReviewStageResult",
    "ScopeFilter",
    "Severity",
    "Stage",
    "StageStatus",
    "Standard",
    "VerificationBeforeCompletion",
    "VerificationCheckRecord",
    "VerificationReport",
    "adversarial_refinement",
    "apply_with_skills",
    "attach_skills",
    "compartmentalized_review",
    "compound_learning",
    "discover_directory_skill_names",
    "discover_skill_names",
    "elephant_goldfish",
    "fresh_context_loop",
    "holdout_verification",
    "list_methodologies",
    "load_directory_skills",
    "load_layered_skills",
    "load_packaged_skills",
    "packaged_skills",
    "post_filter_findings",
    "toolset_with_skills",
    "verification_before_completion",
    "visit_and_replace_skills",
]
