"""The Build station: an approved Design in, an immutable BuildBundle out.

Built natively on Pydantic AI Harness's :class:`~pydantic_ai_harness.coder.Coder`
capability and the workspace isolation layer in :mod:`.workspaces`.
"""

from __future__ import annotations

import contextlib
import fnmatch
import subprocess
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import Field
from pydantic_ai import Agent
from pydantic_ai.capabilities import AbstractCapability, LocalWorkspace
from pydantic_ai.models import Model
from pydantic_ai_harness.permissions import Permissions

if TYPE_CHECKING:
    from pydantic_ai_harness.coder import Coder

from pydantic_ai_factory import (
    Artifact,
    Evidence,
    FactoryDefinitionError,
    Station,
    StationContext,
    Verdict,
    failed,
    gate,
    passed,
    station,
)
from pydantic_ai_factory.contracts import Record

from ._design import Design, render_markdown
from ._station import repository_skills
from .workspaces import (
    GitWorktreeWorkspace,
    WorkspaceIsolationError,
    active_worktree_path,
    ensure_workspace_capability,
    worktree_permissions,
)

DEFAULT_FORBIDDEN_PATHS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa",
    "id_ed25519",
    "*credentials*.json",
    "*secret*.json",
)
"""Glob patterns for sensitive paths that a BuildBundle must never modify or add."""

_BUILDER_INSTRUCTIONS_RAW = """\
You implement an approved software design inside the provided workspace.

Follow every requirement, file change, and acceptance criterion in the design. Keep
changes minimal, focused, and faithful to the repository's existing conventions.

Run the repository's tests, linter, and type checker in the workspace before finishing.
Do not touch secrets, private keys, or environment files. When you are done, return a
short summary of what you built and verified.
"""

BUILDER_INSTRUCTIONS = "\n\n".join(
    " ".join(part.split()) for part in _BUILDER_INSTRUCTIONS_RAW.split("\n\n")
)
"""Instructions given to the coding agent inside :func:`build_station`."""


class _DefaultPermissions:
    """Sentinel selecting ``worktree_permissions()`` for local/worktree workspaces."""

    def __repr__(self) -> str:
        return "DEFAULT_PERMISSIONS"


DEFAULT_PERMISSIONS: Any = _DefaultPermissions()


class CheckResult(Record):
    """Outcome of a single deterministic validation check run inside the workspace."""

    name: str = Field(description="Short name for the check, such as 'ruff' or 'pytest'.")
    command: str = Field(description="Shell command that ran.")
    exit_code: int = Field(description="Process exit code; 0 means passed.")
    passed: bool = Field(description="True when the check succeeded.")
    output: str = Field(default="", description="Bounded stdout/stderr excerpt from the check.")
    duration_ms: int = Field(default=0, ge=0, description="Wall-clock runtime in milliseconds.")


class ValidationReport(Record):
    """Aggregated results from inner-loop validation checks on a build."""

    checks: tuple[CheckResult, ...] = Field(
        default=(), description="Deterministic checks run against the workspace."
    )
    attempts: int = Field(
        default=1, ge=1, description="Number of validation rounds executed during the build."
    )

    @property
    def all_passed(self) -> bool:
        """True when every recorded check passed (or when no checks were configured)."""
        return all(check.passed for check in self.checks)

    @property
    def failed_checks(self) -> tuple[CheckResult, ...]:
        """Checks that did not pass, in execution order."""
        return tuple(check for check in self.checks if not check.passed)


class BuildSummary(Record):
    """Structured wrap-up returned by the coding agent after editing the workspace."""

    summary: str = Field(description="Brief summary of what was implemented and verified.")
    notes: tuple[str, ...] = Field(
        default=(), description="Any caveats, assumptions, or follow-ups for review."
    )


