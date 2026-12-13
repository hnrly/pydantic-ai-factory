"""Tests for the generic AdversarialRefinement methodology."""

from __future__ import annotations

import pytest
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import (
    Factory,
    MemoryStore,
    MethodologyDefinitionError,
    StationContext,
    station,
)
from pydantic_ai_factory.methodologies import (
    BUILTIN_METHODOLOGIES,
    AdversarialCase,
    AdversarialJudgement,
    AdversarialRefinement,
    AdversarialTrial,
    adversarial_refinement,
    discover_skill_names,
    list_methodologies,
)


def test_adversarial_refinement_is_listed_and_loads_bundled_skill_zero_config() -> None:
    assert "adversarial_refinement" in BUILTIN_METHODOLOGIES
    assert "adversarial_refinement" in list_methodologies()

    method = AdversarialRefinement()
    assert method.name == "adversarial_refinement"
    assert method.id == "adversarial_refinement"
    assert discover_skill_names(
        "pydantic_ai_factory.methodologies._adversarial_refinement",
        subdir="skills",
    ) == ("adversarial-refinement",)


def test_adversarial_refinement_rejects_invalid_definitions() -> None:
    pos = AdversarialCase(name="missing_citation", content="Claim without source.")
    with pytest.raises(MethodologyDefinitionError):
        AdversarialRefinement(positive_cases=(pos,), adversary=None)
    with pytest.raises(MethodologyDefinitionError):
        AdversarialRefinement(replays=0)
    with pytest.raises(MethodologyDefinitionError):
        AdversarialRefinement(replays=3, min_target_hits=4)
    with pytest.raises(MethodologyDefinitionError):
        AdversarialRefinement(positive_cases=(pos, pos), adversary=lambda _r, _c: True)


