"""Verify the Claude, Codex, and Cursor plugin manifests and cross-agent skills."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast

import yaml

import pydantic_ai_factory

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / "plugins" / "factory"
PLUGIN_SKILLS_DIR = PLUGIN_DIR / "skills"
STANDALONE_SKILLS_DIR = ROOT / "skills"

EXPECTED_SKILLS = ("building-ai-factories", "building-software-factories")
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
_RELATIVE_MD_LINK = re.compile(r"\]\((\./[^)#]+)(?:#[^)]*)?\)")


def _load_json(path: Path) -> dict[str, Any]:
    return cast("dict[str, Any]", json.loads(path.read_text(encoding="utf-8")))


def _parse_frontmatter(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    match = _FRONTMATTER.match(text)
    assert match is not None, f"{path} is missing YAML frontmatter"
    parsed = yaml.safe_load(match.group(1))
    assert isinstance(parsed, dict), f"{path} frontmatter must be a mapping"
    return cast("dict[str, Any]", parsed)


def test_claude_codex_and_cursor_marketplace_manifests_point_to_factory_plugin() -> None:
    version = pydantic_ai_factory.__version__

    claude = _load_json(ROOT / ".claude-plugin" / "marketplace.json")
    assert claude["name"] == "pydantic-ai-factory"
    claude_plugins = claude["plugins"]
    assert len(claude_plugins) == 1
    assert claude_plugins[0]["name"] == "factory"
    assert claude_plugins[0]["version"] == version
    assert (ROOT / claude_plugins[0]["source"]).resolve() == PLUGIN_DIR.resolve()

    codex = _load_json(ROOT / ".agents" / "plugins" / "marketplace.json")
    assert codex["name"] == "pydantic-ai-factory"
    codex_plugins = codex["plugins"]
    assert len(codex_plugins) == 1
    assert codex_plugins[0]["name"] == "factory"
    assert codex_plugins[0]["policy"]["installation"] in {
        "NOT_AVAILABLE",
        "AVAILABLE",
        "INSTALLED_BY_DEFAULT",
    }
    assert codex_plugins[0]["policy"]["authentication"] in {"ON_INSTALL", "ON_USE"}
    assert (ROOT / codex_plugins[0]["source"]["path"]).resolve() == PLUGIN_DIR.resolve()

    cursor = _load_json(ROOT / ".cursor-plugin" / "marketplace.json")
    assert cursor["name"] == "pydantic-ai-factory"
    cursor_plugins = cursor["plugins"]
    assert len(cursor_plugins) == 1
    assert cursor_plugins[0]["name"] == "factory"
    assert (ROOT / cursor_plugins[0]["source"]).resolve() == PLUGIN_DIR.resolve()


def test_plugin_manifests_match_package_version_and_paths() -> None:
    version = pydantic_ai_factory.__version__

    for rel in (
        ".claude-plugin/plugin.json",
        ".codex-plugin/plugin.json",
        ".cursor-plugin/plugin.json",
    ):
        manifest = _load_json(PLUGIN_DIR / rel)
        assert manifest["name"] == "factory"
        assert manifest["version"] == version
        if "skills" in manifest:
            assert (PLUGIN_DIR / manifest["skills"]).resolve() == PLUGIN_SKILLS_DIR.resolve()


def test_each_skill_has_valid_frontmatter_and_resolving_reference_links() -> None:
    version = pydantic_ai_factory.__version__
    found = tuple(sorted(p.name for p in PLUGIN_SKILLS_DIR.iterdir() if p.is_dir()))
    assert found == EXPECTED_SKILLS

    for skill_name in EXPECTED_SKILLS:
        skill_dir = PLUGIN_SKILLS_DIR / skill_name
        skill_md = skill_dir / "SKILL.md"
        assert skill_md.is_file()

        meta = _parse_frontmatter(skill_md)
        assert meta["name"] == skill_name
        assert isinstance(meta["description"], str) and len(meta["description"]) > 40
        assert meta["license"] == "MIT"
        assert "3.11" in str(meta["compatibility"])
        assert meta["metadata"]["version"] == version
        assert meta["metadata"]["author"] == "hnrly"

        body = skill_md.read_text(encoding="utf-8")
        links = _RELATIVE_MD_LINK.findall(body)
        assert links, f"{skill_md} should link to at least one reference file"
        for rel_target in links:
            target = (skill_dir / rel_target).resolve()
            assert target.is_file(), f"broken link {rel_target!r} in {skill_md}"


def test_standalone_skills_directory_is_byte_identical_to_plugin_skills() -> None:
    plugin_files = {
        p.relative_to(PLUGIN_SKILLS_DIR).as_posix(): p.read_bytes()
        for p in PLUGIN_SKILLS_DIR.rglob("*")
        if p.is_file()
    }
    standalone_files = {
        p.relative_to(STANDALONE_SKILLS_DIR).as_posix(): p.read_bytes()
        for p in STANDALONE_SKILLS_DIR.rglob("*")
        if p.is_file()
    }
    assert standalone_files == plugin_files