class BuildBundle(Record):
    """Immutable build artifact handed from Build to Quality and Release.

    Carries the base commit, unified git patch, changed files, validation report, and
    optional workspace snapshot reference — never a mutable directory path.
    """

    base_sha: str = Field(description="Git commit SHA the build started from.")
    git_patch: str = Field(description="Unified git diff against base_sha, including new files.")
    changed_files: tuple[str, ...] = Field(
        default=(), description="Sorted POSIX paths relative to the workspace root."
    )
    validation: ValidationReport = Field(
        default_factory=ValidationReport,
        description="Inner-loop validation results collected for this build.",
    )
    summary: str = Field(default="", description="Coding agent summary of the implementation.")
    notes: tuple[str, ...] = Field(
        default=(), description="Optional notes or follow-ups recorded by the builder."
    )
    workspace_snapshot_ref: str | None = Field(
        default=None,
        description="Optional workspace or snapshot identifier for audit or clean-room replay.",
    )


@dataclass(frozen=True)
class WorkspaceSnapshot:
    """Captured git diff state extracted from a workspace after a build run."""

    base_sha: str
    git_patch: str
    changed_files: tuple[str, ...]
    workspace_snapshot_ref: str | None = None


SnapshotCapture = Callable[
    [AbstractCapability[Any]],
    WorkspaceSnapshot | Awaitable[WorkspaceSnapshot],
]
"""Optional hook for capturing a :class:`WorkspaceSnapshot` from a custom cloud sandbox."""


def render_build_markdown(bundle: BuildBundle) -> str:
    """Render a :class:`BuildBundle` as a concise Markdown report."""
    lines = [
        "# Build Bundle",
        "",
        f"- **Base SHA:** `{bundle.base_sha or '(unknown)'}`",
        f"- **Changed files ({len(bundle.changed_files)}):** "
        + (", ".join(f"`{path}`" for path in bundle.changed_files) or "none"),
    ]
    if bundle.workspace_snapshot_ref:
        lines.append(f"- **Workspace snapshot:** `{bundle.workspace_snapshot_ref}`")
    if bundle.summary:
        lines.extend(["", "## Summary", "", bundle.summary])
    if bundle.notes:
        lines.extend(["", "## Notes", ""])
        lines.extend(f"- {note}" for note in bundle.notes)
    if bundle.validation.checks:
        status = "passed" if bundle.validation.all_passed else "failed"
        lines.extend(
            [
                "",
                f"## Validation ({status}, attempts: {bundle.validation.attempts})",
                "",
            ]
        )
        for check in bundle.validation.checks:
            mark = "PASS" if check.passed else f"FAIL (exit {check.exit_code})"
            lines.append(f"- **{check.name}** (`{check.command}`): {mark}")
    return "\n".join(lines)


def _matches_forbidden(path: str, patterns: Sequence[str]) -> str | None:
    """Return the first forbidden pattern matching ``path`` (full path or basename)."""
    normalised = path.replace("\\", "/")
    while normalised.startswith("./"):
        normalised = normalised[2:]
    basename = normalised.rsplit("/", 1)[-1]
    for pattern in patterns:
        if fnmatch.fnmatch(normalised, pattern) or fnmatch.fnmatch(basename, pattern):
            return pattern
    return None


def _paths_from_patch(patch: str) -> list[str]:
    """Extract all file paths (including rename sources/targets) referenced in a git patch."""
    found: list[str] = []
    for line in patch.splitlines():
        if line.startswith("diff --git a/"):
            rest = line[len("diff --git a/") :]
            if " b/" in rest:
                src, dst = rest.split(" b/", 1)
                found.append(src)
                found.append(dst)
        elif line.startswith("rename from "):
            found.append(line[len("rename from ") :])
        elif line.startswith("rename to "):
            found.append(line[len("rename to ") :])
    return found


def _forbidden_hits(
    changed_files: Sequence[str], patch: str, patterns: Sequence[str]
) -> list[tuple[str, str]]:
    """Return ``(path, matched_pattern)`` for every forbidden path in files or patch headers."""
    seen: set[str] = set()
    hits: list[tuple[str, str]] = []
    for path in (*changed_files, *_paths_from_patch(patch)):
        if path in seen:
            continue
        seen.add(path)
        matched = _matches_forbidden(path, patterns)
        if matched is not None:
            hits.append((path, matched))
    return hits


def _latest_validation_report(bundle: BuildBundle, evidence: Evidence | None) -> ValidationReport:
    """Prefer ``bundle.validation`` when populated, else the latest recorded report."""
    if bundle.validation.checks:
        return bundle.validation
    if evidence is None:
        return bundle.validation
    reports = evidence.of(ValidationReport)
    return reports[-1].payload if reports else bundle.validation


