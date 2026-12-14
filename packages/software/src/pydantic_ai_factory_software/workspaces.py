"""Workspace isolation for the software factory (ADR-4).

Three isolation tiers, all composing natively with Pydantic AI's ``Workspace`` and
Pydantic AI Harness's ``Permissions`` and ``DockerSandbox``:

- :class:`GitWorktreeWorkspace` + :func:`worktree_permissions` — local default: an
  ephemeral ``git worktree`` that never mutates the developer's active checkout, paired
  with ``Permissions('auto')`` to hold destructive or network commands for human approval.
- :class:`DockerWorkspace` — hermetic container sandbox for CI and unattended runs,
  delegating container lifecycle to ``pydantic_ai_harness.docker_sandbox.DockerSandbox``
  with ``allow_internet_access=False`` by default.
- :class:`CloudSandboxWorkspace` — runtime-checkable protocol satisfied by Pydantic AI
  Harness cloud sandbox capabilities (Modal, E2B, Daytona, Render, Sprites, Boxd,
  OpenSandbox) and custom enterprise sandboxes.
"""

from __future__ import annotations

import contextlib
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from dataclasses import KW_ONLY, dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, Self, cast, runtime_checkable

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.workspaces import LocalWorkspaceBackend, WorkspaceBackend, WorkspaceRef
from pydantic_ai_harness.docker_container import DockerContainer
from pydantic_ai_harness.permissions import DEFAULT_ASK_COMMANDS, PermissionMode, Permissions

from pydantic_ai_factory import FactoryDefinitionError

_ACTIVE_WORKTREE_PATH: ContextVar[Path | None] = ContextVar(
    "pydantic_ai_factory_software_active_worktree_path",
    default=None,
)


def active_worktree_path() -> Path | None:
    """Return the worktree path bound to the current async task, if any."""
    return _ACTIVE_WORKTREE_PATH.get()


class WorkspaceIsolationError(RuntimeError):
    """A workspace could not be prepared, diffed, or cleaned up."""


@runtime_checkable
class CloudSandboxWorkspace(Protocol):
    """Pluggable protocol for remote or containerised sandbox workspace capabilities.

    Satisfied structurally by Pydantic AI Harness sandbox capabilities such as
    ``DockerSandbox``, ``ModalSandbox``, ``E2BSandbox``, ``DaytonaSandbox``,
    ``RenderSandbox``, ``SpritesSandbox``, ``BoxdSandbox``, and ``OpenSandbox``,
    as well as :class:`DockerWorkspace` and :class:`GitWorktreeWorkspace`.
    """

    def get_workspace(
        self, ctx: RunContext[Any], *, ref: WorkspaceRef | None
    ) -> WorkspaceBackend | None:
        """Return the workspace backend for this run, or ``None`` if not handled."""
        ...

    async def destroy(self, ref: WorkspaceRef) -> None:
        """Tear down the sandbox identified by ``ref``."""
        ...


def is_workspace_capability(value: object) -> bool:
    """Return ``True`` when ``value`` is an ``AbstractCapability`` that supplies a workspace."""
    if not isinstance(value, AbstractCapability):
        return False
    cap = cast("AbstractCapability[Any]", value)
    supplied: Any = getattr(type(cap), "get_workspace", None)
    return supplied is not AbstractCapability[Any].get_workspace


def ensure_workspace_capability(value: object, *, where: str) -> AbstractCapability[Any]:
    """Validate that ``value`` supplies a workspace, or raise :class:`FactoryDefinitionError`."""
    if not is_workspace_capability(value):
        raise FactoryDefinitionError(
            where,
            [
                f"{value!r} is not a workspace; pass a capability that supplies one, "
                "such as GitWorktreeWorkspace('path/to/repo'), DockerWorkspace(image=...), "
                "or LocalWorkspace('path/to/repo')"
            ],
        )
    return cast("AbstractCapability[Any]", value)


def worktree_permissions(
    mode: PermissionMode = "auto",
    *,
    ask_commands: Sequence[str] = DEFAULT_ASK_COMMANDS,
) -> Permissions[Any]:
    """Build the default Pydantic AI Harness :class:`Permissions` capability for local builds.

    In ``'auto'`` mode (the default), file edits inside the worktree and routine shell
    commands run without prompting, while commands matching ``ask_commands`` (forced
    deletes, ``git push``, ``sudo``, network clients, package installs) pause as
    deferred tool-call approvals.
    """
    return Permissions(mode, ask_commands=ask_commands)


