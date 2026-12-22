"""The software factory's Design station: draft, review by fresh goldfish, then a person."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any

import pytest
from pydantic_ai import ModelMessage, ModelRequest, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.profiles import ModelProfile
from scripted import PLAN

import pydantic_ai_factory_software as software_package
from pydantic_ai_factory import (
    Artifact,
    Evidence,
    Factory,
    FactoryDefinitionError,
    Goal,
    MemoryStore,
    Verdict,
)
from pydantic_ai_factory.methodologies import ElephantGoldfish, Goldfish, GoldfishReport
from pydantic_ai_factory_software import (
    DESIGN_GOLDFISH,
    DESIGN_STANDARDS,
    DESIGNER_INSTRUCTIONS,
    Check,
    Design,
    SoftwareFactory,
    design_is_buildable,
    design_review,
    design_station,
    render_markdown,
    rigorous,
)
from pydantic_ai_factory_software._offline import offline_model

GOAL = "A to-do list web page where I can add tasks and tick them off."
TODO: dict[str, Any] = {
    "title": "To-do list",
    "summary": "Keep track of tasks in a browser.",
    "behaviour": ["Type a task and press Enter to add it.", "Tick a task's box to mark it done."],
    "acceptance_criteria": [
        "A task typed and entered appears in the list.",
        "Ticked tasks stay ticked after a reload.",
    ],
    "non_goals": ["Accounts"],
    **PLAN,
}
BLANK = "Pressing Enter on a blank task adds nothing."
BLANK_FINDING = {
    "severity": "Major",
    "kind": "gap",
    "issue": "The design never says what happens to a blank task.",
}


def said(messages: list[ModelMessage]) -> str:
    return "\n".join(
        str(getattr(part, "content", ""))
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
    )


def output(info: AgentInfo, args: dict[str, Any]) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])


class Designer:
    """The designer's model: gives drafts in turn, and keeps every conversation it saw."""

    def __init__(self, *drafts: dict[str, Any] | ModelResponse) -> None:
        self.drafts = list(drafts)
        self.seen: list[list[ModelMessage]] = []

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self.seen.append(list(messages))
        reply = self.drafts.pop(0) if len(self.drafts) > 1 else self.drafts[0]
        return reply if isinstance(reply, ModelResponse) else output(info, reply)


class Pond:
    """The goldfish's model: each goldfish, told apart by its stage, gives findings in turn."""

    def __init__(self, **findings: list[list[dict[str, Any]]]) -> None:
        self.findings = findings
        self.read: dict[str, list[str]] = {fish.name: [] for fish in DESIGN_GOLDFISH}

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        name = next(
            fish.name
            for fish in DESIGN_GOLDFISH
            if f"Stage: {fish.stage}." in (info.instructions or "")
        )
        self.read[name].append(said(messages[:1]))
        queue = self.findings.get(name, [[]])
        found = queue.pop(0) if len(queue) > 1 else queue[0]
        reply: dict[str, Any] = {"findings": found}
        if name == "comprehension":
            reply["explain_back"] = {
                "problem": "Keeping track of tasks.",
                "who": "One person.",
                "approach": "A to-do list in the browser: add tasks, tick them off.",
            }
        return output(info, reply)


def factory(designer: Designer, pond: Pond | None = None, **options: Any) -> SoftwareFactory:
    """The software factory as shipped, with scripted models for the designer and goldfish."""
    review = design_review(FunctionModel(pond or Pond()))
    station = design_station(FunctionModel(designer), method=review)
    return SoftwareFactory(FunctionModel(designer), design=station, **options)


def reports(store: MemoryStore, refs: Any) -> list[GoldfishReport]:
    return [
        store.get_sync(ref, GoldfishReport).payload for ref in refs if ref.type == "GoldfishReport"
    ]


