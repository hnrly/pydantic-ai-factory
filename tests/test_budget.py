"""Tests for Budget, BudgetGuard capability, UsageSummary / Run.usage, and circuit breaker."""

from __future__ import annotations

import pytest
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RequestUsage, RunUsage

from pydantic_ai_factory import (
    Artifact,
    Budget,
    BudgetExceeded,
    BudgetGuard,
    Evidence,
    Factory,
    FactoryDefinitionError,
    MemoryStore,
    Rework,
    StationContext,
    UsageSummary,
    Verdict,
    failed,
    gate,
    passed,
    station,
)
from pydantic_ai_factory.stations import SUBMIT_ONLY_INSTRUCTION, WRAP_UP_INSTRUCTION

pytestmark = pytest.mark.anyio


def test_budget_phases_progress_from_explore_to_wrap_up_to_submit_only() -> None:
    budget = Budget(max_tokens=1000, wrap_up_at=0.75, submit_only_at=0.90)

    assert budget.phase(UsageSummary(input_tokens=400, output_tokens=100)) == "explore"
    assert budget.phase(UsageSummary(input_tokens=600, output_tokens=150)) == "wrap_up"
    assert budget.phase(UsageSummary(input_tokens=700, output_tokens=200)) == "submit_only"
    assert budget.exceeded_reason(UsageSummary(input_tokens=700, output_tokens=200)) is None
    reason = budget.exceeded_reason(UsageSummary(input_tokens=700, output_tokens=300))
    assert reason is not None and "token budget exceeded" in reason


def test_budget_rejects_invalid_thresholds() -> None:
    with pytest.raises(ValueError, match="submit_only_at"):
        Budget(max_tokens=1000, wrap_up_at=0.80, submit_only_at=0.70)


def test_usage_summary_adds_fields_and_converts_from_run_usage() -> None:
    a = UsageSummary(
        requests=1,
        tool_calls=2,
        input_tokens=100,
        output_tokens=50,
        cache_read_tokens=10,
        cache_write_tokens=5,
        cost_usd=0.0025,
        wall_seconds=1.2,
    )
    b = UsageSummary(
        requests=2,
        tool_calls=1,
        input_tokens=200,
        output_tokens=75,
        cost_usd=0.005,
        wall_seconds=0.8,
    )
    total = a + b
    assert total.requests == 3
    assert total.tool_calls == 3
    assert total.total_tokens == 425
    assert total.cost_usd == 0.0075
    assert total.wall_seconds == 2.0

    from_ai = UsageSummary.from_run_usage(
        RunUsage(requests=1, tool_calls=1, input_tokens=42, output_tokens=8),
        wall_seconds=0.5,
    )
    assert from_ai.total_tokens == 50
    assert from_ai.requests == 1
    assert from_ai.wall_seconds == 0.5


