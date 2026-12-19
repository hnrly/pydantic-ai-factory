"""Zero-config software methodologies tests: InnerLoopValidation, TestDriven, SpecDriven."""

from __future__ import annotations

import json
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import Artifact, Evidence, MemoryStore, Producer
from pydantic_ai_factory_software import (
    Alternative,
    BuildBundle,
    BuildSummary,
    Change,
    Check,
    Decision,
    Design,
    GitWorktreeWorkspace,
    Journey,
    Step,
    build_station,
)
from pydantic_ai_factory_software.methodologies import (
    ElephantGoldfish,
    InnerLoopValidation,
    SpecCoverageReport,
    SpecCriterionStatus,
    SpecDriven,
    TestDriven,
    TestDrivenReport,
    TestRunObservation,
    ValidationCheck,
    discover_skill_names,
    discover_validation_config,
    elephant_goldfish,
    list_software_methodologies,
    parse_validation_yaml,
)


def _init_git_repo(path: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=str(path),
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=str(path),
        check=True,
        capture_output=True,
    )
    (path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "initial commit"],
        cwd=str(path),
        check=True,
        capture_output=True,
    )


def _sample_design() -> Design:
    return Design(
        title="Set VALUE to 2",
        summary="Update VALUE in app.py from 1 to 2.",
        behaviour=["app.VALUE equals 2."],
        journeys=[
            Journey(
                title="Import VALUE",
                given="app.py exists",
                when="caller imports VALUE",
                then="VALUE == 2",
            )
        ],
        acceptance_criteria=["app.VALUE equals 2."],
        decisions=[Decision(topic="Constant", choice="2", reason="Requested", source="request")],
        alternatives=[Alternative(title="Keep 1", rejected_because="Does not match spec.")],
        changes=[Change(path="app.py", action="modify", what="Set VALUE = 2")],
        steps=[Step(title="Update app.py", done_when="VALUE == 2")],
        verification=[
            Check(kind="unit", check="python -c 'import app; assert app.VALUE == 2'", proves=[1])
        ],
    )


def _artifact(payload: object) -> Artifact[object]:
    return Artifact.create(payload, produced_by=Producer(station="build", run_id="test-run"))


def test_software_methodologies_bundle_skills_and_reexport_core_methodologies() -> None:
    bundled = discover_skill_names("pydantic_ai_factory_software", subdir="skills")
    assert "inner-loop-validation" in bundled
    assert "test-driven" in bundled
    assert "spec-driven" in bundled

    names = list_software_methodologies()
    assert "inner_loop_validation" in names
    assert "test_driven" in names
    assert "spec_driven" in names
    assert "elephant_goldfish" in names

    # Zero-config instantiation with no required skills_dir.
    assert InnerLoopValidation().id == "inner_loop_validation"
    assert TestDriven().id == "test_driven"
    assert SpecDriven().id == "spec_driven"
    assert isinstance(elephant_goldfish(), ElephantGoldfish)


def test_validation_yaml_discovery_and_parsing(tmp_path: Path) -> None:
    assert discover_validation_config(tmp_path) is None

    factory_dir = tmp_path / ".factory"
    factory_dir.mkdir()
    (factory_dir / "validation.yaml").write_text(
        "max_retries: 2\nchecks:\n  - name: lint\n    command: echo lint-ok\n  - echo quick-ok\n",
        encoding="utf-8",
    )
    cfg = discover_validation_config(tmp_path)
    assert cfg is not None
    assert cfg.max_retries == 2
    assert len(cfg.checks) == 2
    assert cfg.checks[0] == ValidationCheck(name="lint", command="echo lint-ok")
    assert cfg.checks[1] == ValidationCheck(name="check-2", command="echo quick-ok")

    empty_cfg = parse_validation_yaml("")
    assert empty_cfg.checks == ()


