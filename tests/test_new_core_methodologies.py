"""Tests for VerificationBeforeCompletion, CompoundLearning, and FreshContextLoop."""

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
from pydantic_ai_factory.methodologies import (
    CompoundLearning,
    CompoundLearningReport,
    FreshContextLoop,
    FreshContextLoopReport,
    HandoffNote,
    LearningEntry,
    PackageResources,
    VerificationBeforeCompletion,
    VerificationCheckRecord,
    VerificationReport,
    compound_learning,
    fresh_context_loop,
    list_methodologies,
    load_packaged_skills,
    verification_before_completion,
)


def _artifact(payload: Any) -> Artifact[Any]:
    return Artifact.create(payload, produced_by=Producer(station="test", run_id="test-run"))


pytestmark = pytest.mark.anyio


def test_new_core_methodologies_are_registered_in_builtin_list() -> None:
    names = list_methodologies()
    assert "verification_before_completion" in names
    assert "compound_learning" in names
    assert "fresh_context_loop" in names
    assert isinstance(verification_before_completion(), VerificationBeforeCompletion)
    assert isinstance(compound_learning(), CompoundLearning)
    assert isinstance(fresh_context_loop(), FreshContextLoop)


async def test_new_core_methodology_skills_bundle_iron_laws_and_references() -> None:
    packages = [
        (
            "pydantic_ai_factory.methodologies._verification_before_completion",
            "verification-before-completion",
            "verification-protocol.md",
        ),
        (
            "pydantic_ai_factory.methodologies._compound_learning",
            "compound-learning",
            "learning-template.md",
        ),
        (
            "pydantic_ai_factory.methodologies._fresh_context_loop",
            "fresh-context-loop",
            "handoff-format.md",
        ),
    ]
    for package, skill_name, ref_name in packages:
        catalog = await load_packaged_skills(package, "skills").load()
        assert [s.name for s in catalog.skills] == [skill_name]
        skill = catalog.skills[0]
        assert skill.when_to_use
        assert "## The Iron Law" in skill.body
        assert "## Anti-Rationalization Table" in skill.body
        backend = PackageResources(package, "skills")
        assert await backend.exists(f"/{skill_name}/references/{ref_name}")


async def test_verification_before_completion_retries_then_passes_gate_with_fresh_evidence() -> (
    None
):
    method = verification_before_completion(require_verification=True, max_retries=2)

    def scripted(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        step = sum(1 for msg in messages if isinstance(msg, ModelResponse))
        if step == 0:
            return ModelResponse(parts=[TextPart("all done")])
        if step == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="record_verification",
                        args={
                            "checks": [
                                {
                                    "claim": "Summary matches source figures",
                                    "check": "Cross-check totals against table",
                                    "observed": "All 4 totals match exactly",
                                    "passed": True,
                                }
                            ]
                        },
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("verified complete")])

    agent = Agent(FunctionModel(scripted), name="verifier-worker", capabilities=[method])

    @station(gate=method.gate, agents=(agent,))
    async def work(ctx: StationContext[Any], goal: Goal) -> str:
        return (await ctx.run_agent(agent, goal.objective)).output

    store = MemoryStore()
    result = await work.run(Goal("Produce verified summary"), store=store)

    assert result.outcome == "passed"
    reports = [
        (await store.get(ref, VerificationReport)).payload
        for ref in result.evidence
        if ref.type == "VerificationReport"
    ]
    assert len(reports) >= 1
    report = reports[-1]
    assert report.all_passed is True
    assert report.stale is False
    assert len(report.checks) == 1


async def test_verification_before_completion_marks_evidence_stale_after_mutating_tool() -> None:
    method = verification_before_completion(require_verification=True, max_retries=0)
    agent: Agent[None, str] = Agent(TestModel(), name="stale-worker", capabilities=[method])

    @agent.tool_plain
    def edit_document(text: str) -> str:
        return f"edited:{text}"

    def scripted(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        step = sum(1 for msg in messages if isinstance(msg, ModelResponse))
        if step == 0:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="record_verification",
                        args={
                            "checks": [
                                {
                                    "claim": "Draft checked",
                                    "check": "Manual audit",
                                    "observed": "0 issues",
                                    "passed": True,
                                }
                            ]
                        },
                    )
                ]
            )
        if step == 1:
            return ModelResponse(
                parts=[ToolCallPart(tool_name="edit_document", args={"text": "late tweak"})]
            )
        return ModelResponse(parts=[TextPart("done after late edit")])

    @station(gate=method.gate, agents=(agent,))
    async def work(ctx: StationContext[Any], goal: Goal) -> str:
        return (await ctx.run_agent(agent, goal.objective)).output

    store = MemoryStore()
    with agent.override(model=FunctionModel(scripted)):
        result = await work.run(Goal("Test stale detection"), store=store)

    assert result.outcome == "failed"
    reports = [
        (await store.get(ref, VerificationReport)).payload
        for ref in result.evidence
        if ref.type == "VerificationReport"
    ]
    assert len(reports) >= 1
    assert reports[-1].stale is True


def test_verification_before_completion_gate_rejects_failed_check() -> None:
    method = verification_before_completion(require_verification=True)
    bad = VerificationReport(
        checks=(
            VerificationCheckRecord(
                claim="Zero contradictions",
                check="Consistency audit",
                observed="Found 1 contradiction",
                passed=False,
            ),
        ),
        stale=False,
        all_passed=False,
    )
    verdict = method.judge(_artifact("draft"), Evidence([_artifact(bad)]))
    assert verdict.judgement == "failed"


