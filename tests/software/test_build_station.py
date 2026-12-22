"""Build station and BuildBundle tests."""

from __future__ import annotations

import json
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai_harness.coder import Coder
from pydantic_ai_harness.permissions import Permissions

from pydantic_ai_factory import Artifact, Evidence, FactoryDefinitionError, MemoryStore, Producer
from pydantic_ai_factory_software import (
    Alternative,
    BuildBundle,
    BuildSummary,
    Change,
    Check,
    CheckResult,
    Decision,
    Design,
    DockerWorkspace,
    GitWorktreeWorkspace,
    Journey,
    SoftwareFactory,
    Step,
    ValidationReport,
    WorkspaceSnapshot,
    build_is_valid,
    build_station,
    design_station,
    make_build_gate,
    offline_model,
    render_build_markdown,
)


def _sample_design() -> Design:
    return Design(
        title="Greeting update",
        summary="Update greet() in app.py to return 'hello world'.",
        behaviour=["Calling greet() returns 'hello world'."],
        journeys=[
            Journey(
                title="Caller greets",
                given="app.py exists",
                when="caller calls greet()",
                then="it returns 'hello world'",
            )
        ],
        acceptance_criteria=["greet() returns 'hello world'."],
        decisions=[
            Decision(
                topic="Return value", choice="hello world", reason="Requested", source="request"
            )
        ],
        alternatives=[Alternative(title="Keep hi", rejected_because="Does not satisfy goal.")],
        changes=[Change(path="app.py", action="modify", what="Return 'hello world'.")],
        steps=[Step(title="Update app.py", done_when="greet() returns 'hello world'.")],
        verification=[
            Check(kind="unit", check="Call greet() and assert 'hello world'.", proves=[1])
        ],
    )


def _artifact(bundle: BuildBundle) -> Artifact[BuildBundle]:
    return Artifact.create(bundle, produced_by=Producer(station="build", run_id="test-run"))