def _run_git_bytes(cwd: Path, *args: str) -> bytes:
    """Run a git command in ``cwd`` and return raw stdout bytes."""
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


def _run_git(cwd: Path, *args: str) -> str:
    """Run a git command in ``cwd`` and return stdout without stripping CRLF."""
    return _run_git_bytes(cwd, *args).decode("utf-8", errors="replace")


@dataclass
class GitWorktreeWorkspace(AbstractCapability[Any]):
    """Isolated local workspace backed by an ephemeral ``git worktree``.

    Creates a clean worktree from ``base_ref`` without touching the developer's active
    checkout, and serves it to Pydantic AI agents through ``LocalWorkspaceBackend``.
    Pair with :func:`worktree_permissions` (or ``Permissions('auto')``) for safe local
    execution.

    Use as a context manager (``with`` or ``async with``) or call :meth:`cleanup` when
    the build finishes so the temporary worktree is removed cleanly.
    """

    repo_path: str | Path
    """Path to the git repository to branch a worktree from."""

    _: KW_ONLY

    base_ref: str = "HEAD"
    """Git ref (branch, tag, or commit SHA) the worktree starts at."""

    branch: str | None = None
    """Optional new branch name to create for the worktree; ``None`` uses a detached HEAD."""

    worktree_dir: str | Path | None = None
    """Directory to create the worktree in; ``None`` allocates an ephemeral temp directory."""

    env: Mapping[str, str] | None = field(default=None, repr=False)
    """Extra environment variables passed to commands inside the worktree."""

    id: str | None = "git_worktree_workspace"
    """Stable capability ID."""

    _repo_root: Path = field(init=False, repr=False, compare=False)
    _worktree_path: Path | None = field(default=None, init=False, repr=False, compare=False)
    _base_sha: str | None = field(default=None, init=False, repr=False, compare=False)
    _owns_temp_dir: bool = field(default=False, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        resolved = Path(self.repo_path).expanduser().resolve()
        if not resolved.is_dir():
            raise FactoryDefinitionError(
                "GitWorktreeWorkspace",
                [f"repo_path {self.repo_path!r} is not an existing directory"],
            )
        self._repo_root = resolved

    @property
    def worktree_path(self) -> Path | None:
        """The prepared worktree directory, or ``None`` before :meth:`prepare` runs."""
        return self._worktree_path

    @property
    def base_sha(self) -> str | None:
        """The resolved 40-character base commit SHA, or ``None`` before :meth:`prepare` runs."""
        return self._base_sha

    def _create_worktree(self) -> tuple[Path, str, bool]:
        """Create a new git worktree and return ``(resolved_path, base_sha, owns_temp_dir)``."""
        sha = _run_git(
            self._repo_root, "rev-parse", "--verify", f"{self.base_ref}^{{commit}}"
        ).strip()
        if self.worktree_dir is not None:
            target = Path(self.worktree_dir).expanduser().resolve()
            owns_temp_dir = False
        else:
            parent = Path(tempfile.mkdtemp(prefix="pydantic-ai-factory-worktree-")).resolve()
            target = parent / "worktree"
            owns_temp_dir = True

        args: list[str] = ["worktree", "add"]
        if self.branch is not None:
            args.extend(["-b", self.branch, str(target), sha])
        else:
            args.extend(["--detach", str(target), sha])
        try:
            _run_git(self._repo_root, *args)
        except Exception:
            if owns_temp_dir:
                shutil.rmtree(target.parent, ignore_errors=True)
            raise
        return target.resolve(), sha, owns_temp_dir

    def prepare(self) -> Path:
        """Create the git worktree if it has not been created yet, and return its path."""
        if self._worktree_path is not None and self._worktree_path.is_dir():
            return self._worktree_path
        path, sha, owns_temp_dir = self._create_worktree()
        self._base_sha = sha
        self._worktree_path = path
        self._owns_temp_dir = owns_temp_dir
        return path

    def _reattach_worktree(self, ref: WorkspaceRef) -> Path | None:
        """Reattach to an existing worktree directory referenced by ``ref`` across workers."""
        candidate = Path(ref.id)
        if not candidate.is_dir():
            return None
        resolved = candidate.resolve()
        # Verify the path is a registered worktree of this repository.
        listing = _run_git(self._repo_root, "worktree", "list", "--porcelain")
        registered = {
            Path(line[len("worktree ") :]).resolve()
            for line in listing.splitlines()
            if line.startswith("worktree ")
        }
        if resolved not in registered:
            return None
        return resolved

    def get_workspace(
        self, ctx: RunContext[Any], *, ref: WorkspaceRef | None
    ) -> WorkspaceBackend | None:
        """Supply a ``LocalWorkspaceBackend`` rooted at an isolated worktree.

        When pre-prepared via :meth:`prepare` (or ``with GitWorktreeWorkspace(...)``),
        returns that worktree. Otherwise each new run (``ref is None``) gets a fresh
        ephemeral worktree so edits never leak between runs, and resumed runs
        (``ref is not None``) reattach to the existing worktree across workers.
        """
        del ctx
        if self._worktree_path is not None:
            backend = LocalWorkspaceBackend(self._worktree_path, env=self.env)
            if ref is not None and ref != backend.ref:
                return None
            _ACTIVE_WORKTREE_PATH.set(self._worktree_path)
            return backend
        if ref is not None:
            reattached = self._reattach_worktree(ref)
            if reattached is None:
                return None
            backend = LocalWorkspaceBackend(reattached, env=self.env)
            if ref != backend.ref:
                return None
            _ACTIVE_WORKTREE_PATH.set(reattached)
            return backend
        path, _, _ = self._create_worktree()
        _ACTIVE_WORKTREE_PATH.set(path)
        return LocalWorkspaceBackend(path, env=self.env)

    def remove_worktree(self, target: Path, *, remove_parent_temp: bool = False) -> None:
        """Remove a specific git worktree directory created by this workspace."""
        try:
            _run_git(self._repo_root, "worktree", "remove", "--force", str(target))
        except WorkspaceIsolationError:
            shutil.rmtree(target, ignore_errors=True)
            with contextlib.suppress(WorkspaceIsolationError):
                _run_git(self._repo_root, "worktree", "prune")
        if remove_parent_temp and target.parent.name.startswith("pydantic-ai-factory-worktree-"):
            shutil.rmtree(target.parent, ignore_errors=True)

    def _stage_intent_for_untracked(self) -> None:
        """Mark untracked files with ``git add -N`` so ``git diff`` includes new files."""
        if self._worktree_path is None:
            return
        raw = _run_git_bytes(
            self._worktree_path,
            "-c",
            "core.quotepath=false",
            "ls-files",
            "-z",
            "--others",
            "--exclude-standard",
        )
        untracked = [
            entry.decode("utf-8", errors="surrogateescape") for entry in raw.split(b"\x00") if entry
        ]
        if untracked:
            _run_git_bytes(self._worktree_path, "add", "-N", "--", *untracked)

    def diff(self) -> str:
        """Return the unified git diff of the worktree against :attr:`base_sha`."""
        if self._worktree_path is None or self._base_sha is None:
            raise WorkspaceIsolationError("worktree has not been prepared yet")
        self._stage_intent_for_untracked()
        return _run_git(self._worktree_path, "diff", "--no-color", "--binary", self._base_sha)

    def changed_files(self) -> list[str]:
        """Return sorted repository-relative paths created, modified, or deleted in the worktree."""
        if self._worktree_path is None or self._base_sha is None:
            raise WorkspaceIsolationError("worktree has not been prepared yet")
        self._stage_intent_for_untracked()
        raw = _run_git_bytes(
            self._worktree_path,
            "-c",
            "core.quotepath=false",
            "diff",
            "-z",
            "--no-renames",
            "--name-only",
            self._base_sha,
        )
        return sorted(
            {
                entry.decode("utf-8", errors="surrogateescape")
                for entry in raw.split(b"\x00")
                if entry
            }
        )

    def cleanup(self) -> None:
        """Remove the git worktree and any ephemeral directory created for it."""
        target = self._worktree_path
        if target is None:
            return
        self._worktree_path = None
        try:
            _run_git(self._repo_root, "worktree", "remove", "--force", str(target))
        except WorkspaceIsolationError:
            shutil.rmtree(target, ignore_errors=True)
            with contextlib.suppress(WorkspaceIsolationError):
                _run_git(self._repo_root, "worktree", "prune")
        if self._owns_temp_dir:
            shutil.rmtree(target.parent, ignore_errors=True)
            self._owns_temp_dir = False

    async def destroy(self, ref: WorkspaceRef) -> None:
        """Tear down this worktree when ``ref`` matches it."""
        if self._worktree_path is not None and ref.id == str(self._worktree_path):
            self.cleanup()

    def __enter__(self) -> Self:
        self.prepare()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        del exc_type, exc_val, exc_tb
        self.cleanup()

    async def __aenter__(self) -> Self:
        self.prepare()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        del exc_type, exc_val, exc_tb
        self.cleanup()


@dataclass(kw_only=True)
class DockerWorkspace(AbstractCapability[Any]):
    """Hermetic Docker/Podman container workspace for CI and unattended factory runs.

    Wraps Pydantic AI Harness's :class:`~pydantic_ai_harness.docker_sandbox.DockerSandbox`
    with safe defaults for software-factory builds: outbound internet access is off
    (``--network none``) unless explicitly enabled or pointed at a custom ``network``,
    resource limits (``memory``, ``cpus``) are first-class fields, and ``repo_path`` can
    be mounted directly into ``working_dir``.
    """

    image: str
    """Container image for the build, such as ``'python:3.13-slim'``."""

    repo_path: str | Path | None = None
    """Optional host repository path mounted into ``working_dir``."""

    working_dir: str = "/workspace"
    """Absolute directory inside the container where commands start."""

    allow_internet_access: bool = False
    """Whether the container gets outbound network access (defaults to ``--network none``)."""

    network: str | None = None
    """Optional Docker network name (for example, an egress-allowlist proxy network)."""

    memory: str | None = "2g"
    """Container memory limit passed as ``--memory``; ``None`` leaves it unbounded."""

    cpus: str | None = None
    """Optional CPU limit passed as ``--cpus``, such as ``'2'``."""

    user: str | None = None
    """Optional container user passed as ``--user``, such as ``'1000:1000'``."""

    env: Mapping[str, str] | None = field(default=None, repr=False)
    """Environment variables injected into every command in the container."""

    docker_args: Sequence[str] = ()
    """Additional raw ``docker run`` arguments appended after the typed options."""

    executable: str = "docker"
    """Container CLI to invoke (``'docker'`` or ``'podman'``)."""

    id: str | None = "docker_workspace"
    """Stable capability ID."""

    def __post_init__(self) -> None:
        if not self.image.strip():
            raise FactoryDefinitionError("DockerWorkspace", ["image must be a non-empty string"])
        if not self.working_dir.startswith("/"):
            raise FactoryDefinitionError(
                "DockerWorkspace",
                [f"working_dir must be an absolute POSIX path, got {self.working_dir!r}"],
            )
        if self.repo_path is not None:
            resolved = Path(self.repo_path).expanduser().resolve()
            if not resolved.is_dir():
                raise FactoryDefinitionError(
                    "DockerWorkspace",
                    [f"repo_path {self.repo_path!r} is not an existing directory"],
                )
            self.repo_path = resolved

    def build_docker_args(self) -> tuple[str, ...]:
        """Build the full tuple of ``docker run`` arguments passed to ``DockerSandbox``."""
        args: list[str] = []
        if self.repo_path is not None:
            args.extend(["--volume", f"{self.repo_path}:{self.working_dir}"])
        if self.network is not None:
            args.extend(["--network", self.network])
        if self.memory is not None:
            args.extend(["--memory", self.memory])
        if self.cpus is not None:
            args.extend(["--cpus", self.cpus])
        if self.user is not None:
            args.extend(["--user", self.user])
        args.extend(self.docker_args)
        return tuple(args)

    def to_sandbox(self) -> DockerContainer[Any]:
        """Construct the underlying Pydantic AI Harness ``DockerContainer`` capability."""
        # Docker refuses a second ``--network`` alongside ``--network none``.
        allow_internet = True if self.network is not None else self.allow_internet_access
        return DockerContainer(
            image=self.image,
            working_dir=self.working_dir,
            env=self.env,
            allow_internet_access=allow_internet,
            docker_args=self.build_docker_args(),
            executable=self.executable,
        )

    def get_workspace(
        self, ctx: RunContext[Any], *, ref: WorkspaceRef | None
    ) -> WorkspaceBackend | None:
        """Delegate workspace creation/attachment to ``DockerSandbox``."""
        return self.to_sandbox().get_workspace(ctx, ref=ref)

    async def destroy(self, ref: WorkspaceRef) -> None:
        """Delegate container teardown to ``DockerSandbox.destroy``."""
        await self.to_sandbox().destroy(ref)


__all__ = [
    "CloudSandboxWorkspace",
    "DockerWorkspace",
    "GitWorktreeWorkspace",
    "WorkspaceIsolationError",
    "ensure_workspace_capability",
    "is_workspace_capability",
    "worktree_permissions",
]