@pytest.mark.posix_only
def test_inner_loop_validation_discovers_yaml_retries_on_failure_and_passes_after_autofix(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    factory_dir = repo / ".factory"
    factory_dir.mkdir()
    (factory_dir / "validation.yaml").write_text(
        "max_retries: 2\nchecks:\n"
        "  - name: check_value\n"
        "    command: python3 -B -c \"import app; assert app.VALUE == 2, f'got {app.VALUE}'\"\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", ".factory/validation.yaml"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "add validation config"], cwd=str(repo), check=True)

    # First attempt writes wrong value (VALUE = 3) -> check fails -> ModelRetry triggers auto-fix.
    # Second attempt writes VALUE = 2 -> check passes -> BuildBundle carries green ValidationReport.
    turn = {"step": 0}

    def _next_call(messages: list[ModelMessage], info: AgentInfo) -> tuple[str, str]:
        del messages
        step = turn["step"]
        turn["step"] += 1
        final_tool = info.output_tools[0].name if info.output_tools else "final_result"
        if step == 0:
            return ("read_file", json.dumps({"path": "app.py"}))
        if step == 1:
            return ("write_file", json.dumps({"path": "app.py", "content": "VALUE = 3\n"}))
        if step == 2:
            return (
                final_tool,
                BuildSummary(summary="Set VALUE = 3").model_dump_json(),
            )
        if step == 3:
            return ("write_file", json.dumps({"path": "app.py", "content": "VALUE = 2\n"}))
        return (
            final_tool,
            BuildSummary(summary="Fixed VALUE = 2").model_dump_json(),
        )

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        name, args = _next_call(messages, info)
        return ModelResponse(parts=[ToolCallPart(tool_name=name, args=args)])

    async def stream_respond(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[DeltaToolCalls]:
        name, args = _next_call(messages, info)
        yield {0: DeltaToolCall(name=name, json_args=args)}

    model = FunctionModel(respond, stream_function=stream_respond)
    store = MemoryStore()
    with GitWorktreeWorkspace(repo) as wt:
        station = build_station(model, workspace=wt, methods=[InnerLoopValidation()])
        result = station.run_sync(_sample_design(), store=store)

    assert result.outcome == "passed"
    assert result.output_ref is not None
    bundle = store.get_sync(result.output_ref, BuildBundle).payload
    assert bundle.changed_files == ("app.py",)
    assert bundle.validation.attempts == 2
    assert bundle.validation.all_passed
    assert bundle.validation.checks[0].name == "check_value"


def test_test_driven_gate_requires_red_before_green_by_default() -> None:
    tdd = TestDriven()

    green_only = TestDrivenReport(
        runs=(TestRunObservation(command="pytest -q", exit_code=0, passed=True),),
        saw_red=False,
        saw_green=True,
        red_before_green=False,
    )
    verdict_fail = tdd.judge(_artifact("out"), Evidence([_artifact(green_only)]))
    assert verdict_fail.judgement == "failed"

    red_then_green = TestDrivenReport(
        runs=(
            TestRunObservation(command="pytest -q", exit_code=1, passed=False),
            TestRunObservation(command="pytest -q", exit_code=0, passed=True),
        ),
        saw_red=True,
        saw_green=True,
        red_before_green=True,
    )
    verdict_pass = tdd.judge(_artifact("out"), Evidence([_artifact(red_then_green)]))
    assert verdict_pass.judgement == "passed"


def test_spec_driven_tool_and_gate_verify_all_criteria() -> None:
    spec = SpecDriven(expected_criteria=("AC1",))

    incomplete = SpecCoverageReport(
        criteria=(SpecCriterionStatus(criterion="AC1", satisfied=False, evidence="todo"),)
    )
    assert spec.judge(_artifact("out"), Evidence([_artifact(incomplete)])).judgement == "failed"

    complete = SpecCoverageReport(
        criteria=(SpecCriterionStatus(criterion="AC1", satisfied=True, evidence="pytest passed"),)
    )
    assert spec.judge(_artifact("out"), Evidence([_artifact(complete)])).judgement == "passed"

    # Also verify SpecDriven attaches cleanly to a Pydantic AI Agent with its toolset.
    agent = Agent(TestModel(call_tools=[]), name="spec-check", capabilities=[spec])
    assert agent.name == "spec-check"