async def test_budget_guard_injects_wrap_up_and_strips_tools_in_submit_only_phase() -> None:
    seen_tools: list[list[str]] = []
    seen_instructions: list[str] = []
    turn = 0

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal turn
        turn += 1
        seen_tools.append([tool.name for tool in info.function_tools])
        seen_instructions.append(info.instructions or "")
        if turn == 1:
            # Consume 75% of 100 tokens -> triggers wrap_up on turn 2.
            return ModelResponse(
                parts=[ToolCallPart("explore", {"q": "a"})],
                usage=RequestUsage(input_tokens=50, output_tokens=25),
            )
        if turn == 2:
            # Consume another 15 tokens (total 90/100) -> triggers submit_only on turn 3.
            return ModelResponse(
                parts=[ToolCallPart("explore", {"q": "b"})],
                usage=RequestUsage(input_tokens=10, output_tokens=5),
            )
        return ModelResponse(
            parts=[TextPart("final answer")],
            usage=RequestUsage(input_tokens=5, output_tokens=5),
        )

    guard = BudgetGuard(
        budget=Budget(
            max_tokens=100,
            wrap_up_at=0.75,
            submit_only_at=0.90,
            on_exceed="submit_best_effort",
        ),
        keep_tools=frozenset({"submit_note"}),
    )
    agent = Agent(FunctionModel(model), name="researcher", capabilities=[guard])

    @agent.tool_plain
    def explore(q: str) -> str:
        return f"found {q}"

    @agent.tool_plain
    def submit_note(text: str) -> str:
        return text

    result = await agent.run("investigate")
    assert result.output == "final answer"

    # Turn 1 (explore): both tools present, no wrap-up/submit-only instruction.
    assert sorted(seen_tools[0]) == ["explore", "submit_note"]
    assert WRAP_UP_INSTRUCTION not in seen_instructions[0]
    assert SUBMIT_ONLY_INSTRUCTION not in seen_instructions[0]

    # Turn 2 (wrap_up): both tools present, wrap-up instruction injected.
    assert sorted(seen_tools[1]) == ["explore", "submit_note"]
    assert WRAP_UP_INSTRUCTION in seen_instructions[1]

    # Turn 3 (submit_only): exploration tool stripped, keep_tools retained, submit-only injected.
    assert seen_tools[2] == ["submit_note"]
    assert SUBMIT_ONLY_INSTRUCTION in seen_instructions[2]


async def test_budget_guard_raises_budget_exceeded_when_wall_clock_expires() -> None:
    now = [0.0]

    def clock() -> float:
        return now[0]

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        now[0] += 10.0
        return ModelResponse(parts=[ToolCallPart("ping", {})])

    guard = BudgetGuard(
        budget=Budget(max_wall_seconds=5.0, on_exceed="halt"),
        clock=clock,
    )
    agent = Agent(FunctionModel(model), name="slow", capabilities=[guard])

    @agent.tool_plain
    def ping() -> str:
        return "pong"

    with pytest.raises(BudgetExceeded, match="wall-clock budget exceeded"):
        await agent.run("go")


async def test_factory_run_records_usage_on_steps_and_rolls_up_onto_run() -> None:
    designer = Agent(TestModel(custom_output_text="Design."), name="designer")
    builder = Agent(TestModel(custom_output_text="Built."), name="builder")
    factory = Factory("software", [station(designer), station(builder)])

    run = await factory.run("Build it.", store=MemoryStore())

    assert run.outcome == "passed"
    assert len(run.steps) == 2
    assert run.steps[0].usage.requests >= 1
    assert run.steps[1].usage.requests >= 1
    assert run.usage.requests == run.steps[0].usage.requests + run.steps[1].usage.requests
    assert run.usage.total_tokens == (
        run.steps[0].usage.total_tokens + run.steps[1].usage.total_tokens
    )
    assert run.usage.wall_seconds >= 0.0


async def test_station_budget_exceeded_escalates_or_halts_according_to_on_exceed() -> None:
    def looping_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[ToolCallPart("step", {})])

    worker = Agent(FunctionModel(looping_model), name="worker")

    @worker.tool_plain
    def step() -> str:
        return "ok"

    escalating = Factory(
        "escalating",
        [station(worker, budget=Budget(max_requests=1, on_exceed="escalate"))],
    )
    run = await escalating.run("do work", store=MemoryStore())
    assert run.outcome == "waiting"
    assert run.waiting is not None
    assert run.waiting.kind == "escalation"
    assert any("budget exceeded" in r for r in run.waiting.reasons)

    halting = Factory(
        "halting",
        [station(worker, budget=Budget(max_requests=1, on_exceed="halt"))],
    )
    stopped = await halting.run("do work", store=MemoryStore())
    assert stopped.outcome == "errored"
    assert stopped.steps[-1].outcome == "did_not_run"
    assert "budget exceeded" in (stopped.steps[-1].reason or "")


