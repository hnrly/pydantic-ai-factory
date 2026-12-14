"""Tests for zero-config importlib.resources methodologies and meta-extras."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from pydantic_ai.workspaces import WorkspaceReadOnlyError

from pydantic_ai_factory.methodologies import (
    BUILTIN_METHODOLOGIES,
    ElephantGoldfish,
    PackageResources,
    discover_skill_names,
    elephant_goldfish,
    list_methodologies,
    load_packaged_skills,
)

pytestmark = pytest.mark.anyio

EG_PACKAGE = "pydantic_ai_factory.methodologies._elephant_goldfish"


async def test_package_resources_reads_lists_and_rejects_writes_via_importlib_resources() -> None:
    backend = PackageResources(EG_PACKAGE, "skills")

    assert backend.ref.provider == "package-resource"
    assert await backend.working_dir() == "/"
    assert await backend.exists("/design-interview/SKILL.md")

    entries = await backend.list_dir("/")
    names = {entry.name for entry in entries}
    assert {"design-interview", "design-resolve"}.issubset(names)

    stat = await backend.stat("/design-interview/SKILL.md")
    assert stat.is_dir is False
    assert stat.size is not None and stat.size > 0

    content = await backend.read_bytes("/design-interview/SKILL.md")
    assert b"design-interview" in content

    with pytest.raises(WorkspaceReadOnlyError):
        await backend.write_bytes("/new.txt", b"no")


def test_discover_and_load_packaged_skills_zero_config() -> None:
    names = discover_skill_names(EG_PACKAGE)
    assert "design-interview" in names
    assert "design-resolve" in names
    assert "goldfish-comprehension" in names
    assert "goldfish-critique" in names

    skills = load_packaged_skills(EG_PACKAGE, include=("design-interview", "design-resolve"))
    assert skills is not None


def test_list_methodologies_and_zero_config_elephant_goldfish() -> None:
    assert list_methodologies() == BUILTIN_METHODOLOGIES
    assert "elephant_goldfish" in list_methodologies()

    method = elephant_goldfish(model="test")
    assert isinstance(method, ElephantGoldfish)


def test_pyproject_declares_software_and_evals_meta_extras() -> None:
    root = Path(__file__).resolve().parent.parent
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    extras = data["project"]["optional-dependencies"]
    assert "software" in extras
    assert "evals" in extras
    assert any("pydantic-ai-factory-software" in dep for dep in extras["software"])
    assert any("pydantic-ai-factory-evals" in dep for dep in extras["evals"])
