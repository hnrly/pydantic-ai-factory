"""Tests for SystematicDebugging, CodeSimplification, and SpecDriven(constitution, delta_mode)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import (
    Artifact,
    Evidence,
    Goal,
    MemoryStore,
    Producer,
    StationContext,
    station,
)
from pydantic_ai_factory.methodologies import PackageResources, load_packaged_skills
from pydantic_ai_factory_software.methodologies import (
    CodeSimplification,
    CodeSimplificationReport,
    ConstitutionCheck,
    DebuggingHypothesis,
    DebuggingReport,
    SimplificationChange,
    SpecCoverageReport,
    SpecCriterionStatus,
    SpecDeltaEntry,
    SpecDriven,
    SystematicDebugging,
    code_simplification,
    list_software_methodologies,
    spec_driven,
    systematic_debugging,
)

pytestmark = pytest.mark.anyio


def _artifact(payload: Any) -> Artifact[Any]:
    return Artifact.create(payload, produced_by=Producer(station="build", run_id="test-run"))


def test_new_software_methodologies_are_registered_and_constructed() -> None:
    names = list_software_methodologies()
    assert "systematic_debugging" in names
    assert "code_simplification" in names
    assert "verification_before_completion" in names
    assert "compound_learning" in names
    assert "fresh_context_loop" in names
    assert isinstance(systematic_debugging(), SystematicDebugging)
    assert isinstance(code_simplification(), CodeSimplification)
    assert isinstance(spec_driven(), SpecDriven)


async def test_new_software_methodology_skills_bundle_iron_laws_and_references() -> None:
    for skill_name, ref_name in (
        ("systematic-debugging", "four-phase-protocol.md"),
        ("code-simplification", "simplification-checklist.md"),
    ):
        catalog = await load_packaged_skills(
            "pydantic_ai_factory_software", "skills", include=(skill_name,)
        ).load()
        assert [s.name for s in catalog.skills] == [skill_name]
        skill = catalog.skills[0]
        assert skill.when_to_use
        assert "## The Iron Law" in skill.body
        assert "## Anti-Rationalization Table" in skill.body
        backend = PackageResources("pydantic_ai_factory_software", "skills")
        assert await backend.exists(f"/{skill_name}/references/{ref_name}")


async def test_systematic_debugging_retries_then_passes_with_confirmed_cause() -> None:
    method = systematic_debugging(require_regression_test=True, max_failed_hypotheses=3)

    def scripted(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        step = sum(1 for msg in messages if isinstance(msg, ModelResponse))
        if step == 0:
            return ModelResponse(parts=[TextPart("patched it")])
        if step == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="record_debugging_report",
                        args={
                            "report": {
                                "reproduction": "uv run pytest tests/test_auth.py -q",
                                "root_cause": "Lookup key was not lowercased before comparison",
                                "hypotheses": [
                                    {
                                        "hypothesis": "Clock skew on expiry",
                                        "experiment": "Inspect expires_at tzinfo",
                                        "observed": "Both UTC, not expired",
                                        "confirmed": False,
                                    },
                                    {
                                        "hypothesis": "Mixed-case key mismatch",
                                        "experiment": "Log stored vs lookup key",
                                        "observed": "Stored lowercased, lookup mixed-case",
                                        "confirmed": True,
                                    },
                                ],
                                "regression_test": "tests/test_auth.py::test_mixed_case_lookup",
                                "fix_summary": "Normalise lookup key via _normalise_key()",
                            }
                        },
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("root cause fixed with regression test")])

    agent = Agent(FunctionModel(scripted), name="debugger", capabilities=[method])

    @station(gate=method.gate, agents=(agent,))
    async def debug(ctx: StationContext[Any], goal: Goal) -> str:
        return (await ctx.run_agent(agent, goal.objective)).output

    store = MemoryStore()
    result = await debug.run(Goal("Fix auth token refresh bug"), store=store)

    assert result.outcome == "passed"
    reports = [
        (await store.get(ref, DebuggingReport)).payload
        for ref in result.evidence
        if ref.type == "DebuggingReport"
    ]
    assert len(reports) == 1
    assert reports[0].escalate_architecture is False
    assert len(reports[0].hypotheses) == 2


def test_systematic_debugging_gate_flags_architectural_escalation() -> None:
    method = systematic_debugging(max_failed_hypotheses=2)
    escalated = DebuggingReport(
        reproduction="pytest -k test_sync",
        hypotheses=(
            DebuggingHypothesis(hypothesis="h1", experiment="e1", observed="o1", confirmed=False),
            DebuggingHypothesis(hypothesis="h2", experiment="e2", observed="o2", confirmed=False),
        ),
        escalate_architecture=True,
    )
    verdict = method.judge(_artifact("out"), Evidence([_artifact(escalated)]))
    assert verdict.judgement == "failed"
    assert "escalation" in verdict.reasons[0]


async def test_code_simplification_passes_when_verified_and_behaviour_preserved() -> None:
    method = code_simplification(require_verification=True)

    def scripted(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        step = sum(1 for msg in messages if isinstance(msg, ModelResponse))
        if step == 0:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="record_simplification_report",
                        args={
                            "report": {
                                "reviewed_files": ["src/auth.py"],
                                "changes": [
                                    {
                                        "path": "src/auth.py",
                                        "kind": "flatten_nesting",
                                        "before_summary": "3-level nested if/else",
                                        "after_summary": "Early return guard clauses",
                                        "behaviour_preserved": True,
                                    }
                                ],
                                "verification_command": "uv run pytest tests/test_auth.py",
                                "verification_passed": True,
                            }
                        },
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("simplified cleanly")])

    agent = Agent(FunctionModel(scripted), name="simplifier", capabilities=[method])

    @station(gate=method.gate, agents=(agent,))
    async def simplify(ctx: StationContext[Any], goal: Goal) -> str:
        return (await ctx.run_agent(agent, goal.objective)).output

    result = await simplify.run(Goal("Simplify auth changes"), store=MemoryStore())
    assert result.outcome == "passed"


def test_code_simplification_gate_rejects_broken_behaviour_or_failed_verification() -> None:
    method = code_simplification(require_verification=True)
    broken = CodeSimplificationReport(
        reviewed_files=("src/auth.py",),
        changes=(
            SimplificationChange(
                path="src/auth.py",
                kind="dead_code",
                before_summary="branch",
                after_summary="removed",
                behaviour_preserved=False,
            ),
        ),
        verification_command="pytest",
        verification_passed=True,
    )
    assert method.judge(_artifact("out"), Evidence([_artifact(broken)])).judgement == "failed"

    unverified = CodeSimplificationReport(
        reviewed_files=("src/auth.py",),
        verification_command="pytest",
        verification_passed=False,
    )
    assert method.judge(_artifact("out"), Evidence([_artifact(unverified)])).judgement == "failed"


async def test_spec_driven_constitution_and_delta_mode_enforce_compliance(
    tmp_path: Path,
) -> None:
    constitution_file = tmp_path / "constitution.md"
    constitution_file.write_text(
        "# Constitution\n\n- Core package must stay domain-agnostic\n- Never break public API\n",
        encoding="utf-8",
    )
    method = spec_driven(
        expected_criteria=("Support delta mode",),
        constitution=constitution_file,
        delta_mode=True,
    )
    instructions = method.get_instructions()
    assert instructions is not None
    assert "Core package must stay domain-agnostic" in instructions
    assert "ADDED" in instructions and "MODIFIED" in instructions and "REMOVED" in instructions

    def scripted(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        step = sum(1 for msg in messages if isinstance(msg, ModelResponse))
        if step == 0:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="record_spec_coverage",
                        args={
                            "criteria": [
                                {
                                    "criterion": "Support delta mode",
                                    "satisfied": True,
                                    "evidence": "test_spec_driven_constitution_and_delta_mode",
                                }
                            ],
                            "constitution_checks": [
                                {
                                    "principle": "Core package must stay domain-agnostic",
                                    "respected": True,
                                    "evidence": "uv run lint-imports kept both contracts",
                                },
                                {
                                    "principle": "Never break public API",
                                    "respected": True,
                                    "evidence": "Existing SpecDriven exports unchanged",
                                },
                            ],
                            "deltas": [
                                {
                                    "operation": "ADDED",
                                    "requirement": (
                                        "SpecDriven supports constitution and delta_mode"
                                    ),
                                    "rationale": "Enable Spec Kit and OpenSpec workflows",
                                }
                            ],
                        },
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("spec coverage verified")])

    agent = Agent(FunctionModel(scripted), name="spec-builder", capabilities=[method])

    @station(gate=method.gate, agents=(agent,))
    async def build(ctx: StationContext[Any], goal: Goal) -> str:
        return (await ctx.run_agent(agent, goal.objective)).output

    result = await build.run(Goal("Implement delta mode"), store=MemoryStore())
    assert result.outcome == "passed"


def test_spec_driven_gate_rejects_missing_constitution_or_missing_deltas() -> None:
    method = spec_driven(
        constitution=("No silent fallbacks",),
        delta_mode=True,
    )
    only_criteria = SpecCoverageReport(
        criteria=(SpecCriterionStatus(criterion="c1", satisfied=True, evidence="ok"),)
    )
    assert (
        method.judge(_artifact("out"), Evidence([_artifact(only_criteria)])).judgement == "failed"
    )

    violated_constitution = SpecCoverageReport(
        criteria=(SpecCriterionStatus(criterion="c1", satisfied=True, evidence="ok"),),
        constitution_checks=(
            ConstitutionCheck(principle="No silent fallbacks", respected=False, evidence=""),
        ),
        deltas=(SpecDeltaEntry(operation="MODIFIED", requirement="r1", rationale="update"),),
    )
    assert (
        method.judge(_artifact("out"), Evidence([_artifact(violated_constitution)])).judgement
        == "failed"
    )

    missing_deltas = SpecCoverageReport(
        criteria=(SpecCriterionStatus(criterion="c1", satisfied=True, evidence="ok"),),
        constitution_checks=(
            ConstitutionCheck(principle="No silent fallbacks", respected=True, evidence="checked"),
        ),
    )
    assert (
        method.judge(_artifact("out"), Evidence([_artifact(missing_deltas)])).judgement == "failed"
    )


async def test_new_software_methodologies_work_with_test_model() -> None:
    agent = Agent(
        TestModel(call_tools=[]),
        name="tm-sw-agent",
        capabilities=[
            SystematicDebugging(require_regression_test=False, max_retries=0),
            CodeSimplification(require_verification=False, max_retries=0),
        ],
    )
    result = await agent.run("smoke test")
    assert isinstance(result.output, str)