def make_build_gate(*, forbidden_paths: Sequence[str] = DEFAULT_FORBIDDEN_PATHS) -> Any:
    """Build a plain-code gate verifying that a :class:`BuildBundle` is valid."""
    patterns = tuple(forbidden_paths)

    @gate(version="1")
    def _build_is_valid(bundle: Artifact[BuildBundle], evidence: Evidence) -> Verdict:
        b = bundle.payload
        reasons: list[str] = []
        if not b.base_sha.strip():
            reasons.append("build bundle is missing base_sha")
        if not b.changed_files or not b.git_patch.strip():
            reasons.append("build produced an empty diff (no files changed)")

        for path, matched in _forbidden_hits(b.changed_files, b.git_patch, patterns):
            reasons.append(f"forbidden path touched: {path!r} (matches {matched!r})")

        report = _latest_validation_report(b, evidence)
        for check in report.failed_checks:
            tail = check.output.strip().splitlines()[-1] if check.output.strip() else ""
            detail = f": {tail}" if tail else ""
            reasons.append(
                f"validation check {check.name!r} failed (exit {check.exit_code}){detail}"
            )

        if reasons:
            return failed("; ".join(reasons))
        return passed(
            f"{len(b.changed_files)} file(s) changed, "
            f"{len(report.checks)} validation check(s) passed"
        )

    return _build_is_valid


build_is_valid = make_build_gate()
"""Plain-code gate for :class:`BuildBundle`: non-empty diff, green checks, no secrets."""


def _git_bytes(cwd: Path, *args: str) -> bytes:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raw_err = proc.stderr or proc.stdout
        detail = raw_err.decode("utf-8", errors="replace").strip() or f"exit code {proc.returncode}"
        raise WorkspaceIsolationError(f"git {' '.join(args)} failed in {cwd}: {detail}")
    return proc.stdout


def _capture_local_git_snapshot(
    root_dir: Path, *, base_sha: str | None = None
) -> WorkspaceSnapshot:
    if base_sha:
        try:
            resolved_base = (
                _git_bytes(root_dir, "merge-base", "HEAD", base_sha)
                .decode("utf-8", errors="replace")
                .strip()
            ) or base_sha
        except WorkspaceIsolationError:
            resolved_base = base_sha
    else:
        resolved_base = (
            _git_bytes(root_dir, "rev-parse", "HEAD").decode("utf-8", errors="replace").strip()
        )
    raw_untracked = _git_bytes(
        root_dir,
        "-c",
        "core.quotepath=false",
        "ls-files",
        "-z",
        "--others",
        "--exclude-standard",
    )
    untracked = [
        entry.decode("utf-8", errors="surrogateescape")
        for entry in raw_untracked.split(b"\x00")
        if entry
    ]
    if untracked:
        _git_bytes(root_dir, "add", "-N", "--", *untracked)
    patch = _git_bytes(root_dir, "diff", "--no-color", "--binary", resolved_base).decode(
        "utf-8", errors="replace"
    )
    raw_tracked = _git_bytes(
        root_dir,
        "-c",
        "core.quotepath=false",
        "diff",
        "-z",
        "--no-renames",
        "--name-only",
        resolved_base,
    )
    tracked = [
        entry.decode("utf-8", errors="surrogateescape")
        for entry in raw_tracked.split(b"\x00")
        if entry
    ]
    changed = tuple(sorted(set(tracked) | set(untracked)))
    return WorkspaceSnapshot(
        base_sha=resolved_base,
        git_patch=patch,
        changed_files=changed,
        workspace_snapshot_ref=str(root_dir),
    )


