"""Contract tests for Pydantic AI and Harness API boundaries.

Library code must never import a private Pydantic AI Harness module (one whose name
starts with ``_``). Where the core still relies on a private Pydantic AI symbol for
replay or output-retry sizing, these tests fail loudly if a Pydantic AI upgrade changes
that symbol's shape.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, cast

from pydantic_ai import Agent
from pydantic_ai._agent_graph import GraphAgentState
from pydantic_ai.usage import RunUsage

ROOT = Path(__file__).parent.parent
LIBRARY_TREES = (ROOT / "src", ROOT / "packages")


def _private_harness_imports(source: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] == "pydantic_ai_harness" and any(p.startswith("_") for p in parts[1:]):
                    found.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            parts = node.module.split(".")
            if parts[0] == "pydantic_ai_harness" and any(p.startswith("_") for p in parts[1:]):
                found.append(node.module)
    return found


def test_library_code_never_imports_a_private_harness_module() -> None:
    offending: dict[str, list[str]] = {}
    for tree in LIBRARY_TREES:
        for path in sorted(tree.rglob("*.py")):
            found = _private_harness_imports(path.read_text(encoding="utf-8"))
            if found:
                offending[path.relative_to(ROOT).as_posix()] = found
    assert offending == {}


def test_pydantic_ai_internals_used_by_station_replay_and_retries_still_match() -> None:
    from pydantic_ai.models.test import TestModel

    state = GraphAgentState(message_history=[], usage=RunUsage())
    assert state.message_history == []

    agent: Agent[None, str] = Agent(
        "test", name="contract-check", instructions="Be concise.", retries={"output": 3}
    )
    assert getattr(agent, "_max_output_retries", None) == 3
    assert isinstance(getattr(agent, "_output_validators", None), list)
    raw_instructions: Any = getattr(agent, "_instructions", None)
    assert isinstance(raw_instructions, list)
    instruction_items = cast(list[Any], raw_instructions)
    assert len(instruction_items) == 1
    first_instruction: Any = instruction_items[0]
    assert (
        first_instruction == "Be concise."
        or getattr(first_instruction, "instruction", None) == "Be concise."
    )

    override_model = TestModel()
    with agent.override(model=override_model):
        override = getattr(agent, "_override_model", None)
        assert override is not None and hasattr(override, "get")
        override_val = override.get()
        assert override_val is not None and getattr(override_val, "value", None) is override_model


def test_skill_frontmatter_ignores_indented_horizontal_rules(tmp_path: Path) -> None:
    from pydantic_ai_factory.methodologies._elephant_goldfish._skills import read_goldfish_skill

    skill_dir = tmp_path / "check"
    skill_dir.mkdir()
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text(
        "---\n"
        "name: check\n"
        "description: |\n"
        "  First line.\n"
        "  ---\n"
        "  Second line.\n"
        "metadata:\n"
        "  kinds: [gap]\n"
        "---\n"
        "Check everything.\n",
        encoding="utf-8",
    )

    loaded = read_goldfish_skill(skill_md)
    assert loaded.name == "check"
    assert loaded.kinds == ("gap",)
    assert loaded.job == "Check everything."


def test_skill_frontmatter_rejects_duplicate_keys(tmp_path: Path) -> None:
    import pytest

    from pydantic_ai_factory.methodologies._elephant_goldfish._skills import read_goldfish_skill

    skill_dir = tmp_path / "check"
    skill_dir.mkdir()
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text(
        "---\n"
        "name: check\n"
        "description: Check everything.\n"
        "metadata:\n"
        "  kinds: [gap]\n"
        "  kinds: [drift]\n"
        "---\n"
        "Check everything.\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicate key"):
        read_goldfish_skill(skill_md)
