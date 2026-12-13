"""Tests for PaperCutCollector and human-approved ImprovementProposals."""

from __future__ import annotations

import pytest
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import Factory, Gate, MemoryStore, StationContext, Verdict, failed, station
from pydantic_ai_factory_evals import (
    ImprovementProposal,
    PaperCutCollector,
    extract_paper_cuts,
)


@pytest.mark.anyio
async def test_paper_cut_collector_clusters_recurring_errors_and_requires_human_approval() -> None:
    @station
    async def flaky_step(ctx: StationContext, mission: str) -> str:
        raise RuntimeError(f"Tool timeout after 30s on request {mission}")

    factory = Factory(name="ops", stations=(flaky_step,))
    store = MemoryStore()

    runs = [await factory.run(f"req-0000{i}abcd", store=store) for i in range(6)]
    assert all(r.outcome == "errored" for r in runs)

    events = extract_paper_cuts(runs[0])
    assert len(events) == 1
    assert events[0].category == "timeout_or_budget"
    assert events[0].station == "flaky_step"

    collector = PaperCutCollector(min_samples=5)
    patterns = collector.collect(runs)
    assert len(patterns) == 1
    assert patterns[0].count == 6
    assert patterns[0].category == "timeout_or_budget"

    proposals = await collector.propose(runs)
    assert len(proposals) == 1
    proposal = proposals[0]
    assert isinstance(proposal, ImprovementProposal)
    assert proposal.requires_human_approval is True
    assert proposal.pattern.count == 6
    assert "flaky_step" in proposal.title


@pytest.mark.anyio
async def test_paper_cut_collector_respects_min_samples_and_supports_agent_proposer() -> None:
    def _always_fail(_out: object, _ev: object) -> Verdict:
        return failed("Missing approval stamp")

    @station(gate=Gate(name="always_fail", version="1", check=_always_fail))
    async def review(ctx: StationContext, mission: str) -> str:
        return mission

    factory = Factory(name="review-flow", stations=(review,))
    store = MemoryStore()
    runs = [await factory.run(f"doc-{i}", store=store) for i in range(3)]

    high_threshold = PaperCutCollector(min_samples=5)
    assert await high_threshold.propose(runs) == ()

    proposer_agent = Agent(
        TestModel(custom_output_text="Add a SKILL.md checklist item for the approval stamp."),
        name="paper-cut-proposer",
        output_type=str,
    )
    low_threshold = PaperCutCollector(min_samples=3, proposer=proposer_agent)
    proposals = await low_threshold.propose(runs)
    assert len(proposals) == 1
    assert proposals[0].pattern.category == "gate_failure"
    assert proposals[0].requires_human_approval is True
    assert "approval stamp" in proposals[0].suggested_change


@pytest.mark.anyio
async def test_paper_cut_collector_extracts_resolved_escalation_waiting_steps() -> None:
    from pydantic_ai_factory import Run, escalate

    def _always_escalate(_out: object, _ev: object) -> Verdict:
        return escalate("needs compliance officer sign-off")

    @station(gate=Gate(name="escalator", version="1", check=_always_escalate))
    async def triage(ctx: StationContext, mission: str) -> str:
        return mission

    factory = Factory(name="escalations", stations=(triage,))
    store = MemoryStore()
    completed_runs: list[Run] = []
    for i in range(3):
        waiting = await factory.run(f"case-{i}", store=store)
        assert waiting.outcome == "waiting"
        resumed = await factory.resume(
            waiting.approve(by="reviewer"),
            store=store,
        )
        assert resumed.outcome == "passed"
        completed_runs.append(resumed)

    events = extract_paper_cuts(completed_runs[0])
    assert len(events) == 1
    assert events[0].category == "escalation"
    assert "compliance officer" in events[0].message

    collector = PaperCutCollector(min_samples=3)
    proposals = await collector.propose(completed_runs)
    assert len(proposals) == 1
    assert proposals[0].pattern.category == "escalation"
    assert proposals[0].pattern.count == 3


@pytest.mark.anyio
async def test_paper_cut_collector_does_not_merge_same_station_across_different_factories() -> None:
    @station
    async def review(ctx: StationContext, mission: str) -> str:
        raise RuntimeError(f"Tool timeout on {mission}")

    factory_a = Factory(name="factory-a", stations=(review,))
    factory_b = Factory(name="factory-b", stations=(review,))
    store = MemoryStore()

    runs = [await factory_a.run(f"a-{i}", store=store) for i in range(3)] + [
        await factory_b.run(f"b-{i}", store=store) for i in range(3)
    ]

    collector = PaperCutCollector(min_samples=5)
    patterns = collector.collect(runs)
    assert len(patterns) == 2
    assert {p.factory for p in patterns} == {"factory-a", "factory-b"}
    assert all(p.count == 3 for p in patterns)
    assert await collector.propose(runs) == ()


@pytest.mark.anyio
async def test_paper_cut_collector_classifies_budget_escalations_under_timeout_or_budget() -> None:
    from pydantic_ai_factory import escalate

    def _budget_escalate(_out: object, _ev: object) -> Verdict:
        return escalate("budget exceeded: spending cap reached")

    @station(gate=Gate(name="budget_esc", version="1", check=_budget_escalate))
    async def work(ctx: StationContext, mission: str) -> str:
        return mission

    factory = Factory(name="budget-flow", stations=(work,))
    store = MemoryStore()
    waiting = await factory.run("job-1", store=store)
    assert waiting.outcome == "waiting"
    resumed = await factory.resume(waiting.approve(by="reviewer"), store=store)
    events = extract_paper_cuts(resumed)
    assert len(events) == 1
    assert events[0].category == "timeout_or_budget"

    def _design_escalate(_out: object, _ev: object) -> Verdict:
        return escalate("design is missing an HTTP timeout policy")

    @station(gate=Gate(name="design_esc", version="1", check=_design_escalate))
    async def design(ctx: StationContext, mission: str) -> str:
        return mission

    design_factory = Factory(name="design-flow", stations=(design,))
    waiting_design = await design_factory.run("spec-1", store=store)
    resumed_design = await design_factory.resume(waiting_design.approve(by="reviewer"), store=store)
    design_events = extract_paper_cuts(resumed_design)
    assert len(design_events) == 1
    assert design_events[0].category == "escalation"