async def test_rework_circuit_breaker_escalates_after_identical_gate_failures() -> None:
    attempts = 0

    @gate(version="1")
    def always_same_error(output: Artifact[str], evidence: Evidence) -> Verdict:
        return failed("syntax error on line 42")

    @station(gate=always_same_error)
    async def build(ctx: StationContext, prompt: str) -> str:
        nonlocal attempts
        attempts += 1
        return f"attempt-{attempts}"

    factory = Factory(
        "software",
        [build],
        rework=[Rework(build, limit=5, identical_failure_limit=2)],
    )

    run = await factory.run("fix it", store=MemoryStore())

    assert attempts == 2
    assert run.outcome == "waiting"
    assert run.waiting is not None
    assert run.waiting.kind == "escalation"
    assert run.waiting.reasons[0].startswith("circuit breaker:")
    assert "syntax error on line 42" in run.waiting.reasons


def test_rework_rejects_identical_failure_limit_below_two() -> None:
    @gate(version="1")
    def ok(output: Artifact[str], evidence: Evidence) -> Verdict:
        return passed("ok")

    @station(gate=ok)
    async def build(ctx: StationContext, prompt: str) -> str:
        return prompt

    with pytest.raises(FactoryDefinitionError, match="identical_failure_limit"):
        Factory("bad", [build], rework=[Rework(build, limit=3, identical_failure_limit=1)])


async def test_continued_conversation_does_not_double_count_usage() -> None:
    agent = Agent(TestModel(custom_output_text="ok"), name="cont")

    @station(agents=(agent,))
    async def multi_turn(ctx: StationContext, text: str) -> str:
        first = (await ctx.run_agent(agent, text)).output
        second = (await ctx.run_agent(agent, f"refine:{first}")).output
        return str(second)

    factory = Factory("f", [multi_turn], budget=Budget(max_requests=3))
    run = await factory.run("hi", store=MemoryStore())

    assert run.outcome == "passed"
    assert run.usage.requests == 2
    assert run.steps[0].usage.requests == 2


async def test_station_budget_is_scoped_to_station_while_factory_budget_still_applies() -> None:
    first_agent = Agent(TestModel(custom_output_text="a"), name="first")
    second_agent = Agent(TestModel(custom_output_text="b"), name="second")

    @station(agents=(first_agent,))
    async def step1(ctx: StationContext, text: str) -> str:
        return str((await ctx.run_agent(first_agent, text)).output)

    @station(agents=(second_agent,), budget=Budget(max_requests=2))
    async def step2(ctx: StationContext, text: str) -> str:
        return str((await ctx.run_agent(second_agent, text)).output)

    factory = Factory("f", [step1, step2], budget=Budget(max_requests=3))
    run = await factory.run("go", store=MemoryStore())

    assert run.outcome == "passed"
    assert run.usage.requests == 2


async def test_failed_agent_call_still_records_spend_on_step_and_run() -> None:
    agent = Agent(TestModel(custom_output_text="ok"), name="limited")

    @agent.tool_plain
    def ping() -> str:
        return "pong"

    @station(agents=(agent,), budget=Budget(max_requests=1, on_exceed="escalate"))
    async def work(ctx: StationContext, text: str) -> str:
        return str((await ctx.run_agent(agent, text)).output)

    factory = Factory("f", [work])
    run = await factory.run("go", store=MemoryStore())

    assert run.outcome == "waiting"
    assert run.usage.requests >= 1
    assert run.steps[0].usage.requests >= 1


async def test_wall_clock_budget_enforced_after_agent_free_station_completes() -> None:
    import anyio

    @station(budget=Budget(max_wall_seconds=0.01, on_exceed="halt"))
    async def slow(ctx: StationContext, text: str) -> str:
        await anyio.sleep(0.03)
        return text

    factory = Factory("f", [slow])
    run = await factory.run("go", store=MemoryStore())

    assert run.outcome == "errored"
    assert run.steps[0].error_type == "BudgetExceeded"