def _capture_default_snapshot(
    workspace: AbstractCapability[Any],
    *,
    active_path: Path | None = None,
    base_sha: str | None = None,
) -> WorkspaceSnapshot:
    if isinstance(workspace, GitWorktreeWorkspace):
        worktree_path = workspace.worktree_path
        if worktree_path is not None:
            return WorkspaceSnapshot(
                base_sha=workspace.base_sha or "",
                git_patch=workspace.diff(),
                changed_files=tuple(workspace.changed_files()),
                workspace_snapshot_ref=str(worktree_path),
            )
        if active_path is not None:
            return _capture_local_git_snapshot(active_path, base_sha=base_sha)
        raise WorkspaceIsolationError(
            "GitWorktreeWorkspace has no active worktree to capture a BuildBundle from"
        )
    if isinstance(workspace, LocalWorkspace):
        return _capture_local_git_snapshot(Path(workspace.working_dir).resolve())
    raise WorkspaceIsolationError(
        f"cannot automatically capture a git BuildBundle from {type(workspace).__name__}; "
        "pass capture_snapshot= to build_station() for remote or container sandboxes"
    )


def _format_build_prompt(work: Design | str) -> str:
    if isinstance(work, Design):
        return (
            "Implement the following approved software design in the workspace.\n\n"
            + render_markdown(work)
        )
    return work


def _resolve_permissions(
    workspace: AbstractCapability[Any],
    permissions: Permissions[Any] | None,
) -> Permissions[Any] | None:
    if permissions is DEFAULT_PERMISSIONS:
        if isinstance(workspace, (GitWorktreeWorkspace, LocalWorkspace)):
            return worktree_permissions()
        return None
    if permissions is not None and not isinstance(permissions, Permissions):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise FactoryDefinitionError(
            "station 'build'",
            [f"{permissions!r} is not a Permissions capability; pass Permissions(...) or None"],
        )
    return permissions