async def test_compound_learning_persists_lessons_and_indexes_them_for_next_run(
    tmp_path: Path,
) -> None:
    lessons_dir = tmp_path / "lessons"
    method = compound_learning(lessons_dir=lessons_dir, require_learning=True)

    def scripted(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        step = sum(1 for msg in messages if isinstance(msg, ModelResponse))
        if step == 0:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="record_learning",
                        args={
                            "entry": {
                                "title": "Keep-first precedence avoids override loss",
                                "category": "pattern",
                                "symptom": "Fallback layer hid custom override",
                                "root_cause": "Layers were merged last-wins instead of first-wins",
                                "prevention": (
                                    "Always specify keep_first precedence on layered catalogues"
                                ),
                                "tags": ["layering", "precedence"],
                            }
                        },
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("lesson saved")])

    agent = Agent(FunctionModel(scripted), name="learner-worker", capabilities=[method])

    @station(gate=method.gate, agents=(agent,))
    async def learn(ctx: StationContext[Any], goal: Goal) -> str:
        return (await ctx.run_agent(agent, goal.objective)).output

    store = MemoryStore()
    result = await learn.run(Goal("Capture lesson"), store=store)

    assert result.outcome == "passed"
    reports = [
        (await store.get(ref, CompoundLearningReport)).payload
        for ref in result.evidence
        if ref.type == "CompoundLearningReport"
    ]
    assert len(reports) >= 1
    report = reports[-1]
    assert len(report.entries) == 1
    assert len(report.saved_paths) == 1
    saved_file = Path(report.saved_paths[0])
    assert saved_file.is_file()
    assert "Keep-first precedence avoids override loss" in saved_file.read_text(encoding="utf-8")

    # Next run surfaces the prior lesson in its instructions.
    next_method = compound_learning(lessons_dir=lessons_dir)
    instructions = next_method.get_instructions()
    assert instructions is not None
    assert "Keep-first precedence avoids override loss" in instructions


async def test_compound_learning_works_with_test_model_and_optional_gate() -> None:
    method = compound_learning(require_learning=False)
    agent = Agent(TestModel(call_tools=[]), name="tm-learner", capabilities=[method])

    @station(gate=method.gate, agents=(agent,))
    async def learn(ctx: StationContext[Any], goal: Goal) -> str:
        return (await ctx.run_agent(agent, goal.objective)).output

    result = await learn.run(Goal("Optional learning run"), store=MemoryStore())

    assert result.outcome == "passed"
    assert isinstance(
        LearningEntry(
            title="t",
            symptom="s",
            root_cause="r",
            prevention="p",
        ),
        LearningEntry,
    )


async def test_fresh_context_loop_runs_isolated_iterations_until_complete() -> None:
    loop = fresh_context_loop(max_iterations=4, require_handoff=True, require_complete=True)
    seen_prompts: list[str] = []
    iteration_counter = 0

    def scripted(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal iteration_counter
        del info
        step = sum(1 for msg in messages if isinstance(msg, ModelResponse))
        if step == 0:
            iteration_counter += 1
            assert len(messages) == 1
            prompt_text = str(getattr(messages[0].parts[0], "content", ""))
            seen_prompts.append(prompt_text)
            if iteration_counter == 1:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="record_handoff",
                            args={
                                "handoff": {
                                    "summary": "Finished part 1",
                                    "completed": ["Part 1"],
                                    "remaining": ["Part 2"],
                                    "next_focus": "Complete Part 2",
                                    "complete": False,
                                }
                            },
                        )
                    ]
                )
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="record_handoff",
                        args={
                            "handoff": {
                                "summary": "Finished part 2",
                                "completed": ["Part 1", "Part 2"],
                                "remaining": [],
                                "next_focus": "",
                                "complete": True,
                            }
                        },
                    )
                ]
            )
        return ModelResponse(parts=[TextPart(f"output-{iteration_counter}")])

    agent: Agent[None, str] = Agent(FunctionModel(scripted), name="loop-worker")
    output, report = await loop.run_loop(agent, "Deliver parts 1 and 2")

    assert output == "output-2"
    assert report.completed is True
    assert len(report.iterations) == 2
    assert "Finished part 1" in seen_prompts[1]
    assert "Complete Part 2" in seen_prompts[1]

    verdict = loop.judge(_artifact(output), Evidence([_artifact(report)]))
    assert verdict.judgement == "passed"


async def test_fresh_context_loop_stops_early_with_plain_code_done_when() -> None:
    loop = fresh_context_loop(max_iterations=5, require_handoff=False, require_complete=True)
    agent: Agent[None, str] = Agent(
        TestModel(call_tools=[], custom_output_text="READY"), name="ready-worker"
    )
    output, report = await loop.run_loop(
        agent,
        "Produce READY",
        done_when=lambda out: out == "READY",
    )
    assert output == "READY"
    assert report.completed is True
    assert len(report.iterations) == 1
    assert isinstance(report, FreshContextLoopReport)
    assert HandoffNote(summary="ok").complete is False


def test_core_methodologies_validate_numeric_bounds() -> None:
    with pytest.raises(ValueError, match="max_retries"):
        VerificationBeforeCompletion(max_retries=-1)
    with pytest.raises(ValueError, match="max_index_entries"):
        CompoundLearning(max_index_entries=-1)
    with pytest.raises(ValueError, match="max_iterations"):
        FreshContextLoop(max_iterations=0)
