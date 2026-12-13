"""Tests for CompartmentalizedReview and HoldoutVerification methodologies."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pydantic_ai_factory import (
    Budget,
    MemoryStore,
    MethodologyDefinitionError,
    StationContext,
    station,
)
from pydantic_ai_factory.methodologies import (
    CompartmentalizedReview,
    HoldoutReport,
    HoldoutScenario,
    HoldoutScenarioOutcome,
    HoldoutVerification,
    ReviewFinding,
    ReviewStage,
    ReviewStageReport,
    compartmentalized_review,
    holdout_verification,
    list_methodologies,
    post_filter_findings,
)
from pydantic_ai_factory_software.methodologies import (
    CompartmentalizedReview as SoftwareCompartmentalizedReview,
)
from pydantic_ai_factory_software.methodologies import (
    HoldoutVerification as SoftwareHoldoutVerification,
)


def _stage_output_response(findings: list[dict[str, Any]], info: AgentInfo) -> ModelResponse:
    """Return a structured output response for _StageReviewOutput."""
    output_tools = info.output_tools
    if output_tools:
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=output_tools[0].name,
                    args={"findings": findings},
                )
            ]
        )
    return ModelResponse(parts=[TextPart(content=json.dumps({"findings": findings}))])


def test_builtin_methodologies_include_review_and_holdout_and_software_reexports() -> None:
    names = list_methodologies()
    assert "compartmentalized_review" in names
    assert "holdout_verification" in names
    assert SoftwareCompartmentalizedReview is CompartmentalizedReview
    assert SoftwareHoldoutVerification is HoldoutVerification


def test_post_filter_findings_deduplicates_keeping_highest_severity_and_ranks() -> None:
    raw = [
        ReviewFinding(
            stage="general",
            severity="low",
            category="style",
            location="a.py:10",
            message="Unused helper",
        ),
        ReviewFinding(
            stage="domain_skills",
            severity="high",
            category="style",
            location="A.PY:10 ",
            message="  unused   helper ",
        ),
        ReviewFinding(
            stage="team_rules",
            severity="critical",
            category="security",
            location="b.py:4",
            message="Unvalidated token",
        ),
        ReviewFinding(
            stage="general",
            severity="medium",
            category="clarity",
            location="ignored.py:1",
            message="Out of scope note",
        ),
    ]
    filtered, deduped, scope_out = post_filter_findings(
        raw, scope_filter=lambda item: not item.location.startswith("ignored.py")
    )
    assert deduped == 1
    assert scope_out == 1
    assert [item.severity for item in filtered] == ["critical", "high"]
    assert filtered[1].stage == "domain_skills"


def test_compartmentalized_review_runs_three_isolated_stages_and_passes_without_blockers(
    tmp_path: Path,
) -> None:
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "no-eval.md").write_text("Never use dynamic eval.", encoding="utf-8")

    seen_prompts: list[str] = []

    def review_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        # Each isolated stage starts with a fresh 1-message history.
        assert len(messages) == 1
        text = str(messages[0])
        seen_prompts.append(text)
        if "## Review Stage: general" in text:
            return _stage_output_response(
                [
                    {
                        "severity": "low",
                        "category": "clarity",
                        "location": "section-1",
                        "message": "Minor phrasing issue",
                    }
                ],
                info,
            )
        if "## Review Stage: team_rules" in text:
            assert "Never use dynamic eval." in text
            return _stage_output_response([], info)
        assert "Never use dynamic eval." not in text
        return _stage_output_response([], info)

    review_model = FunctionModel(review_fn)
    author_model = FunctionModel(
        lambda _msgs, _info: ModelResponse(parts=[TextPart(content="Clean draft.")])
    )
    method = compartmentalized_review(model=review_model, team_rules_dir=rules_dir)
    author = Agent(author_model, name="author", capabilities=[method])

    @station
    async def produce(ctx: StationContext, brief: str) -> str:
        return (await ctx.run_agent(author, brief)).output

    result = produce.run_sync("Write a short note.", store=MemoryStore())
    assert result.outcome == "passed"
    assert len(seen_prompts) == 3
    reports = [ev for ev in result.evidence if ev.type == "ReviewStageReport"]
    assert len(reports) == 1


def test_compartmentalized_review_gate_fails_on_blocking_findings() -> None:
    def review_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if "## Review Stage: general" in str(messages[0]):
            return _stage_output_response(
                [
                    {
                        "severity": "high",
                        "category": "correctness",
                        "location": "sec-2",
                        "message": "Missing boundary check",
                    }
                ],
                info,
            )
        return _stage_output_response([], info)

    method = CompartmentalizedReview(model=FunctionModel(review_fn))
    author = Agent(
        FunctionModel(lambda _m, _i: ModelResponse(parts=[TextPart(content="Draft.")])),
        name="author",
        capabilities=[method],
    )

    @station
    async def produce(ctx: StationContext, brief: str) -> str:
        return (await ctx.run_agent(author, brief)).output

    result = produce.run_sync("Write a note.", store=MemoryStore())
    assert result.outcome == "failed"
    assert result.decision is not None
    assert any("blocking finding" in reason for reason in result.decision.reasons)


def test_compartmentalized_review_revises_on_blocking_findings_when_max_revisions_set() -> None:
    draft_calls = 0

    def author_fn(_msgs: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal draft_calls
        draft_calls += 1
        text = "Initial draft with bug" if draft_calls == 1 else "Fixed draft"
        return ModelResponse(parts=[TextPart(content=text)])

    def review_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = str(messages[0])
        if "Initial draft with bug" in prompt and "## Review Stage: general" in prompt:
            return _stage_output_response(
                [
                    {
                        "severity": "critical",
                        "category": "safety",
                        "location": "line-1",
                        "message": "Defect in initial draft",
                    }
                ],
                info,
            )
        return _stage_output_response([], info)

    method = CompartmentalizedReview(model=FunctionModel(review_fn), max_revisions=1)
    author = Agent(FunctionModel(author_fn), name="author", capabilities=[method])

    @station
    async def produce(ctx: StationContext, brief: str) -> str:
        return (await ctx.run_agent(author, brief)).output

    result = produce.run_sync("Write a note.", store=MemoryStore())
    assert result.outcome == "passed"
    assert draft_calls == 2


def test_compartmentalized_review_gate_fails_when_budget_exhausts_before_stages() -> None:
    review_calls = 0

    def review_fn(_msgs: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal review_calls
        review_calls += 1
        return _stage_output_response([], info)

    # max_requests=1 lets stage 1 complete, then exhausts budget before stages 2 and 3.
    tight_budget = Budget(max_requests=1, on_exceed="submit_best_effort")
    method = CompartmentalizedReview(model=FunctionModel(review_fn), budget=tight_budget)
    author = Agent(
        FunctionModel(lambda _m, _i: ModelResponse(parts=[TextPart(content="Draft.")])),
        name="author",
        capabilities=[method],
    )

    @station
    async def produce(ctx: StationContext, brief: str) -> str:
        return (await ctx.run_agent(author, brief)).output

    store = MemoryStore()
    result = produce.run_sync("Write a note.", store=store)
    assert result.outcome == "failed"
    assert review_calls == 1
    assert result.decision is not None
    assert any("did not complete" in reason for reason in result.decision.reasons)
    report_ref = next(ev for ev in result.evidence if ev.type == "ReviewStageReport")
    report = store.get_sync(report_ref, ReviewStageReport).payload
    assert report.stages[0].status == "completed"
    assert report.stages[1].status == "not_evaluated"
    assert report.stages[2].status == "not_evaluated"


def test_compartmentalized_review_rejects_duplicate_stage_names() -> None:
    stage = ReviewStage(name="dup", instructions="Check things.")
    with pytest.raises(MethodologyDefinitionError):
        CompartmentalizedReview(stages=(stage, stage))


def test_holdout_verification_runs_hidden_scenarios_without_leaking_to_worker() -> None:
    seen_by_worker: list[str] = []

    def worker_fn(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        seen_by_worker.append(str(messages))
        return ModelResponse(parts=[TextPart(content="valid: 42")])

    secret_scenario = HoldoutScenario(
        name="secret_boundary_case",
        description="SECRET_CANARY_VALUE_999 must never appear in worker prompt",
        check=lambda out, _ctx: HoldoutScenarioOutcome(
            passed="42" in str(out), detail="checked hidden value"
        ),
    )
    method = holdout_verification([secret_scenario])
    worker = Agent(FunctionModel(worker_fn), name="worker", capabilities=[method])

    @station
    async def produce(ctx: StationContext, brief: str) -> str:
        return (await ctx.run_agent(worker, brief)).output

    store = MemoryStore()
    result = produce.run_sync("Compute answer.", store=store)
    assert result.outcome == "passed"
    assert all("SECRET_CANARY_VALUE_999" not in msg for msg in seen_by_worker)
    assert all("secret_boundary_case" not in msg for msg in seen_by_worker)
    report_ref = next(ev for ev in result.evidence if ev.type == "HoldoutReport")
    report = store.get_sync(report_ref, HoldoutReport).payload
    assert report.all_passed
    assert len(report.results) == 1
    assert report.results[0].name == "secret_boundary_case"


def test_holdout_verification_rejects_flaky_scenarios_by_default() -> None:
    calls = 0

    def flaky_check(_out: Any, _ctx: Any) -> bool:
        nonlocal calls
        calls += 1
        return calls >= 2

    method = HoldoutVerification(
        scenarios=(HoldoutScenario(name="flaky_one", check=flaky_check),),
        scenario_retries=1,
        fail_on_flaky=True,
    )
    worker = Agent(
        FunctionModel(lambda _m, _i: ModelResponse(parts=[TextPart(content="ok")])),
        name="worker",
        capabilities=[method],
    )

    @station
    async def produce(ctx: StationContext, brief: str) -> str:
        return (await ctx.run_agent(worker, brief)).output

    store = MemoryStore()
    result = produce.run_sync("Do work.", store=store)
    assert result.outcome == "failed"
    assert result.decision is not None
    assert any("flaky" in reason for reason in result.decision.reasons)
    report_ref = next(ev for ev in result.evidence if ev.type == "HoldoutReport")
    report = store.get_sync(report_ref, HoldoutReport).payload
    assert report.results[0].flaky is True
    assert report.results[0].attempts == 2


def test_holdout_verification_sanitises_retry_feedback_and_passes_on_retry() -> None:
    worker_prompts: list[str] = []

    def worker_fn(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        worker_prompts.append(str(messages))
        text = "first" if len(worker_prompts) == 1 else "second-fixed"
        return ModelResponse(parts=[TextPart(content=text)])

    async def async_check(out: Any, _ctx: Any) -> HoldoutScenarioOutcome:
        return HoldoutScenarioOutcome(
            passed="fixed" in str(out),
            detail="INTERNAL_ASSERTION_SECRET",
        )

    method = HoldoutVerification(
        scenarios=(
            HoldoutScenario(
                name="hidden_edge_case",
                description="HIDDEN_DESCRIPTION",
                public_hint="handle boundary input",
                check=async_check,
            ),
        ),
        max_model_retries=1,
    )
    worker = Agent(FunctionModel(worker_fn), name="worker", capabilities=[method])

    @station
    async def produce(ctx: StationContext, brief: str) -> str:
        return (await ctx.run_agent(worker, brief)).output

    result = produce.run_sync("Produce output.", store=MemoryStore())
    assert result.outcome == "passed"
    assert len(worker_prompts) == 2
    retry_prompt = worker_prompts[1]
    assert "handle boundary input" in retry_prompt
    assert "hidden_edge_case" not in retry_prompt
    assert "HIDDEN_DESCRIPTION" not in retry_prompt
    assert "INTERNAL_ASSERTION_SECRET" not in retry_prompt
