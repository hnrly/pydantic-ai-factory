"""A goal is what a factory commits to; signals are how work can arrive on its own."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai_harness import Goal as HarnessGoal

from pydantic_ai_factory import (
    Checkpoint,
    Criterion,
    Declined,
    Factory,
    FactoryDefinitionError,
    FeedbackUnit,
    Goal,
    IntakeError,
    MemoryStore,
    Outcome,
    Signal,
    StationContext,
    StationInputInvalid,
    station,
)

pytestmark = pytest.mark.anyio


class BugReport(BaseModel):
    title: str


@station
async def design(ctx: StationContext[Any], goal: Goal) -> str:
    return f"A design for: {goal.objective}"


@station(approval=True)
async def build(ctx: StationContext[Any], design: str) -> str:
    return f"Built from {design}"


async def triage(signals: Sequence[Signal[Any]]) -> Goal | Declined:
    bugs = [s.payload for s in signals if isinstance(s.payload, BugReport)]
    if not bugs:
        return Declined("no bug report among the signals")
    return Goal(f"Fix the to-do list page: {bugs[0].title}")


software = Factory("software", [design], accept=triage)
REPORT = BugReport(title="Ticked tasks come back after a reload")


def test_a_mission_is_a_frozen_record_with_an_id() -> None:
    goal = Goal(
        "A to-do list web page.",
        criteria=["Ticked tasks stay ticked after a reload."],
        constraints=("One HTML file, no server.",),
    )

    assert goal.id.startswith("goal-")
    assert goal.criteria == ("Ticked tasks stay ticked after a reload.",)
    assert goal.signals == ()
    assert Goal.model_validate_json(goal.model_dump_json()) == goal
    assert Goal("x").id != Goal("x").id
    with pytest.raises(ValueError, match="frozen"):
        goal.objective = "something else"  # type: ignore[misc]


async def test_a_string_becomes_a_mission_when_the_first_station_takes_one() -> None:
    store = MemoryStore()

    run = await software.run("A to-do list web page.", store=store)

    first = await store.get(run.input_ref, Goal)
    assert first.payload.objective == "A to-do list web page."
    assert run.goal_id == first.payload.id
    assert run.output == "A design for: A to-do list web page."


async def test_every_artifact_a_run_makes_carries_the_missions_id() -> None:
    store = MemoryStore()
    goal = Goal("A to-do list web page.")

    run = await Factory("software", [design, build]).run(goal, store=store)
    run = await Factory("software", [design, build]).resume(run.approve(by="luke"), store=store)

    refs = [run.input_ref, *(step.output_ref for step in run.steps if step.output_ref)]
    assert len(refs) == 3
    for ref in refs:
        assert (await store.get(ref, Any)).goal_id == goal.id


def echo_prompt(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    prompt = next(
        part.content
        for message in messages
        for part in getattr(message, "parts", ())
        if isinstance(part, UserPromptPart)
    )
    return ModelResponse(parts=[TextPart(f"Design for: {prompt}")])


designer = Agent(FunctionModel(echo_prompt), name="designer")


def test_a_mission_with_only_an_objective_is_its_own_prompt() -> None:
    assert Goal("A to-do list web page.").as_prompt() == "A to-do list web page."


def test_a_missions_prompt_lists_its_criteria_and_constraints_when_it_has_them() -> None:
    goal = Goal(
        "A to-do list web page.",
        criteria=("Ticked tasks stay ticked after a reload.",),
        constraints=("One HTML file.", "No server."),
    )

    assert goal.as_prompt() == (
        "A to-do list web page.\n\n"
        "Success criteria:\n- Ticked tasks stay ticked after a reload.\n\n"
        "Constraints:\n- One HTML file.\n- No server."
    )
    assert Goal("x", constraints=("y",)).as_prompt() == "x\n\nConstraints:\n- y"


async def test_a_station_that_takes_text_is_given_the_mission_as_its_prompt() -> None:
    store = MemoryStore()
    factory = Factory("software", [station(designer)])
    goal = Goal("A to-do list web page.", constraints=("One HTML file.",))

    run = await factory.run(goal, store=store)

    assert run.output == f"Design for: {goal.as_prompt()}"
    assert run.goal_id == goal.id
    assert run.goal_ref is not None
    assert (await store.get(run.goal_ref, Goal)).payload == goal
    first = await store.get(run.input_ref, str)
    assert (first.inputs, first.goal_id) == ((run.goal_ref,), goal.id)
    for step in run.steps:
        assert step.output_ref is not None
        assert (await store.get(step.output_ref, Any)).goal_id == goal.id


async def test_a_string_and_a_mission_of_it_give_a_text_station_the_same_prompt() -> None:
    factory = Factory("software", [station(designer)])

    from_text = await factory.run("A to-do list web page.", store=MemoryStore())
    from_mission = await factory.run(Goal("A to-do list web page."), store=MemoryStore())

    assert from_text.output == from_mission.output == "Design for: A to-do list web page."
    assert from_text.goal_id is not None
    assert from_text.goal_id != from_mission.goal_id


async def test_a_mission_made_by_intake_runs_through_an_agent_station_and_emits_its_outcome() -> (
    None
):
    store = MemoryStore()
    factory = Factory("software", [station(designer)], accept=triage)
    goal = await factory.intake([Signal(REPORT)], store=store)
    assert isinstance(goal, Goal)

    run = await factory.run(goal, store=store)

    assert run.output == f"Design for: {goal.objective}"
    assert run.outcome_signal is not None
    outcome = (await store.get(run.outcome_signal, Signal[Outcome])).payload.payload
    assert (outcome.goal_id, outcome.goal_ref, outcome.outcome) == (
        goal.id,
        run.goal_ref,
        "passed",
    )
    assert (await store.get(outcome.goal_ref, Goal)).inputs == goal.signals


async def test_a_factory_whose_first_station_takes_something_else_runs_without_a_mission() -> None:
    @station
    async def count(ctx: StationContext[Any], words: list[str]) -> int:
        return len(words)

    run = await Factory("count", [count]).run(["a", "b"], store=MemoryStore())

    assert (run.output, run.goal_id, run.goal_ref) == (2, None, None)


async def test_a_blank_objective_is_refused_before_any_station_runs() -> None:
    with pytest.raises(StationInputInvalid, match="at least 1 character"):
        await software.run("", store=MemoryStore())


async def test_a_mission_built_by_hand_records_no_signals_and_emits_nothing() -> None:
    store = MemoryStore()

    run = await software.run(Goal("A to-do list web page."), store=store)

    assert (run.outcome, run.outcome_signal) == ("passed", None)
    assert len(store) == 2  # the goal and the design, nothing more


async def test_intake_stores_each_signal_and_the_mission_records_them() -> None:
    store = MemoryStore()
    report = Signal(REPORT, source="github")

    goal = await software.intake([report], store=store)

    assert isinstance(goal, Goal)
    assert goal.objective == "Fix the to-do list page: Ticked tasks come back after a reload"
    (ref,) = goal.signals
    stored = await store.get(ref, Signal[BugReport])
    assert (stored.payload.payload, stored.payload.source) == (REPORT, "github")


async def test_intake_does_not_start_a_run() -> None:
    store = MemoryStore()

    await software.intake([Signal(REPORT)], store=store)

    assert len(store) == 1


async def test_a_declined_intake_names_the_signals_it_turned_down() -> None:
    store = MemoryStore()

    declined = await software.intake([Signal("a chat message")], store=store)

    assert isinstance(declined, Declined)
    assert declined.reason == "no bug report among the signals"
    assert len(declined.signals) == 1
    assert await store.exists(declined.signals[0])


async def test_the_signals_stay_stored_when_accept_raises() -> None:
    store = MemoryStore()

    def broken(signals: Sequence[Signal[Any]]) -> Goal:
        raise RuntimeError("the triage service is down")

    with pytest.raises(RuntimeError, match="down"):
        await Factory("software", [design], accept=broken).intake([Signal(REPORT)], store=store)
    assert len(store) == 1


def test_accept_may_be_a_plain_function_and_intake_may_be_called_from_sync_code() -> None:
    def take_everything(signals: Sequence[Signal[Any]]) -> Goal:
        return Goal(f"{len(signals)} things")

    factory = Factory("software", [design], accept=take_everything)
    goal = factory.intake_sync([Signal(REPORT), Signal("x")], store=MemoryStore())

    assert isinstance(goal, Goal)
    assert (goal.objective, len(goal.signals)) == ("2 things", 2)


async def test_intake_refuses_what_it_cannot_decide() -> None:
    store = MemoryStore()

    def confused(signals: Sequence[Signal[Any]]) -> Any:
        return "yes"

    with pytest.raises(IntakeError, match="no accept function"):
        await Factory("software", [design]).intake([Signal(REPORT)], store=store)
    with pytest.raises(IntakeError, match="at least one signal"):
        await software.intake([], store=store)
    with pytest.raises(IntakeError, match="wrap it in Signal"):
        await software.intake([REPORT], store=store)  # type: ignore[list-item]
    with pytest.raises(IntakeError, match="returned str"):
        await Factory("software", [design], accept=confused).intake([Signal(REPORT)], store=store)


def test_a_factory_refuses_an_accept_that_is_not_a_function() -> None:
    with pytest.raises(FactoryDefinitionError, match="accept must be a function"):
        Factory("software", [design], accept="triage")  # type: ignore[arg-type]


def test_storing_the_same_signal_twice_gives_the_same_artifact() -> None:
    store = MemoryStore()
    report = Signal(REPORT)

    first = software.intake_sync([report], store=store)
    second = software.intake_sync([report], store=store)

    assert isinstance(first, Goal) and isinstance(second, Goal)
    assert first.signals == second.signals
    assert first.id != second.id


async def test_a_run_of_a_mission_made_by_intake_emits_an_outcome_signal_when_it_ends() -> None:
    store = MemoryStore()
    goal = await software.intake([Signal(REPORT)], store=store)
    assert isinstance(goal, Goal)

    run = await software.run(goal, store=store)

    assert run.outcome_signal is not None
    assert (await store.get_run(run.run_id)).outcome_signal == run.outcome_signal
    emitted = await store.get(run.outcome_signal, Signal[Outcome])
    outcome = emitted.payload.payload
    assert emitted.payload.source == "software"
    assert (outcome.factory, outcome.run_id, outcome.goal_id) == (
        "software",
        run.run_id,
        goal.id,
    )
    assert (outcome.outcome, outcome.finished, outcome.output_ref) == (
        "passed",
        True,
        run.output_ref,
    )
    assert outcome.goal_ref == run.goal_ref == run.input_ref
    assert (await store.get(run.input_ref, Goal)).inputs == goal.signals


async def test_a_waiting_run_emits_its_outcome_only_once_it_ends() -> None:
    store = MemoryStore()
    factory = Factory("software", [design, build], accept=triage)
    goal = await factory.intake([Signal(REPORT)], store=store)

    waiting = await factory.run(goal, store=store)
    assert (waiting.outcome, waiting.outcome_signal) == ("waiting", None)

    ended = await factory.resume(waiting.reject(by="luke", note="not this way"), store=store)
    assert ended.outcome_signal is not None
    outcome = (await store.get(ended.outcome_signal, Signal[Outcome])).payload.payload
    assert (outcome.outcome, outcome.finished, outcome.output_ref) == ("failed", False, None)


async def test_an_outcome_signal_can_come_back_in_through_intake() -> None:
    store = MemoryStore()
    goal = await software.intake([Signal(REPORT)], store=store)
    run = await software.run(goal, store=store)
    assert run.outcome_signal is not None
    seen: list[object] = []

    def follow_up(signals: Sequence[Signal[Any]]) -> Declined:
        seen.extend(s.payload for s in signals)
        return Declined("nothing more to do")

    emitted = await store.get(run.outcome_signal, Signal[Outcome])
    declined = await Factory("software", [design], accept=follow_up).intake(
        [emitted.payload], store=store
    )

    assert isinstance(declined, Declined)
    assert declined.signals == (run.outcome_signal,)
    assert isinstance(seen[0], Outcome)


def test_goal_supports_structured_criteria_out_of_scope_owner_and_scope_key() -> None:
    criterion = Criterion(
        id="persist-reload",
        description="Ticked tasks stay ticked after a reload.",
        metric="reload_pass_rate",
        threshold="100%",
        check_type="deterministic",
        severity="hard",
    )
    goal = Goal(
        "Build a to-do list web page.",
        criteria=(criterion, "Works offline."),
        constraints=("One HTML file.",),
        out_of_scope=("User accounts.",),
        owner="luke",
        scope_key="todo-web",
    )
    assert goal.owner == "luke"
    assert goal.scope_key == "todo-web"
    assert goal.out_of_scope == ("User accounts.",)
    prompt = goal.as_prompt()
    assert "Build a to-do list web page." in prompt
    assert (
        "Success criteria:\n"
        "- [persist-reload] Ticked tasks stay ticked after a reload. "
        "(metric: reload_pass_rate, threshold: 100%)\n"
        "- Works offline." in prompt
    )
    soft = Goal(
        "Improve docs.",
        criteria=(
            Criterion(
                id="clarity",
                description="Readable by newcomers.",
                check_type="human",
                severity="soft",
            ),
        ),
    )
    assert "(check: human, severity: soft)" in soft.as_prompt()
    assert "Constraints:\n- One HTML file." in prompt
    assert "Out of scope:\n- User accounts." in prompt


async def test_goal_as_capability_composes_with_pydantic_ai_harness_goal() -> None:
    goal = Goal(
        "Write a greeting that contains the word READY.",
        criteria=(
            Criterion(
                id="contains-ready",
                description="Output must contain READY.",
            ),
        ),
    )

    attempts: list[str] = []

    async def verify(_ctx: Any, output: Any) -> str | None:
        text = str(output)
        attempts.append(text)
        if "READY" not in text:
            return "Output is missing the word READY."
        return None

    cap = goal.as_capability(verify=verify, headless=True, id="custom-goal")
    assert isinstance(cap, HarnessGoal)
    assert cap.id == "custom-goal"
    assert cap.goal == goal.as_prompt()

    replies = iter(["first draft without keyword", "final output: READY"])

    def scripted(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(next(replies))])

    agent: Agent[None, str] = Agent(
        FunctionModel(scripted),
        name="verifier_worker",
        capabilities=[cap],
    )
    result = await agent.run("Start")
    assert result.output == "final output: READY"
    assert attempts == ["first draft without keyword", "final output: READY"]


async def test_checkpoint_human_answers_record_structured_feedback_units() -> None:
    @station(approval=Checkpoint(approvers=("luke",)))
    async def draft(ctx: StationContext, goal: Goal) -> str:
        return f"attempt {ctx.attempt}: {goal.objective}"

    factory = Factory("feedback-demo", [draft])
    store = MemoryStore()
    goal = Goal("Ship the release notes.", scope_key="release-notes")

    waiting1 = await factory.run(goal, store=store)
    assert waiting1.outcome == "waiting"
    assert waiting1.feedback_units == ()

    waiting2 = await factory.resume(
        waiting1.request_changes(by="luke", note="Add breaking changes section."),
        store=store,
    )
    assert waiting2.outcome == "waiting"
    assert len(waiting2.feedback_units) == 1
    unit1 = waiting2.feedback_units[0]
    assert isinstance(unit1, FeedbackUnit)
    assert unit1.run_id == waiting1.run_id
    assert unit1.goal_id == goal.id
    assert unit1.verdict == "changes_requested"
    assert unit1.note == "Add breaking changes section."
    assert unit1.reviewer == "luke"
    assert len(unit1.evidence_refs) == 1

    passed = await factory.resume(
        waiting2.approve(by="luke", note="Looks good."),
        store=store,
    )
    assert passed.outcome == "passed"
    assert len(passed.feedback_units) == 2
    assert passed.feedback_units[1].verdict == "accepted"
    assert passed.feedback_units[1].note == "Looks good."
    assert passed.feedback_units[1].reviewer == "luke"


async def test_checkpoint_records_feedback_units_for_typed_input_runs_without_goal() -> None:
    @station(approval=Checkpoint(approvers=("compliance",)))
    async def review(ctx: StationContext, report: BugReport) -> str:
        return f"reviewed: {report.title}"

    factory = Factory("typed-feedback", [review])
    store = MemoryStore()

    waiting = await factory.run(BugReport(title="Missing disclaimer"), store=store)
    assert waiting.outcome == "waiting"
    assert waiting.goal_id is None

    done = await factory.resume(waiting.approve(by="compliance", note="Signed off."), store=store)
    assert done.outcome == "passed"
    assert len(done.feedback_units) == 1
    assert done.feedback_units[0].goal_id is None
    assert done.feedback_units[0].verdict == "accepted"
    assert done.feedback_units[0].note == "Signed off."
    assert done.feedback_units[0].reviewer == "compliance"