def test_a_mission_is_drafted_reviewed_and_waits_for_a_person_to_approve_the_design() -> None:
    pond = Pond()
    software = factory(Designer({**TODO, "behaviour": [*TODO["behaviour"], BLANK]}), pond)
    store = MemoryStore()

    run = software.run_sync(GOAL, store=store)

    assert run.outcome == "waiting"
    assert run.waiting is not None and run.waiting.kind == "approval"
    assert isinstance(run.waiting.output, Design)
    assert run.waiting.output.title == "To-do list"
    assert run.goal_ref is not None
    # Two clean rounds in a row: every goldfish reads the same draft twice.
    assert {name: len(texts) for name, texts in pond.read.items()} == {
        "comprehension": 2,
        "critique": 2,
        "readiness": 2,
    }
    assert "Ticked tasks stay ticked after a reload." in pond.read["readiness"][0]


def test_approving_the_design_passes_the_run_with_the_design_as_its_output() -> None:
    software = factory(Designer({**TODO, "behaviour": [*TODO["behaviour"], BLANK]}))
    store = MemoryStore()
    run = software.run_sync(GOAL, store=store)

    done = software.resume_sync(run.approve(by="reviewer"), store=store)

    assert done.outcome == "passed"
    assert isinstance(done.output, Design)
    assert done.output.behaviour[-1] == BLANK
    assert [decision.by for decision in done.answers] == ["reviewer"]


def test_a_finding_goes_back_to_the_designer_who_revises_in_the_same_conversation() -> None:
    designer = Designer(TODO, {**TODO, "behaviour": [*TODO["behaviour"], BLANK]})
    software = factory(designer, Pond(critique=[[BLANK_FINDING], []]))
    store = MemoryStore()

    run = software.run_sync(GOAL, store=store)

    assert run.waiting is not None and run.waiting.kind == "approval"
    rounds = reports(store, run.steps[-1].evidence)
    assert [(f.id, f.severity, f.issue) for f in rounds[0].findings] == [
        ("r1-critique-1", "Major", "The design never says what happens to a blank task.")
    ]
    assert [r.clean for r in rounds] == [False, True, True]
    assert GOAL in said(designer.seen[-1])
    assert "r1-critique-1" in said(designer.seen[-1])


def test_a_contested_finding_goes_to_a_person_who_can_accept_the_design_once() -> None:
    contest = ModelResponse(
        parts=[
            ToolCallPart(
                "contest",
                {"finding_id": "r1-readiness-1", "evidence": "The goal asks for one file."},
                "contest-1",
            )
        ]
    )
    one_file = {**TODO, "behaviour": [*TODO["behaviour"], BLANK, "Everything is in index.html."]}
    styles = {
        "severity": "Major",
        "kind": "decision_left_to_builder",
        "issue": "The design does not say where the styles go.",
    }
    software = factory(Designer(one_file, contest, one_file), Pond(readiness=[[styles], []]))
    store = MemoryStore()

    run = software.run_sync("A to-do list page. Keep it to one file.", store=store)

    assert run.waiting is not None and run.waiting.kind == "escalation"
    assert run.waiting.reasons == (
        "clean_final_round: r1-readiness-1 contested: The design does not say where the "
        "styles go. (The goal asks for one file.)",
    )
    done = software.resume_sync(run.approve(by="reviewer", note="One file is right."), store=store)
    assert done.outcome == "passed"
    assert [a.model_dump(include={"waiting", "overrode"}) for a in done.answers] == [
        {"waiting": "escalation", "overrode": True}
    ]


def test_asking_for_changes_sends_the_note_to_the_designer_and_reviews_afresh() -> None:
    first = {**TODO, "behaviour": [*TODO["behaviour"], BLANK]}
    deleting = {**first, "behaviour": [*first["behaviour"], "Each task has a delete button."]}
    designer = Designer(first, deleting)
    pond = Pond()
    software = factory(designer, pond)
    store = MemoryStore()
    run = software.run_sync(GOAL, store=store)

    run = software.resume_sync(
        run.request_changes(by="reviewer", note="Add a way to delete tasks."), store=store
    )

    assert run.waiting is not None and run.waiting.kind == "approval"
    assert isinstance(run.waiting.output, Design)
    assert run.waiting.output.behaviour[-1] == "Each task has a delete button."
    assert "reviewer: Add a way to delete tasks." in said(designer.seen[-1])
    assert GOAL in said(designer.seen[-1])
    assert [r.round for r in reports(store, run.steps[-1].evidence)] == [1, 2]
    assert "delete button" in pond.read["critique"][-1]


