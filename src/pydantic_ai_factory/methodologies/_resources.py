"""Zero-config packaged skill loading, layered overrides, and attachment helpers."""

from __future__ import annotations

import copy
import importlib.resources
import os
import posixpath
from collections.abc import Callable, Collection, Sequence
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any, Never, cast

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability, CombinedCapability
from pydantic_ai.toolsets import AbstractToolset, AgentToolset, CombinedToolset
from pydantic_ai.workspaces import (
    FileEntry,
    ReadOnlyWorkspace,
    Workspace,
    WorkspaceReadOnlyError,
    WorkspaceRef,
)
from pydantic_ai_harness.skills import DuplicateNames, Skills


def resolve_contained_realpath(root: Path, path: str) -> str:
    """Resolve ``path`` inside ``root``, preserving symlink containment.

    Implements the ``SupportsRealpath`` contract for read-only local/package backends:
    returns a normalised absolute POSIX path inside ``/`` when the resolved target stays
    within ``root``, or an unmatchable ``/__outside__/...`` path when a symlink or ``..``
    escapes ``root`` so ``pydantic_ai_harness.Skills`` refuses the read cleanly.
    """
    if not posixpath.isabs(path):
        raise ValueError(f"path must be absolute, got {path!r}")
    root_real = root.resolve()
    raw_parts = [part for part in path.split("/") if part]
    raw_target = os.path.join(str(root_real), *raw_parts) if raw_parts else str(root_real)
    resolved = Path(os.path.realpath(raw_target))
    try:
        rel = resolved.relative_to(root_real)
    except ValueError:
        return f"/__outside__/{resolved.name or 'escaped'}"
    return "/" if rel == Path(".") else "/" + rel.as_posix()


