"""Workspace isolation tests: GitWorktreeWorkspace, DockerWorkspace, CloudSandboxWorkspace."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import LocalWorkspace
from pydantic_ai.models.test import TestModel
from pydantic_ai.workspaces import Workspace, WorkspaceBackend, WorkspaceRef
from pydantic_ai_harness.docker_container import DockerContainer
from pydantic_ai_harness.permissions import DEFAULT_ASK_COMMANDS, Permissions

from pydantic_ai_factory import FactoryDefinitionError
from pydantic_ai_factory_software import (
    CloudSandboxWorkspace,
    DockerWorkspace,
    GitWorktreeWorkspace,
    WorkspaceIsolationError,
    ensure_workspace_capability,
    is_workspace_capability,
    worktree_permissions,
)


def _init_git_repo(path: Path) -> str:
    """Create a minimal git repository with one commit and return its HEAD SHA."""
    subprocess.run(["git", "init", "-b", "main"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=str(path),
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=str(path),
        check=True,
        capture_output=True,
    )
    (path / "app.py").write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "initial commit"],
        cwd=str(path),
        check=True,
        capture_output=True,
    )
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(path),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return sha


@pytest.mark.posix_only
def test_git_worktree_isolates_edits_from_main_checkout_and_cleans_up(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    head_sha = _init_git_repo(repo)

    with GitWorktreeWorkspace(repo) as wt:
        assert wt.worktree_path is not None
        assert wt.worktree_path.is_dir()
        assert wt.worktree_path != repo
        assert wt.base_sha == head_sha

        # Edit an existing file and create a new untracked file inside the worktree.
        (wt.worktree_path / "app.py").write_text(
            "def greet() -> str:\n    return 'hello'\n", encoding="utf-8"
        )
        (wt.worktree_path / "notes.txt").write_text("new file\n", encoding="utf-8")

        # Main checkout is completely untouched.
        assert (repo / "app.py").read_text(encoding="utf-8") == (
            "def greet() -> str:\n    return 'hi'\n"
        )
        assert not (repo / "notes.txt").exists()

        # Diff and changed_files include both modified and newly created files.
        files = wt.changed_files()
        assert files == ["app.py", "notes.txt"]
        patch = wt.diff()
        assert "hello" in patch
        assert "new file" in patch
        created_path = wt.worktree_path

    # Cleanup removes the worktree directory cleanly.
    assert not created_path.exists()
    assert wt.worktree_path is None


@pytest.mark.posix_only
def test_git_worktree_workspace_supplies_pydantic_ai_agent_workspace(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)

    seen_working_dir: list[str] = []

    with GitWorktreeWorkspace(repo) as wt:
        agent = Agent(TestModel(call_tools=["check_ws"]), name="wt-check", capabilities=[wt])

        @agent.tool
        async def check_ws(ctx: RunContext[Any]) -> str:
            ws = ctx.workspace
            assert isinstance(ws, Workspace)
            wd = await ws.working_dir()
            seen_working_dir.append(wd)
            return await ws.read_text("app.py")

        result = agent.run_sync("read app.py")
        assert result.output is not None
        assert seen_working_dir == [str(wt.worktree_path)]


def test_git_worktree_rejects_missing_repo_path(tmp_path: Path) -> None:
    with pytest.raises(FactoryDefinitionError, match="not an existing directory"):
        GitWorktreeWorkspace(tmp_path / "does-not-exist")


def test_git_worktree_diff_before_prepare_raises(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    wt = GitWorktreeWorkspace(repo)
    with pytest.raises(WorkspaceIsolationError, match="not been prepared"):
        wt.diff()


def test_worktree_permissions_builds_harness_permissions_in_auto_mode() -> None:
    perms = worktree_permissions()
    assert isinstance(perms, Permissions)
    assert perms.mode == "auto"
    assert tuple(perms.ask_commands) == DEFAULT_ASK_COMMANDS


def test_docker_workspace_builds_hermetic_args_and_validates_config(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    ws = DockerWorkspace(
        image="python:3.13-slim",
        repo_path=repo,
        memory="4g",
        cpus="2",
        user="1000:1000",
        docker_args=("--read-only",),
    )
    assert ws.allow_internet_access is False
    args = ws.build_docker_args()
    assert args == (
        "--volume",
        f"{repo.resolve()}:/workspace",
        "--memory",
        "4g",
        "--cpus",
        "2",
        "--user",
        "1000:1000",
        "--read-only",
    )

    with pytest.raises(FactoryDefinitionError, match="image"):
        DockerWorkspace(image="   ")

    with pytest.raises(FactoryDefinitionError, match="absolute POSIX path"):
        DockerWorkspace(image="python:3.13-slim", working_dir="relative/path")

    with pytest.raises(FactoryDefinitionError, match="not an existing directory"):
        DockerWorkspace(image="python:3.13-slim", repo_path=tmp_path / "missing")


def test_docker_workspace_custom_network_avoids_conflicting_network_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class FakeSandbox:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setattr("pydantic_ai_factory_software.workspaces.DockerContainer", FakeSandbox)

    ws = DockerWorkspace(image="python:3.13-slim", network="factory-egress-allowlist")
    ws.to_sandbox()
    assert captured["allow_internet_access"] is True
    assert "--network" in captured["docker_args"]
    assert "factory-egress-allowlist" in captured["docker_args"]


def test_cloud_sandbox_workspace_protocol_matches_harness_and_software_sandboxes(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)

    wt = GitWorktreeWorkspace(repo)
    dw = DockerWorkspace(image="python:3.13-slim")

    assert isinstance(wt, CloudSandboxWorkspace)
    assert isinstance(dw, CloudSandboxWorkspace)
    assert issubclass(DockerContainer, CloudSandboxWorkspace)
    assert is_workspace_capability(wt)
    assert is_workspace_capability(dw)
    if os.name == "posix":
        assert is_workspace_capability(LocalWorkspace(repo))
    assert not is_workspace_capability("not-a-workspace")

    assert ensure_workspace_capability(wt, where="station 'build'") is wt
    with pytest.raises(FactoryDefinitionError, match="not a workspace"):
        ensure_workspace_capability(object(), where="station 'build'")


def test_custom_cloud_sandbox_satisfies_protocol() -> None:
    class ModalLikeSandbox:
        def get_workspace(
            self, ctx: RunContext[Any], *, ref: WorkspaceRef | None
        ) -> WorkspaceBackend | None:
            del ctx, ref
            return None

        async def destroy(self, ref: WorkspaceRef) -> None:
            del ref

    assert isinstance(ModalLikeSandbox(), CloudSandboxWorkspace)


@pytest.mark.posix_only
def test_git_worktree_handles_non_ascii_paths_and_preserves_crlf_and_non_utf8_bytes(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)

    with GitWorktreeWorkspace(repo) as wt:
        assert wt.worktree_path is not None
        (wt.worktree_path / "café.md").write_bytes(b"line1\r\nline2\r\n")
        (wt.worktree_path / "latin1.txt").write_bytes(b"caf\xe9\r\n")

        assert wt.changed_files() == ["café.md", "latin1.txt"]
        patch = wt.diff()
        assert "line1\r\n" in patch
        assert "latin1.txt" in patch


@pytest.mark.posix_only
def test_git_worktree_isolates_independent_runs_and_reattaches_across_workers(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)

    shared_cap = GitWorktreeWorkspace(repo)
    seen_dirs: list[str] = []

    agent = Agent(TestModel(call_tools=["record_dir"]), name="multi-run", capabilities=[shared_cap])

    @agent.tool
    async def record_dir(ctx: RunContext[Any]) -> str:
        ws = ctx.workspace
        assert isinstance(ws, Workspace)
        wd = await ws.working_dir()
        seen_dirs.append(wd)
        return wd

    agent.run_sync("first run")
    agent.run_sync("second run")
    assert len(seen_dirs) == 2
    assert seen_dirs[0] != seen_dirs[1]

    # Worker handoff: a fresh capability instance reattaches to an existing worktree ref.
    with GitWorktreeWorkspace(repo) as origin:
        origin_backend = origin.get_workspace(None, ref=None)  # type: ignore[arg-type]
        assert origin_backend is not None
        ref = origin_backend.ref
        worker_cap = GitWorktreeWorkspace(repo)
        reattached = worker_cap.get_workspace(None, ref=ref)  # type: ignore[arg-type]
        assert reattached is not None
        assert reattached.ref == ref
