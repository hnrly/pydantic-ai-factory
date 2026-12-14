"""Zero-config packaged skill loading via :mod:`importlib.resources`."""

from __future__ import annotations

import importlib.resources
import posixpath
from collections.abc import Collection, Sequence
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any, Never

from pydantic_ai.workspaces import (
    FileEntry,
    ReadOnlyWorkspace,
    Workspace,
    WorkspaceReadOnlyError,
    WorkspaceRef,
)
from pydantic_ai_harness.skills import DuplicateNames, Skills


class PackageResources:
    """Read-only workspace backend backed by :func:`importlib.resources.files`.

    Unlike ``Path(__file__).parent``, this works cleanly from wheels, editable installs,
    zipapps, Windows, and POSIX without assuming a filesystem path or current working
    directory.
    """

    def __init__(self, package: str, subdir: str = "skills") -> None:
        self._package = package
        self._subdir = subdir
        root: Traversable = importlib.resources.files(package)
        if subdir:
            for part in subdir.strip("/").split("/"):
                if part:
                    root = root.joinpath(part)
        self._root = root

    @classmethod
    def from_path(cls, directory: Path) -> PackageResources:
        """Create a cross-platform read-only backend rooted at a local ``Path``."""
        obj = cls.__new__(cls)
        obj._package = "local-skills"
        obj._subdir = directory.as_posix()
        obj._root = directory
        return obj

    @property
    def ref(self) -> WorkspaceRef:
        """The resource root's identity: provider ``package-resource`` and ``package/subdir``."""
        ident = f"{self._package}/{self._subdir}" if self._subdir else self._package
        return WorkspaceRef(provider="package-resource", id=ident)

    async def working_dir(self) -> str:
        return "/"

    def _node(self, path: str) -> Traversable:
        if not posixpath.isabs(path):
            raise ValueError(f"path must be absolute, got {path!r}")
        node = self._root
        for part in posixpath.normpath(path).split("/"):
            if part:
                node = node.joinpath(part)
        return node

    async def read_bytes(self, path: str) -> bytes:
        node = self._node(path)
        if node.is_dir():
            raise IsADirectoryError(path)
        return node.read_bytes()

    async def stat(self, path: str) -> FileEntry:
        node = self._node(path)
        if not node.is_dir() and not node.is_file():
            raise FileNotFoundError(path)
        is_dir = node.is_dir()
        size = None if is_dir else len(node.read_bytes())
        where = posixpath.normpath(path)
        return FileEntry(name=posixpath.basename(where), path=where, is_dir=is_dir, size=size)

    async def list_dir(self, path: str) -> Sequence[FileEntry]:
        where = posixpath.normpath(path)
        node = self._node(path)
        if not node.is_dir():
            raise NotADirectoryError(path)
        entries: list[FileEntry] = []
        for child in sorted(node.iterdir(), key=lambda c: c.name):
            is_dir = child.is_dir()
            if not is_dir and not child.is_file():
                continue
            size = None if is_dir else len(child.read_bytes())
            entries.append(
                FileEntry(
                    name=child.name,
                    path=posixpath.join(where, child.name),
                    is_dir=is_dir,
                    size=size,
                )
            )
        return entries

    async def exists(self, path: str) -> bool:
        node = self._node(path)
        return node.is_dir() or node.is_file()

    async def write_bytes(self, path: str, data: bytes) -> Never:
        raise WorkspaceReadOnlyError(f"{path} is in a package resource, which is read-only")

    async def make_dir(self, path: str) -> Never:
        raise WorkspaceReadOnlyError(f"{path} is in a package resource, which is read-only")

    async def remove(self, path: str) -> Never:
        raise WorkspaceReadOnlyError(f"{path} is in a package resource, which is read-only")


def discover_skill_names(package: str, subdir: str = "skills") -> tuple[str, ...]:
    """Return the sorted names of all skill folders (containing ``SKILL.md``) in ``package``."""
    resources = PackageResources(package, subdir)
    root = resources._root  # pyright: ignore[reportPrivateUsage]
    if not root.is_dir():
        return ()
    names = [
        child.name
        for child in root.iterdir()
        if child.is_dir() and child.joinpath("SKILL.md").is_file()
    ]
    return tuple(sorted(names))


def load_packaged_skills(
    package: str,
    subdir: str = "skills",
    *,
    include: Collection[str] | None = None,
    duplicate_names: DuplicateNames = "error",
) -> Skills[Any]:
    """Zero-config loader for Agent Skills bundled inside ``package`` via ``importlib.resources``.

    When ``include`` is omitted, every subfolder containing a ``SKILL.md`` is loaded
    automatically.
    """
    names = tuple(include) if include is not None else discover_skill_names(package, subdir)
    workspace = ReadOnlyWorkspace(Workspace(PackageResources(package, subdir)))
    return Skills(".", include=names, duplicate_names=duplicate_names, workspace=workspace)


def load_directory_skills(
    directory: str | Path,
    *,
    duplicate_names: DuplicateNames = "keep_first",
) -> Skills[Any] | None:
    """Load Agent Skills from a local directory without requiring an agent workspace.

    Works on both POSIX and Windows and returns ``None`` when ``directory`` does not exist.
    """
    root = Path(directory).expanduser()
    if not root.is_dir():
        return None
    workspace = ReadOnlyWorkspace(Workspace(PackageResources.from_path(root)))
    return Skills(
        ".",
        missing_directories="skip",
        duplicate_names=duplicate_names,
        workspace=workspace,
    )