class PackageResources:
    """Read-only workspace backend backed by :func:`importlib.resources.files`.

    Unlike ``Path(__file__).parent``, this works cleanly from wheels, editable installs,
    zipapps, Windows, and POSIX without assuming a filesystem path or current working
    directory. Implements :class:`~pydantic_ai.workspaces.SupportsRealpath` so
    ``pydantic_ai_harness.Skills(..., read_files=True)`` can safely read bundled
    ``references/`` files.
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

    async def realpath(self, path: str) -> str:
        """Resolve ``path`` within this resource root for ``SupportsRealpath``."""
        if not posixpath.isabs(path):
            raise ValueError(f"path must be absolute, got {path!r}")
        if isinstance(self._root, Path):
            return resolve_contained_realpath(self._root, path)
        return posixpath.normpath(path)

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


def discover_directory_skill_names(directory: str | Path) -> tuple[str, ...]:
    """Return the sorted names of all skill folders (containing ``SKILL.md``) in ``directory``."""
    root = Path(directory).expanduser()
    if not root.is_dir():
        return ()
    names = [
        child.name for child in root.iterdir() if child.is_dir() and (child / "SKILL.md").is_file()
    ]
    return tuple(sorted(names))


def load_packaged_skills(
    package: str,
    subdir: str = "skills",
    *,
    include: Collection[str] | None = None,
    duplicate_names: DuplicateNames = "error",
    read_files: bool = True,
) -> Skills[Any]:
    """Zero-config loader for Agent Skills bundled inside ``package`` via ``importlib.resources``.

    When ``include`` is omitted, every subfolder containing a ``SKILL.md`` is loaded
    automatically. ``read_files=True`` is enabled by default so models can progressively
    read bundled ``references/`` files through ``pydantic_ai_harness.Skills``.
    """
    names = tuple(include) if include is not None else discover_skill_names(package, subdir)
    workspace = ReadOnlyWorkspace(Workspace(PackageResources(package, subdir)))
    return Skills(
        ".",
        include=names,
        duplicate_names=duplicate_names,
        workspace=workspace,
        read_files=read_files,
    )


def load_directory_skills(
    directory: str | Path,
    *,
    include: Collection[str] | None = None,
    duplicate_names: DuplicateNames = "keep_first",
    read_files: bool = True,
) -> Skills[Any] | None:
    """Load Agent Skills from a local directory without requiring an agent workspace.

    Works on both POSIX and Windows and returns ``None`` when ``directory`` does not exist.
    """
    root = Path(directory).expanduser()
    if not root.is_dir():
        return None
    workspace = ReadOnlyWorkspace(Workspace(PackageResources.from_path(root)))
    if include is not None:
        return Skills(
            ".",
            include=tuple(include),
            missing_directories="skip",
            duplicate_names=duplicate_names,
            workspace=workspace,
            read_files=read_files,
        )
    return Skills(
        ".",
        missing_directories="skip",
        duplicate_names=duplicate_names,
        workspace=workspace,
        read_files=read_files,
    )


def _normalize_skill_dirs(
    skills_dir: str | Path | Sequence[str | Path] | None,
) -> tuple[Path, ...]:
    if skills_dir is None:
        return ()
    if isinstance(skills_dir, (str, Path)):
        return (Path(skills_dir).expanduser(),)
    return tuple(Path(item).expanduser() for item in skills_dir)


def load_layered_skills(
    package: str,
    subdir: str = "skills",
    *,
    include: Collection[str] | None = None,
    skills_dir: str | Path | Sequence[str | Path] | None = None,
    duplicate_names: DuplicateNames = "keep_first",
    read_files: bool = True,
) -> Skills[Any]:
    """Load bundled package skills with optional ``skills_dir`` overrides layered on top.

    Override directories take precedence over bundled skills with the same name while
    preserving any non-overridden bundled skills and any extra team skills in
    ``skills_dir``. Missing override directories are skipped cleanly. Layers are merged
    into a single catalogue via :meth:`pydantic_ai_harness.Skills.combine`.
    """
    bundled_names = tuple(include) if include is not None else discover_skill_names(package, subdir)
    override_dirs = _normalize_skill_dirs(skills_dir)

    layers: list[Skills[Any]] = []
    claimed_names: set[str] = set()
    for directory in override_dirs:
        if not directory.is_dir():
            continue
        dir_names = discover_directory_skill_names(directory)
        new_names = tuple(name for name in dir_names if name not in claimed_names)
        if not new_names:
            continue
        layer = load_directory_skills(
            directory,
            include=new_names,
            duplicate_names=duplicate_names,
            read_files=read_files,
        )
        if layer is not None:
            layers.append(layer)
            claimed_names.update(new_names)

    remaining_bundled = tuple(name for name in bundled_names if name not in claimed_names)
    if remaining_bundled or not layers:
        layers.append(
            load_packaged_skills(
                package,
                subdir,
                include=remaining_bundled,
                duplicate_names=duplicate_names,
                read_files=read_files,
            )
        )

    if len(layers) == 1:
        return layers[0]
    return cast("Skills[Any]", Skills.combine(layers))


async def attach_skills(
    capability: AbstractCapability[Any],
    skills: AbstractCapability[Any] | None,
    ctx: RunContext[Any],
) -> AbstractCapability[Any]:
    """Attach a methodology's ``Skills`` capability for a single run via ``CombinedCapability``.

    When ``skills`` is ``None``, returns ``capability`` unchanged. Otherwise runs
    ``await skills.for_run(ctx)`` and returns ``CombinedCapability([capability, loaded])``.
    """
    if skills is None:
        return capability
    loaded = await skills.for_run(ctx)
    return CombinedCapability([capability, loaded])


def apply_with_skills(
    capability: AbstractCapability[Any],
    skills: AbstractCapability[Any] | None,
    visitor: Callable[[AbstractCapability[Any]], None],
) -> None:
    """Visit ``capability`` and its attached ``skills`` capability if present."""
    visitor(capability)
    if skills is not None:
        skills.apply(visitor)


def visit_and_replace_skills(
    capability: AbstractCapability[Any],
    skills: AbstractCapability[Any] | None,
    visitor: Callable[[AbstractCapability[Any]], AbstractCapability[Any] | None],
    *,
    attr: str = "_skills",
) -> AbstractCapability[Any] | None:
    """Visit and optionally replace ``capability`` or its attached ``skills`` attribute."""
    replaced = visitor(capability)
    if replaced is not capability:
        return replaced
    updated = skills.visit_and_replace(visitor) if skills is not None else None
    if updated is skills:
        return capability
    changed = copy.copy(capability)
    setattr(changed, attr, updated)
    return changed


def toolset_with_skills(
    toolset: AbstractToolset[Any] | None,
    skills: AbstractCapability[Any] | None,
) -> AgentToolset[Any] | None:
    """Combine a methodology's own toolset with its attached ``Skills`` toolset.

    Exposing the child ``Skills`` toolset from ``get_toolset()`` lets durable engines
    (such as Temporal) register ``read_skill_file`` at agent construction time, before
    ``for_run()`` detaches ``_skills`` into a sibling ``CombinedCapability`` entry.
    """
    skills_toolset = skills.get_toolset() if skills is not None else None
    if toolset is None:
        return skills_toolset
    if skills_toolset is None:
        return toolset
    if isinstance(skills_toolset, AbstractToolset):
        return CombinedToolset([toolset, cast("AbstractToolset[Any]", skills_toolset)])
    return toolset