def test_a_design_with_open_questions_is_sent_back_then_a_person_decides() -> None:
    asking = {**TODO, "open_questions": ["Should ticked tasks move to the bottom?"]}
    designer = Designer(asking)
    software = factory(designer, repairs=2)
    store = MemoryStore()

    run = software.run_sync(GOAL, store=store)

    assert run.attempts("design") == 3
    assert run.reworked == {"design": 2}
    assert run.waiting is not None and run.waiting.kind == "escalation"
    assert run.waiting.reasons[0] == "rework ran out"
    assert "design_is_buildable: open question: Should ticked tasks move to the bottom?" in (
        run.waiting.reasons
    )
    assert "Should ticked tasks move to the bottom?" in said(designer.seen[-1])


def test_a_design_that_settles_its_open_questions_goes_on_to_approval() -> None:
    asking = {**TODO, "open_questions": ["Should ticked tasks move to the bottom?"]}
    software = factory(Designer(asking, TODO))
    store = MemoryStore()

    run = software.run_sync(GOAL, store=store)

    assert run.waiting is not None and run.waiting.kind == "approval"
    assert run.reworked == {"design": 1}


def test_a_mission_with_criteria_and_constraints_is_given_to_the_designer_whole() -> None:
    designer = Designer(TODO)
    goal = Goal(GOAL, criteria=["Works offline."], constraints=["One file."])

    run = factory(designer).run_sync(goal, store=MemoryStore())

    assert run.goal_id == goal.id
    assert "- Works offline." in said(designer.seen[0])
    assert "- One file." in said(designer.seen[0])