@pytest.mark.anyio
async def test_adversarial_refinement_retries_on_false_positive_and_passes_when_refined() -> None:
    seen_inputs: list[tuple[str, str]] = []

    def blind_adversary(candidate_text: str, case_content: str) -> AdversarialJudgement:
        seen_inputs.append((candidate_text, case_content))
        if "flag all claims" in candidate_text:
            return AdversarialJudgement(triggered=True, detail="broad match")
        if "flag uncited claims" in candidate_text:
            triggered = "no citation" in case_content
            return AdversarialJudgement(triggered=triggered, detail="precise match")
        return AdversarialJudgement(triggered=False, detail="missed")

    attempts = 0

    def generator_fn(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return ModelResponse(parts=[TextPart("Rule: flag all claims.")])
        return ModelResponse(parts=[TextPart("Rule: flag uncited claims while allowing cited.")])

    method = adversarial_refinement(
        positive_cases=(
            AdversarialCase(name="uncited_stat", content="Revenue doubled (no citation)."),
        ),
        lookalike_cases=(
            AdversarialCase(
                name="cited_stat",
                content="Revenue doubled (source: Q4 filing).",
                kind="lookalike",
            ),
        ),
        adversary=blind_adversary,
        replays=3,
        min_target_hits=2,
        max_false_positives=0,
        max_model_retries=2,
    )

    agent = Agent(
        FunctionModel(generator_fn),
        name="rule-generator",
        output_type=str,
        capabilities=[method],
    )

    @station
    async def propose_rule(ctx: StationContext, mission: str) -> str:
        res = await ctx.run_agent(agent, mission)
        return res.output

    store = MemoryStore()
    factory = Factory(name="rule-evolution", stations=(propose_rule,))
    run = await factory.run("Propose a review rule for claims.", store=store)

    assert run.outcome == "passed"
    assert attempts == 2
    assert "flag uncited claims" in str(run.output)

    trials = [
        (await store.get(ref, AdversarialTrial)).payload
        for ref in run.steps[-1].evidence
        if ref.type == "AdversarialTrial"
    ]
    assert len(trials) == 2
    assert trials[0].false_positive_count == 1
    assert trials[-1].false_positive_count == 0
    assert trials[-1].target_pass_rate == 1.0
    assert trials[-1].blind_isolation_verified is True
    assert len(seen_inputs) == 12


@pytest.mark.anyio
async def test_adversarial_refinement_fails_gate_when_replay_consistency_or_fp_fails() -> None:
    call_count = 0

    def flaky_adversary(_candidate: str, _case: str) -> bool:
        nonlocal call_count
        call_count += 1
        return call_count % 3 == 1

    method = AdversarialRefinement(
        positive_cases=(AdversarialCase(name="target_one", content="Target failure case."),),
        adversary=flaky_adversary,
        replays=3,
        min_target_hits=2,
        max_model_retries=0,
    )
    agent = Agent(
        TestModel(custom_output_text="vague rule", call_tools=[]),
        name="vague-gen",
        output_type=str,
        capabilities=[method],
    )

    @station
    async def propose_rule(ctx: StationContext, mission: str) -> str:
        res = await ctx.run_agent(agent, mission)
        return res.output

    factory = Factory(name="rule-evolution", stations=(propose_rule,))
    run = await factory.run("Propose a rule.", store=MemoryStore())

    assert run.outcome == "failed"
    assert run.steps[-1].decision is not None
    assert run.steps[-1].outcome == "failed"
    assert "2/3 replay threshold" in " ".join(run.steps[-1].decision.reasons)


@pytest.mark.anyio
async def test_adversarial_refinement_supports_blind_pydantic_ai_agent_adversary() -> None:
    adversary_agent: Agent[None, AdversarialJudgement] = Agent(
        TestModel(custom_output_args={"triggered": True, "detail": "matched target"}),
        name="blind-adversary",
        output_type=AdversarialJudgement,
    )
    method = AdversarialRefinement(
        positive_cases=(AdversarialCase(name="pos_a", content="Missing required disclosure."),),
        adversary=adversary_agent,
        replays=2,
        min_target_hits=2,
    )
    trial = await method.run_trial("Rule: require risk disclosure.")
    assert trial.target_pass_rate == 1.0
    assert trial.false_positive_count == 0
    assert trial.blind_isolation_verified is True


@pytest.mark.anyio
async def test_adversarial_refinement_propagates_usage_and_limits_to_agent_adversary() -> None:
    from pydantic_ai.exceptions import UsageLimitExceeded
    from pydantic_ai.usage import RunUsage, UsageLimits

    adversary = Agent(
        TestModel(
            custom_output_args={"triggered": True, "detail": "matched"},
            call_tools=[],
        ),
        name="budgeted-adversary",
        output_type=AdversarialJudgement,
    )
    method = adversarial_refinement(
        positive_cases=(AdversarialCase(name="target", content="flag this"),),
        adversary=adversary,
        replays=3,
        min_target_hits=2,
    )

    shared_usage = RunUsage()
    await method.run_trial("rule text", usage=shared_usage)
    assert shared_usage.requests == 3

    with pytest.raises(UsageLimitExceeded):
        await method.run_trial(
            "rule text",
            usage=RunUsage(),
            usage_limits=UsageLimits(request_limit=2),
        )


@pytest.mark.anyio
async def test_adversarial_refinement_gate_rejects_output_mutated_after_trial() -> None:
    def _check(cand: str, case: str) -> bool:
        return "REQUIRE_CHECK" in cand and "BUG" in case

    method = adversarial_refinement(
        positive_cases=(AdversarialCase(name="target", content="BUG"),),
        adversary=_check,
        replays=2,
        min_target_hits=2,
    )
    agent = Agent(
        TestModel(custom_output_text="REQUIRE_CHECK", call_tools=[]),
        name="rule-writer",
        capabilities=[method],
    )

    @station
    async def draft_and_mutate(ctx: StationContext, prompt: str) -> str:
        result = await ctx.run_agent(agent, prompt)
        return f"{result.output} (untested edit)"

    factory = Factory(name="adv-mutate", stations=(draft_and_mutate,))
    run = await factory.run("write rule", store=MemoryStore())
    assert run.outcome == "failed"
    assert run.steps[0].decision is not None
    assert any("does not match" in reason for reason in run.steps[0].decision.reasons)


@pytest.mark.anyio
async def test_adversarial_refinement_gate_accepts_unchanged_repr_false_dataclass() -> None:
    from dataclasses import dataclass

    @dataclass(repr=False)
    class RuleDraft:
        rule: str

    def _check(cand: str, case: str) -> bool:
        return "REQUIRE_CHECK" in cand and "BUG" in case

    method = adversarial_refinement(
        positive_cases=(AdversarialCase(name="target", content="BUG"),),
        adversary=_check,
        replays=2,
        min_target_hits=2,
    )
    agent: Agent[None, RuleDraft] = Agent(
        TestModel(custom_output_args={"rule": "REQUIRE_CHECK"}, call_tools=[]),
        name="dataclass-rule-writer",
        output_type=RuleDraft,
        capabilities=[method],
    )

    @station
    async def draft_rule(ctx: StationContext, prompt: str) -> RuleDraft:
        result = await ctx.run_agent(agent, prompt)
        return result.output

    factory = Factory(name="adv-dataclass", stations=(draft_rule,))
    run = await factory.run("write rule", store=MemoryStore())
    assert run.outcome == "passed"