def build_station(
    model: Model | str,
    *,
    workspace: AbstractCapability[Any],
    permissions: Permissions[Any] | None = DEFAULT_PERMISSIONS,
    methods: Sequence[AbstractCapability[Any]] = (),
    coder: Coder[Any] | None = None,
    extra_capabilities: Sequence[AbstractCapability[Any]] = (),
    forbidden_paths: Sequence[str] = DEFAULT_FORBIDDEN_PATHS,
    capture_snapshot: SnapshotCapture | None = None,
    approval: bool = False,
    name: str = "build",
) -> Station[Design, BuildBundle]:
    """The Build station: an approved :class:`Design` (or prompt) in, a :class:`BuildBundle` out.

    Composes natively with Pydantic AI Harness's :class:`~pydantic_ai_harness.coder.Coder`
    and the workspace capability passed in ``workspace`` (such as
    :class:`GitWorktreeWorkspace`, :class:`DockerWorkspace`, or a
    :class:`CloudSandboxWorkspace`).

    For local workspaces (:class:`GitWorktreeWorkspace` and ``LocalWorkspace``),
    ``permissions`` defaults to :func:`worktree_permissions` (``Permissions('auto')``).
    For hermetic container or cloud sandboxes, ``permissions`` defaults to ``None`` unless
    supplied explicitly.
    """
    if not isinstance(model, (Model, str)) or not model:  # pyright: ignore[reportUnnecessaryIsInstance]
        raise FactoryDefinitionError(
            f"station {name!r}",
            ["give it a model, such as build_station('anthropic:claude-opus-5-5', workspace=...)"],
        )
    validated_workspace = ensure_workspace_capability(workspace, where=f"station {name!r}")
    resolved_permissions = _resolve_permissions(validated_workspace, permissions)
    for method in methods:
        if not isinstance(method, AbstractCapability):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise FactoryDefinitionError(
                f"station {name!r}",
                [f"{method!r} is not a methodology capability; pass AbstractCapability instances"],
            )
    try:
        from pydantic_ai_harness.coder import Coder as HarnessCoder
    except ImportError as exc:
        raise FactoryDefinitionError(
            f"station {name!r}",
            [
                "build_station requires pydantic-ai-harness[coder]; "
                "install it with `pip install 'pydantic-ai-harness[coder]'`"
            ],
        ) from exc
    resolved_coder = coder if coder is not None else HarnessCoder(sub_agents=False)
    if not isinstance(resolved_coder, HarnessCoder):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise FactoryDefinitionError(
            f"station {name!r}",
            [f"{resolved_coder!r} is not a pydantic_ai_harness.coder.Coder instance"],
        )

    capabilities: list[AbstractCapability[Any]] = [
        *methods,
        validated_workspace,
        *([resolved_permissions] if resolved_permissions is not None else []),
        resolved_coder,
        repository_skills(),
        *extra_capabilities,
    ]

    builder: Agent[None, BuildSummary] = Agent(
        model,
        name="builder",
        output_type=BuildSummary,
        instructions=BUILDER_INSTRUCTIONS,
        capabilities=capabilities,
    )

    build_gate = (
        build_is_valid
        if tuple(forbidden_paths) == DEFAULT_FORBIDDEN_PATHS
        else make_build_gate(forbidden_paths=forbidden_paths)
    )

    patterns = tuple(forbidden_paths)

    @station(name=name, version="1", gate=build_gate, approval=approval, agents=[builder])
    async def _build(ctx: StationContext[Any], work: Design) -> BuildBundle:
        ephemeral_base_sha: str | None = None
        ephemeral_repo_root: Path | None = None
        if (
            isinstance(validated_workspace, GitWorktreeWorkspace)
            and validated_workspace.worktree_path is None
        ):
            ephemeral_repo_root = Path(validated_workspace.repo_path).expanduser().resolve()
            ephemeral_base_sha = (
                _git_bytes(
                    ephemeral_repo_root,
                    "rev-parse",
                    f"{validated_workspace.base_ref}^{{commit}}",
                )
                .decode("utf-8", errors="replace")
                .strip()
            )

        prompt = _format_build_prompt(work)
        result = await ctx.run_agent(builder, prompt)
        summary = result.output

        ephemeral_path: Path | None = None
        if (
            isinstance(validated_workspace, GitWorktreeWorkspace)
            and validated_workspace.worktree_path is None
        ):
            ephemeral_path = active_worktree_path()

        try:
            if capture_snapshot is not None:
                raw = capture_snapshot(validated_workspace)
                snapshot = await raw if isinstance(raw, Awaitable) else raw
            else:
                snapshot = _capture_default_snapshot(
                    validated_workspace,
                    active_path=ephemeral_path,
                    base_sha=ephemeral_base_sha,
                )
        finally:
            if (
                ephemeral_path is not None
                and isinstance(validated_workspace, GitWorktreeWorkspace)
                and validated_workspace.worktree_path is None
            ):
                validated_workspace.remove_worktree(
                    ephemeral_path,
                    remove_parent_temp=validated_workspace.worktree_dir is None,
                )
                if validated_workspace.branch is not None and ephemeral_repo_root is not None:
                    with contextlib.suppress(WorkspaceIsolationError):
                        _git_bytes(
                            ephemeral_repo_root,
                            "branch",
                            "-D",
                            validated_workspace.branch,
                        )

        from .methodologies._validation import (
            InnerLoopValidation,
            current_validation_report,
            reset_validation_report,
        )

        validation = ValidationReport()
        if any(isinstance(cap, InnerLoopValidation) for cap in methods):
            recorded_report = current_validation_report()
            reset_validation_report()
            if recorded_report is not None:
                validation = recorded_report
        for cap in methods:
            latest = getattr(cap, "last_report", None)
            if isinstance(latest, ValidationReport):
                validation = latest

        # Never persist secret diffs into the artifact store; redact the patch when a
        # forbidden path was touched while keeping changed_files so the gate still rejects.
        git_patch = (
            ""
            if _forbidden_hits(snapshot.changed_files, snapshot.git_patch, patterns)
            else snapshot.git_patch
        )

        return BuildBundle(
            base_sha=snapshot.base_sha,
            git_patch=git_patch,
            changed_files=snapshot.changed_files,
            validation=validation,
            summary=summary.summary,
            notes=summary.notes,
            workspace_snapshot_ref=snapshot.workspace_snapshot_ref,
        )

    return _build


__all__ = [
    "BUILDER_INSTRUCTIONS",
    "DEFAULT_FORBIDDEN_PATHS",
    "DEFAULT_PERMISSIONS",
    "BuildBundle",
    "BuildSummary",
    "CheckResult",
    "SnapshotCapture",
    "ValidationReport",
    "WorkspaceSnapshot",
    "build_is_valid",
    "build_station",
    "make_build_gate",
    "render_build_markdown",
]