def test_the_goldfish_use_the_designers_model_unless_given_their_own() -> None:
    pond = Pond()
    designer = Designer(TODO)

    def both(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if "You are a goldfish" in (info.instructions or ""):
            return pond(messages, info)
        return designer(messages, info)

    run = SoftwareFactory(FunctionModel(both), methodologies=rigorous()).run_sync(
        GOAL, store=MemoryStore()
    )

    assert run.waiting is not None and run.waiting.kind == "approval"
    assert len(designer.seen) == 1
    assert len(pond.read["readiness"]) == 2


def test_the_factory_names_its_station_agent_and_methodology_before_a_run() -> None:
    lightweight = SoftwareFactory(FunctionModel(Designer(TODO)))
    assert isinstance(lightweight, Factory)
    assert lightweight.name == "software"
    assert [station.name for station in lightweight.stations] == ["design"]
    assert lightweight.stations[0].approval
    assert [agent.name for agent in lightweight.agents()["design"]] == ["designer"]
    assert lightweight.methodologies()["design"] == ()
    assert [rule.limit for rule in lightweight.rework] == [2]

    software = SoftwareFactory(FunctionModel(Designer(TODO)), methodologies=rigorous())
    assert [str(m.ref) for m in software.methodologies()["design"]] == ["elephant-goldfish@2"]
    [review] = software.methodologies()["design"]
    assert isinstance(review, ElephantGoldfish)
    assert (review.rounds, review.clean_rounds, review.settle_contests) == (4, 2, True)
    assert tuple(review.goldfish) == DESIGN_GOLDFISH


def test_the_factory_cannot_be_changed_once_made() -> None:
    software = SoftwareFactory(FunctionModel(Designer(TODO)))

    with pytest.raises(FrozenInstanceError):
        software.rounds = 3  # pyright: ignore[reportAttributeAccessIssue]


def test_options_reach_the_review_and_the_rework_rule() -> None:
    fish = (Goldfish("only", stage="critique", job="Find what is wrong."),)
    model = FunctionModel(Designer(TODO))
    method = ElephantGoldfish(goldfish=fish, rounds=4)
    software = SoftwareFactory(model, design=design_station(model, method=method), repairs=1)

    review = software.methodologies()["design"][0]
    assert getattr(review, "rounds") == 4  # noqa: B009
    assert [f.name for f in getattr(review, "goldfish")] == ["only"]  # noqa: B009
    assert [(rule.limit, rule.on_limit) for rule in software.rework] == [(1, "escalate")]


def test_a_software_factory_needs_a_model() -> None:
    with pytest.raises(FactoryDefinitionError, match="give it a model"):
        SoftwareFactory(None)  # pyright: ignore[reportArgumentType]


def test_a_software_factory_refuses_a_repairs_limit_below_one() -> None:
    with pytest.raises(FactoryDefinitionError, match="the limit must be a whole number"):
        SoftwareFactory(FunctionModel(Designer(TODO)), repairs=0)


def test_the_design_goldfish_read_in_order_each_held_to_its_own_standard() -> None:
    assert [(f.name, f.stage) for f in DESIGN_GOLDFISH] == [
        ("comprehension", "comprehension"),
        ("critique", "critique"),
        ("readiness", "readiness"),
    ]
    assert tuple(f.standard for f in DESIGN_GOLDFISH) == DESIGN_STANDARDS


def test_a_design_is_shown_as_markdown_with_a_section_per_field() -> None:
    design = Design.model_validate(TODO)

    text = render_markdown(design)

    assert text.startswith("# To-do list\n\nKeep track of tasks in a browser.\n")
    assert "- **AC2** Ticked tasks stay ticked after a reload." in text
    assert "## Open Questions\nNone.\n" in text
    assert "## The Problem\nNone.\n" in text
    assert render_markdown(Design.model_validate(TODO)) == text


FULL: dict[str, Any] = {
    **TODO,
    "problem": "Tasks live on paper and get lost.",
    "goals": ["Add and tick tasks in a browser."],
    "open_questions": ["Should ticked tasks move to the bottom?"],
    "assumptions": ["One person uses the page."],
    "journeys": [
        {
            "title": "Add a task",
            "given": "an empty list",
            "when": "a user types a task and presses Enter",
            "then": "the task appears in the list",
        }
    ],
    "architecture": "One page, with its script inline.",
    "decisions": [
        {"topic": "Storage", "choice": "Local storage", "reason": "No server.", "source": "person"}
    ],
    "alternatives": [
        {
            "title": "A server",
            "pros": "Shared lists.",
            "cons": "Hosting.",
            "rejected_because": "Out of scope.",
            "rejected_by": "person",
        },
        {
            "title": "A desktop app",
            "pros": "Works offline.",
            "cons": "An install.",
            "rejected_because": "A page needs nothing installed.",
            "rejected_by": "drafting",
        },
    ],
    "risks": [{"risk": "Storage is cleared.", "mitigation": "Say so on the page."}],
    "changes": [
        {"path": "index.html", "action": "create", "what": "The page.", "why": "It is the app."},
        {"path": "app.js", "action": "create", "what": "The script.", "why": "It keeps tasks."},
    ],
    "steps": [
        {"title": "Write the page", "changes": ["index.html"], "done_when": "It opens."},
        {
            "title": "Keep the tasks",
            "changes": ["app.js"],
            "depends_on": ["Write the page"],
            "done_when": "AC2 holds.",
        },
    ],
    "verification": [
        {"kind": "e2e", "check": "Add a task and reload.", "proves": [1, 2]},
        {"kind": "lint", "check": "Lint the script", "proves": []},
    ],
}
"""A design with something in every field, to show every heading and line format."""

HEADINGS = (
    "# To-do list",
    "## The Problem",
    "## Goals",
    "## Non-Goals",
    "## Open Questions",
    "## Assumptions",
    "## Critical User Journeys",
    "## Behaviour",
    "## Acceptance Criteria",
    "## Technical Plan",
    "### Decisions this plan rests on",
    "## Alternatives Considered",
    "## Risks",
    "## Detailed Implementation Plan",
    "### Changes",
    "### Order of Work",
    "## Verification Plan",
)


def test_render_markdown_writes_every_heading_once_in_the_fixed_order() -> None:
    lines = render_markdown(Design.model_validate(FULL)).splitlines()

    fixed = [line for line in lines if line in HEADINGS]

    assert fixed == list(HEADINGS)


@pytest.mark.parametrize(
    "section",
    [
        "# To-do list\n\nKeep track of tasks in a browser.\n\n## The Problem\n"
        "Tasks live on paper and get lost.\n",
        "## Goals\n- Add and tick tasks in a browser.\n",
        "## Non-Goals\n- Accounts\n",
        "## Open Questions\n- Should ticked tasks move to the bottom?\n",
        "## Assumptions\n- One person uses the page.\n",
        "## Critical User Journeys\n### Add a task\n- **Given** an empty list\n"
        "- **When** a user types a task and presses Enter\n"
        "- **Then** the task appears in the list\n",
        "## Behaviour\n- Type a task and press Enter to add it.\n",
        "## Acceptance Criteria\n- **AC1** A task typed and entered appears in the list.\n"
        "- **AC2** Ticked tasks stay ticked after a reload.\n",
        "## Technical Plan\nOne page, with its script inline.\n",
        "### Decisions this plan rests on\n| Topic | Decision | Reason | Source |\n"
        "|---|---|---|---|\n| Storage | Local storage | No server. | person |\n",
        "## Alternatives Considered\n### A server\n- **Pros**: Shared lists.\n"
        "- **Cons**: Hosting.\n- **Reason for rejection**: Rejected by author: Out of scope.\n",
        "- **Reason for rejection**: Rejected in drafting: A page needs nothing installed.\n",
        "## Risks\n- Storage is cleared. **Mitigation**: Say so on the page.\n",
        "## Detailed Implementation Plan\n### Changes\n"
        "- create `index.html`: The page. **Why**: It is the app.\n",
        "### Order of Work\n1. **Write the page**. Changes: `index.html`. Depends on: nothing. "
        "Done when: It opens.\n2. **Keep the tasks**. Changes: `app.js`. Depends on: Write the "
        "page. Done when: AC2 holds.\n",
        "## Verification Plan\n- e2e: Add a task and reload. Proves: AC1, AC2\n"
        "- lint: Lint the script. Proves: nothing\n",
    ],
)
def test_render_markdown_writes_each_section_in_its_fixed_line_format(section: str) -> None:
    assert section in render_markdown(Design.model_validate(FULL))


def test_render_markdown_keeps_a_table_cell_on_one_line_and_escapes_its_bars() -> None:
    decision = {"topic": "A | B", "choice": "A\nonly", "reason": "Simpler.", "source": "default"}
    design = Design.model_validate({**TODO, "decisions": [decision]})

    assert "| A \\| B | A only | Simpler. | default |" in render_markdown(design)


def test_a_stored_design_with_goal_and_exclusions_loads() -> None:
    stored = {
        "title": "To-do list",
        "goal": "Keep track of tasks in a browser.",
        "behaviour": ["Type a task and press Enter to add it."],
        "acceptance_criteria": ["A task typed and entered appears in the list."],
        "exclusions": ["Accounts"],
        "open_questions": [],
    }

    design = Design.model_validate(stored)

    assert design.summary == "Keep track of tasks in a browser."
    assert design.non_goals == ["Accounts"]
    assert "goal" not in design.model_dump() and "exclusions" not in design.model_dump()


def test_a_verification_item_may_name_a_criterion_as_ac_and_its_number() -> None:
    check = Check.model_validate({"kind": "unit", "check": "Run the tests.", "proves": ["AC2", 1]})

    assert check.proves == [2, 1]


def judge(design: dict[str, Any]) -> Verdict:
    return design_is_buildable.check(Artifact.create(Design.model_validate(design)), Evidence())


def test_a_design_a_builder_can_follow_passes_the_gate() -> None:
    verdict = judge(TODO)

    assert verdict.judgement == "passed"
    assert verdict.reasons == ("a builder can follow the design",)


def test_the_gate_fails_a_design_with_an_open_question() -> None:
    verdict = judge({**TODO, "open_questions": ["Should ticked tasks move to the bottom?"]})

    assert verdict.judgement == "failed"
    assert verdict.reasons == ("open question: Should ticked tasks move to the bottom?",)


ONE_STEP = PLAN["steps"][0]
ONE_CHANGE = PLAN["changes"][0]


@pytest.mark.parametrize(
    ("broken", "reasons"),
    [
        pytest.param(
            {"verification": [{"kind": "e2e", "check": "Add a task.", "proves": [1, 3]}]},
            [
                "AC2 is proved by no verification item",
                "verification 'Add a task.' proves AC3, which does not exist",
            ],
            id="1-every-criterion-is-proved-and-exists",
        ),
        pytest.param(
            {
                "steps": [{**ONE_STEP, "changes": ["index.html", "app.js"]}],
                "changes": [ONE_CHANGE, {**ONE_CHANGE, "path": "style.css"}],
            },
            [
                "step 'Write the page' changes `app.js`, which is not in changes",
                "change `style.css` is in no step",
            ],
            id="2-steps-and-changes-name-the-same-paths",
        ),
        pytest.param(
            {
                "steps": [
                    {**ONE_STEP, "depends_on": ["Test it"]},
                    {"title": "Test it", "depends_on": ["Write the page"]},
                    {"title": "Ship it", "depends_on": ["Deploy it"]},
                ]
            },
            [
                "step 'Ship it' depends on 'Deploy it', which is not a step",
                "the steps depend on each other in a loop: Write the page, Test it, Write the page",
            ],
            id="3-steps-depend-on-steps-that-exist-with-no-loop",
        ),
        pytest.param(
            {"decisions": [{"topic": "Storage", "choice": "Local storage"}]},
            ["decision 'Storage' has no reason", "decision 'Storage' has no source"],
            id="4-every-decision-has-a-reason-and-a-source",
        ),
        pytest.param(
            {"alternatives": []},
            ["the design records no alternative it rejected"],
            id="5-at-least-one-alternative",
        ),
        pytest.param(
            {"alternatives": [{"title": "A server"}]},
            ["alternative 'A server' has no reason for rejection"],
            id="5-each-alternative-has-a-reason-for-rejection",
        ),
        pytest.param(
            {"problem": "Tbd.", "steps": [{**ONE_STEP, "done_when": "todo: say"}]},
            ["`problem` holds Tbd", "`steps[0].done_when` holds todo"],
            id="6-no-field-says-tbd-or-todo",
        ),
        pytest.param(
            {
                "changes": [ONE_CHANGE, {**ONE_CHANGE, "action": "modify"}],
            },
            ["`index.html` appears 2 times in changes"],
            id="7-no-path-is-changed-twice",
        ),
    ],
)
def test_the_gate_fails_a_design_that_breaks_one_of_its_checks_and_names_the_item(
    broken: dict[str, Any], reasons: list[str]
) -> None:
    verdict = judge({**TODO, **broken})

    assert verdict.judgement == "failed"
    assert list(verdict.reasons) == reasons


def test_a_to_do_list_design_is_not_a_placeholder() -> None:
    verdict = judge({**TODO, "title": "Todos and to-do lists"})

    assert verdict.judgement == "passed"


def test_the_offline_design_passes_the_gate() -> None:
    software = SoftwareFactory(offline_model())

    run = software.run_sync(GOAL, store=MemoryStore())

    assert run.waiting is not None and run.waiting.kind == "approval"
    assert isinstance(run.waiting.output, Design)
    assert judge(run.waiting.output.model_dump()).judgement == "passed"


def test_the_software_factory_judges_its_design_with_the_new_gate_at_version_2() -> None:
    software = SoftwareFactory(FunctionModel(Designer(TODO)))

    station = software.stations[0]
    assert station.gate is not None
    assert (station.gate.name, station.gate.version) == ("design_is_buildable", "1")
    assert station.version == "2"
    assert software.version == "2"


def test_a_design_needs_behaviour_and_acceptance_criteria() -> None:
    with pytest.raises(ValueError, match="acceptance_criteria"):
        Design.model_validate({**TODO, "acceptance_criteria": []})


def test_the_package_exports_the_factory_design_build_workspaces_and_scripted_model() -> None:
    assert sorted(software_package.__all__) == sorted(
        [
            "BUILDER_INSTRUCTIONS",
            "DEFAULT_FORBIDDEN_PATHS",
            "DEFAULT_HIGH_RISK_PATTERNS",
            "DEFAULT_MAX_CI_HEAL_ROUNDS",
            "DEFAULT_SOFTWARE_MODEL",
            "DESIGNER_INSTRUCTIONS",
            "DESIGN_GOLDFISH",
            "DESIGN_STANDARDS",
            "METHODOLOGY_PACK_NAMES",
            "Alternative",
            "BuildBundle",
            "BuildSummary",
            "CICheckStatus",
            "CIHealer",
            "CIHealingAttempt",
            "CIStatus",
            "Change",
            "Check",
            "CheckResult",
            "CleanRoomRunner",
            "CloudSandboxWorkspace",
            "Decision",
            "Design",
            "DockerWorkspace",
            "Forge",
            "GitHubForge",
            "GitWorktreeWorkspace",
            "Journey",
            "PullRequestRef",
            "QualityReport",
            "ReleaseReport",
            "Risk",
            "RiskPolicy",
            "SnapshotCapture",
            "SoftwareFactory",
            "SoftwareMethodologies",
            "StackSlice",
            "StackedPRs",
            "Step",
            "ValidationReport",
            "WorkspaceIsolationError",
            "WorkspaceSnapshot",
            "__version__",
            "bare",
            "bug_fix",
            "build_is_valid",
            "build_station",
            "compound",
            "default_methodologies",
            "design_is_buildable",
            "design_review",
            "design_station",
            "ensure_workspace_capability",
            "is_workspace_capability",
            "make_build_gate",
            "make_quality_gate",
            "make_release_gate",
            "offline_model",
            "quality_is_verified",
            "quality_station",
            "release_is_ready",
            "release_station",
            "render_build_markdown",
            "render_markdown",
            "render_quality_markdown",
            "render_release_markdown",
            "resolve_methodology_pack",
            "rigorous",
            "spec_kit",
            "superpowers",
            "worktree_permissions",
        ]
    )


def test_the_designer_is_told_not_to_repeat_a_contested_finding_as_an_open_question() -> None:
    assert "do not also list it as an open question" in DESIGNER_INSTRUCTIONS
    description = Design.model_fields["acceptance_criteria"].description or ""
    assert "do not number them" in description.lower()


def test_the_designer_and_every_goldfish_ask_for_prompt_caching() -> None:
    cached: list[object] = []

    def recording(model: Designer | Pond) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            cached.append(info.model_request_parameters.cache)
            return model(messages, info)

        # A scripted model ignores caching unless its profile says it supports it.
        return FunctionModel(respond, profile=ModelProfile(supports_cache=True))

    designer = Designer({**TODO, "behaviour": [*TODO["behaviour"], BLANK]})
    review = design_review(recording(Pond()))
    station = design_station(recording(designer), method=review)
    software = SoftwareFactory(recording(designer), design=station)

    software.run_sync(GOAL, store=MemoryStore())

    # One draft, read by every goldfish in each of two clean rounds.
    assert cached == [True] * (1 + 2 * len(DESIGN_GOLDFISH))