def _init_git_repo(path: Path) -> str:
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
    (path / "app.py").write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "initial commit"],
        cwd=str(path),
        check=True,
        capture_output=True,
    )
    return subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(path),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _write_and_finish_model(file_path: str, content: str) -> FunctionModel:
    """Scripted model that calls Coder's ``write_file`` tool, then returns ``BuildSummary``."""

    def _next_call(messages: list[ModelMessage], info: AgentInfo) -> tuple[str, str]:
        has_tool_return = any(
            getattr(part, "part_kind", None) == "tool-return"
            for msg in messages
            for part in msg.parts
        )
        if not has_tool_return:
            return ("write_file", json.dumps({"path": file_path, "content": content}))
        final_tool = info.output_tools[0].name if info.output_tools else "final_result"
        summary = BuildSummary(summary=f"Updated {file_path}", notes=("Verified locally",))
        return (final_tool, summary.model_dump_json())

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        tool_name, args = _next_call(messages, info)
        return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=args)])

    async def stream_respond(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[DeltaToolCalls]:
        tool_name, args = _next_call(messages, info)
        yield {0: DeltaToolCall(name=tool_name, json_args=args)}

    return FunctionModel(respond, stream_function=stream_respond)


@pytest.mark.posix_only
def test_build_station_runs_coder_in_worktree_and_returns_immutable_build_bundle(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    head_sha = _init_git_repo(repo)

    model = _write_and_finish_model("app.py", "def greet() -> str:\n    return 'hello world'\n")
    store = MemoryStore()
    with GitWorktreeWorkspace(repo) as wt:
        station = build_station(model, workspace=wt)
        result = station.run_sync(_sample_design(), store=store)

    assert result.outcome == "passed"
    assert result.output_ref is not None
    bundle = store.get_sync(result.output_ref, BuildBundle).payload
    assert bundle.base_sha == head_sha
    assert bundle.changed_files == ("app.py",)
    assert "hello world" in bundle.git_patch
    assert bundle.summary == "Updated app.py"
    assert bundle.notes == ("Verified locally",)
    # Main checkout was never touched.
    assert (repo / "app.py").read_text(encoding="utf-8") == (
        "def greet() -> str:\n    return 'hi'\n"
    )
    rendered = render_build_markdown(bundle)
    assert head_sha in rendered
    assert "`app.py`" in rendered


def test_build_is_valid_rejects_empty_diff_forbidden_paths_and_failed_checks() -> None:
    empty = BuildBundle(base_sha="abc123", git_patch="", changed_files=())
    verdict = build_is_valid.evaluate(_artifact(empty), Evidence())
    assert verdict.judgement == "failed"
    assert any("empty diff" in r for r in verdict.reasons)

    secret = BuildBundle(
        base_sha="abc123",
        git_patch="diff --git a/.env b/.env\n+SECRET=1\n",
        changed_files=(".env",),
    )
    verdict_secret = build_is_valid.evaluate(_artifact(secret), Evidence())
    assert verdict_secret.judgement == "failed"
    assert any("forbidden path" in r for r in verdict_secret.reasons)

    failing_report = ValidationReport(
        checks=(
            CheckResult(
                name="pytest",
                command="pytest -q",
                exit_code=1,
                passed=False,
                output="FAILED tests/test_app.py::test_greet",
            ),
        ),
        attempts=2,
    )
    failed_checks = BuildBundle(
        base_sha="abc123",
        git_patch="diff --git a/app.py b/app.py\n+x = 1\n",
        changed_files=("app.py",),
        validation=failing_report,
    )
    verdict_checks = build_is_valid.evaluate(_artifact(failed_checks), Evidence())
    assert verdict_checks.judgement == "failed"
    assert any("pytest" in r for r in verdict_checks.reasons)

    custom_gate = make_build_gate(forbidden_paths=("infra/**",))
    infra = BuildBundle(
        base_sha="abc123",
        git_patch="diff --git a/infra/main.tf b/infra/main.tf\n+# edit\n",
        changed_files=("infra/main.tf",),
    )
    assert custom_gate.evaluate(_artifact(infra), Evidence()).judgement == "failed"


def test_build_station_validates_arguments_and_composes_with_docker_workspace() -> None:
    with pytest.raises(FactoryDefinitionError, match="model"):
        build_station("", workspace=DockerWorkspace(image="python:3.13-slim"))

    with pytest.raises(FactoryDefinitionError, match="not a workspace"):
        build_station(TestModel(), workspace=object())  # type: ignore[arg-type]

    station = build_station(
        TestModel(),
        workspace=DockerWorkspace(image="python:3.13-slim"),
        coder=Coder(sub_agents=False),
        permissions=Permissions("auto"),
        capture_snapshot=lambda _ws: WorkspaceSnapshot(
            base_sha="deadbeef",
            git_patch="diff --git a/a.py b/a.py\n+pass\n",
            changed_files=("a.py",),
            workspace_snapshot_ref="docker:snap-1",
        ),
    )
    assert station.name == "build"
    assert len(station.agents) == 1
    assert station.agents[0].name == "builder"


@pytest.mark.posix_only
def test_software_factory_wires_design_to_build_end_to_end(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    head_sha = _init_git_repo(repo)

    design_model = offline_model()
    build_model = _write_and_finish_model("app.py", "def greet() -> str:\n    return 'built'\n")

    store = MemoryStore()
    with GitWorktreeWorkspace(repo) as wt:
        factory = SoftwareFactory(
            design_model,
            design=design_station(design_model, method=None),
            build=build_station(build_model, workspace=wt),
        )
        run = factory.run_sync("Add a greeting function.", store=store)
        assert run.outcome == "waiting"
        completed = factory.resume_sync(run.approve(by="reviewer"), store=store)

    assert completed.outcome == "passed"
    assert completed.output_ref is not None
    build_step = next(step for step in completed.steps if step.station == "build")
    assert build_step.output_ref is not None
    bundle = store.get_sync(build_step.output_ref, BuildBundle).payload
    assert bundle.base_sha == head_sha
    assert bundle.changed_files == ("app.py",)
    assert "built" in bundle.git_patch
