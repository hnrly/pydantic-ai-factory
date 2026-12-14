"""The software factory for Pydantic AI Factory.

``SoftwareFactory(model)`` turns a mission into a reviewed design that a person approves.
Its first station is Design, which ``design_station`` builds for a factory of your own.
Build, Quality and Release follow.
"""

from ._build import (
    BUILDER_INSTRUCTIONS,
    DEFAULT_FORBIDDEN_PATHS,
    BuildBundle,
    BuildSummary,
    CheckResult,
    SnapshotCapture,
    ValidationReport,
    WorkspaceSnapshot,
    build_is_valid,
    build_station,
    make_build_gate,
    render_build_markdown,
)
from ._design import (
    Alternative,
    Change,
    Check,
    Decision,
    Design,
    Journey,
    Risk,
    Step,
    design_is_buildable,
    render_markdown,
)
from ._factory import SoftwareFactory
from ._offline import offline_model
from ._quality import (
    DEFAULT_HIGH_RISK_PATTERNS,
    CleanRoomRunner,
    QualityReport,
    RiskPolicy,
    make_quality_gate,
    quality_is_verified,
    quality_station,
    render_quality_markdown,
)
from ._station import (
    DESIGN_GOLDFISH,
    DESIGN_STANDARDS,
    DESIGNER_INSTRUCTIONS,
    design_review,
    design_station,
)
from .workspaces import (
    CloudSandboxWorkspace,
    DockerWorkspace,
    GitWorktreeWorkspace,
    WorkspaceIsolationError,
    ensure_workspace_capability,
    is_workspace_capability,
    worktree_permissions,
)

__version__ = "0.2.0"

__all__ = [
    "BUILDER_INSTRUCTIONS",
    "DEFAULT_FORBIDDEN_PATHS",
    "DEFAULT_HIGH_RISK_PATTERNS",
    "DESIGNER_INSTRUCTIONS",
    "DESIGN_GOLDFISH",
    "DESIGN_STANDARDS",
    "Alternative",
    "BuildBundle",
    "BuildSummary",
    "Change",
    "Check",
    "CheckResult",
    "CleanRoomRunner",
    "CloudSandboxWorkspace",
    "Decision",
    "Design",
    "DockerWorkspace",
    "GitWorktreeWorkspace",
    "Journey",
    "QualityReport",
    "Risk",
    "RiskPolicy",
    "SnapshotCapture",
    "SoftwareFactory",
    "Step",
    "ValidationReport",
    "WorkspaceIsolationError",
    "WorkspaceSnapshot",
    "__version__",
    "build_is_valid",
    "build_station",
    "design_is_buildable",
    "design_review",
    "design_station",
    "ensure_workspace_capability",
    "is_workspace_capability",
    "make_build_gate",
    "make_quality_gate",
    "offline_model",
    "quality_is_verified",
    "quality_station",
    "render_build_markdown",
    "render_markdown",
    "render_quality_markdown",
    "worktree_permissions",
]
