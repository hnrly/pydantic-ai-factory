"""Tests for zero-config importlib.resources methodologies, layered overrides, and read_files."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.workspaces import SupportsRealpath, WorkspaceReadOnlyError

from pydantic_ai_factory.methodologies import (
    BUILTIN_METHODOLOGIES,
    ElephantGoldfish,
    PackageFolder,
    PackageResources,
    attach_skills,
    discover_directory_skill_names,
    discover_skill_names,
    elephant_goldfish,
    list_methodologies,
    load_directory_skills,
    load_layered_skills,
    load_packaged_skills,
    packaged_skills,
)

pytestmark = pytest.mark.anyio

EG_PACKAGE = "pydantic_ai_factory.methodologies._elephant_goldfish"


async def test_package_resources_reads_lists_and_rejects_writes_via_importlib_resources() -> None:
    backend = PackageResources(EG_PACKAGE, "skills")

    assert isinstance(backend, SupportsRealpath)
    assert backend.ref.provider == "package-resource"
    assert await backend.working_dir() == "/"
    assert await backend.exists("/design-interview/SKILL.md")
    assert await backend.realpath("/design-interview/SKILL.md") == "/design-interview/SKILL.md"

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


async def test_package_folder_supports_realpath_and_read_files_default(tmp_path: Path) -> None:
    skill_dir = tmp_path / "demo-skill"
    (skill_dir / "references").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Demo skill.\n---\nSee references/guide.md.\n",
        encoding="utf-8",
    )
    (skill_dir / "references" / "guide.md").write_text("# Guide\nDetails here.\n", encoding="utf-8")

    folder = PackageFolder(tmp_path)
    assert isinstance(folder, SupportsRealpath)
    assert await folder.realpath("/demo-skill/references/guide.md") == (
        "/demo-skill/references/guide.md"
    )

    skills = packaged_skills(tmp_path, include=("demo-skill",))
    assert skills.read_files is True


def test_discover_and_load_packaged_skills_zero_config() -> None:
    names = discover_skill_names(EG_PACKAGE)
    assert "design-interview" in names
    assert "design-resolve" in names
    assert "goldfish-comprehension" in names
    assert "goldfish-critique" in names

    skills = load_packaged_skills(EG_PACKAGE, include=("design-interview", "design-resolve"))
    assert skills is not None
    assert skills.read_files is True


async def test_load_layered_skills_overrides_bundled_and_preserves_unoverridden(
    tmp_path: Path,
) -> None:
    override_dir = tmp_path / "team-skills"
    (override_dir / "design-interview").mkdir(parents=True)
    (override_dir / "design-interview" / "SKILL.md").write_text(
        "---\nname: design-interview\ndescription: Team custom interview.\n---\nCustom body.\n",
        encoding="utf-8",
    )
    (override_dir / "team-extra").mkdir(parents=True)
    (override_dir / "team-extra" / "SKILL.md").write_text(
        "---\nname: team-extra\ndescription: Extra team skill.\n---\nExtra body.\n",
        encoding="utf-8",
    )

    assert discover_directory_skill_names(override_dir) == ("design-interview", "team-extra")
    assert load_directory_skills(tmp_path / "does-not-exist") is None

    layered = load_layered_skills(
        EG_PACKAGE,
        include=("design-interview", "design-resolve"),
        skills_dir=override_dir,
    )
    assert layered.read_files is True

    catalog = await layered.load()
    by_name = {skill.name: skill for skill in catalog.skills}
    assert set(by_name) == {"design-interview", "design-resolve", "team-extra"}
    assert by_name["design-interview"].description == "Team custom interview."
    assert "Custom body." in by_name["design-interview"].body
    assert by_name["design-resolve"].description != ""
    assert by_name["team-extra"].description == "Extra team skill."

    # Removing an override between runs restores the bundled skill cleanly on the same instance.
    (override_dir / "design-interview" / "SKILL.md").unlink()
    (override_dir / "design-interview").rmdir()
    restored = await layered.load()
    restored_by_name = {skill.name: skill for skill in restored.skills}
    assert set(restored_by_name) == {"design-interview", "design-resolve", "team-extra"}
    assert restored_by_name["design-interview"].description != "Team custom interview."
    assert "Custom body." not in restored_by_name["design-interview"].body


async def test_load_layered_skills_falls_back_when_override_dir_missing(tmp_path: Path) -> None:
    layered = load_layered_skills(
        EG_PACKAGE,
        include=("design-interview",),
        skills_dir=tmp_path / "missing",
    )
    catalog = await layered.load()
    assert [skill.name for skill in catalog.skills] == ["design-interview"]


async def test_read_skill_file_reads_bundled_reference_and_blocks_escape(tmp_path: Path) -> None:
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("TOP SECRET", encoding="utf-8")

    skills_root = tmp_path / "skills"
    refs_dir = skills_root / "alpha-skill" / "references"
    refs_dir.mkdir(parents=True)
    (skills_root / "alpha-skill" / "SKILL.md").write_text(
        "---\n"
        "name: alpha-skill\n"
        "description: Alpha skill with references.\n"
        "when_to_use: Use when testing read_skill_file.\n"
        "---\n"
        "Load references/checklist.md when needed.\n",
        encoding="utf-8",
    )
    (refs_dir / "checklist.md").write_text("# Checklist\n- Verify every claim.\n", encoding="utf-8")
    escape_link = refs_dir / "escape.md"
    os.symlink(secret_file, escape_link)

    skills = load_directory_skills(skills_root, read_files=True)
    assert skills is not None

    seen_reference_text: list[str] = []
    seen_escape_rejected: list[str] = []

    def scripted(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        step = sum(1 for msg in messages if isinstance(msg, ModelResponse))
        if step == 0:
            return ModelResponse(
                parts=[ToolCallPart(tool_name="load_capability", args={"id": "alpha-skill"})]
            )
        if step == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="read_skill_file",
                        args={"skill": "alpha-skill", "path": "references/checklist.md"},
                    )
                ]
            )
        if step == 2:
            for msg in messages:
                for part in msg.parts:
                    content = getattr(part, "content", "")
                    if isinstance(content, str) and "Verify every claim." in content:
                        seen_reference_text.append(content)
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="read_skill_file",
                        args={"skill": "alpha-skill", "path": "references/escape.md"},
                    )
                ]
            )
        for msg in messages:
            for part in msg.parts:
                content = getattr(part, "content", "")
                if isinstance(content, str) and "outside the directory" in content:
                    seen_escape_rejected.append(content)
        return ModelResponse(parts=[TextPart("done")])

    agent = Agent(FunctionModel(scripted), name="skill-reader", capabilities=[skills])
    result = await agent.run("Test reading a skill reference.")
    assert result.output == "done"
    assert seen_reference_text, "expected read_skill_file to return references/checklist.md"
    assert seen_escape_rejected, "expected escaping symlink to be rejected"


async def test_attach_skills_combines_capability_with_skills_for_run(tmp_path: Path) -> None:
    skills_root = tmp_path / "skills"
    (skills_root / "helper-skill").mkdir(parents=True)
    (skills_root / "helper-skill" / "SKILL.md").write_text(
        "---\nname: helper-skill\ndescription: Helper skill.\n---\nBody.\n",
        encoding="utf-8",
    )

    class _DemoCap(AbstractCapability[Any]):
        id = "demo_cap"

        def __init__(self, skills: AbstractCapability[Any] | None) -> None:
            self._skills = skills

        async def for_run(self, ctx: Any) -> AbstractCapability[Any]:
            return await attach_skills(_DemoCap(None), self._skills, ctx)

    skills = load_directory_skills(skills_root, read_files=True)
    cap = _DemoCap(skills)

    def scripted(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        step = sum(1 for msg in messages if isinstance(msg, ModelResponse))
        if step == 0:
            return ModelResponse(
                parts=[ToolCallPart(tool_name="load_capability", args={"id": "helper-skill"})]
            )
        return ModelResponse(parts=[TextPart("attached-ok")])

    agent = Agent(FunctionModel(scripted), name="attach-tester", capabilities=[cap])
    result = await agent.run("Load helper skill.")
    assert result.output == "attached-ok"


def test_list_methodologies_and_zero_config_elephant_goldfish() -> None:
    assert list_methodologies() == BUILTIN_METHODOLOGIES
    assert "elephant_goldfish" in list_methodologies()

    method = elephant_goldfish(model="test")
    assert isinstance(method, ElephantGoldfish)


def test_elephant_goldfish_exposes_read_skill_file_toolset_before_for_run() -> None:
    method = elephant_goldfish(model="test")
    toolset = method.get_toolset()
    assert toolset is not None
    # Durable runtimes (e.g. Temporal) inspect get_toolset() at agent construction time.
    inner_ids: list[str] = []

    def _collect(ts: Any) -> None:
        if getattr(ts, "id", None) is not None:
            inner_ids.append(ts.id)
        for child in getattr(ts, "toolsets", ()):
            _collect(child)

    _collect(toolset)
    assert "elephant-goldfish" in inner_ids
    assert any("skills" in ident for ident in inner_ids)


def test_pyproject_declares_software_and_evals_meta_extras() -> None:
    root = Path(__file__).resolve().parent.parent
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    extras = data["project"]["optional-dependencies"]
    assert "software" in extras
    assert "evals" in extras
    assert any("pydantic-ai-factory-software" in dep for dep in extras["software"])
    assert any("pydantic-ai-factory-evals" in dep for dep in extras["evals"])


async def test_all_13_bundled_skills_have_deep_structure_and_progressive_references() -> None:
    root = Path(__file__).resolve().parent.parent
    skill_roots = [
        (
            "pydantic_ai_factory.methodologies._elephant_goldfish",
            root / "src/pydantic_ai_factory/methodologies/_elephant_goldfish/skills",
        ),
        (
            "pydantic_ai_factory.methodologies._compartmentalized_review",
            root / "src/pydantic_ai_factory/methodologies/_compartmentalized_review/skills",
        ),
        (
            "pydantic_ai_factory.methodologies._holdout_verification",
            root / "src/pydantic_ai_factory/methodologies/_holdout_verification/skills",
        ),
        (
            "pydantic_ai_factory.methodologies._adversarial_refinement",
            root / "src/pydantic_ai_factory/methodologies/_adversarial_refinement/skills",
        ),
        (
            "pydantic_ai_factory_software",
            root / "packages/software/src/pydantic_ai_factory_software/skills",
        ),
    ]

    found_skills: list[str] = []
    for package, skills_dir in skill_roots:
        backend = PackageResources(package, "skills")
        catalog = await load_packaged_skills(package, "skills").load()
        loaded_by_name = {skill.name: skill for skill in catalog.skills}
        for folder in sorted(skills_dir.iterdir()):
            skill_md = folder / "SKILL.md"
            if not skill_md.is_file():
                continue
            found_skills.append(folder.name)
            parsed = loaded_by_name[folder.name]
            assert parsed.name == folder.name
            assert parsed.when_to_use, f"{folder.name} missing when_to_use frontmatter"
            assert "## The Iron Law" in parsed.body, f"{folder.name} missing Iron Law"
            assert "## Anti-Rationalization Table" in parsed.body, (
                f"{folder.name} missing Anti-Rationalization Table"
            )
            refs_dir = folder / "references"
            ref_files = sorted(refs_dir.glob("*.md")) if refs_dir.is_dir() else []
            assert ref_files, f"{folder.name} missing bundled references/*.md"
            for ref in ref_files:
                rel_path = f"/{folder.name}/references/{ref.name}"
                assert await backend.exists(rel_path)
                assert await backend.realpath(rel_path) == rel_path
                assert len(await backend.read_bytes(rel_path)) > 0

    assert len(found_skills) == 13

    design_doc = (
        root / "packages/software/src/pydantic_ai_factory_software/skills/design-doc/SKILL.md"
    ).read_text(encoding="utf-8")
    assert "Goal:" in design_doc
    assert "Mission:" not in design_doc
