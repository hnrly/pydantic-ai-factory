"""Tests for quality_station: parallel clean-room tests, review, holdout, and Green Lane."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pydantic_ai_factory import (
    Factory,
    FactoryDefinitionError,
    MemoryStore,
    Rework,
    StationContext,
    station,
)
from pydantic_ai_factory_software import (
    BuildBundle,
    CheckResult,
    QualityReport,
    RiskPolicy,
    SoftwareFactory,
    ValidationReport,
    quality_station,
    render_quality_markdown,
)
from pydantic_ai_factory_software.methodologies import (
    CompartmentalizedReview,
    HoldoutScenario,
    HoldoutScenarioOutcome,
)


def _stage_output_response(findings: list[dict[str, Any]], info: AgentInfo) -> ModelResponse:
    assert info.output_tools
    tool = info.output_tools[0]
    return ModelResponse(
        parts=[ToolCallPart(tool_name=tool.name, args=json.dumps({"findings": findings}))]
    )


def _sample_bundle(
    *,
    changed_files: tuple[str, ...] = ("src/app.py",),
    git_patch: str = "diff --git a/src/app.py b/src/app.py\n+def ok(): return True\n",
    base_sha: str = "abc123",
) -> BuildBundle:
    return BuildBundle(
        base_sha=base_sha,
        git_patch=git_patch,
        changed_files=changed_files,
        summary="Implement feature.",
    )


def _init_git_repo(repo: Path) -> str:
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Test User"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "core.autocrlf", "false"],
        check=True,
        capture_output=True,
    )
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8", newline="\n")
    subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "init"],
        check=True,
        capture_output=True,
    )
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_quality_station_runs_clean_room_review_and_holdout_in_parallel_and_green_lanes() -> None:
    events: list[str] = []

    async def clean_room(_bundle: BuildBundle) -> ValidationReport:
        events.append("clean_room_start")
        await asyncio.sleep(0.01)
        events.append("clean_room_end")
        return ValidationReport(
            checks=(CheckResult(name="pytest", command="pytest", exit_code=0, passed=True),)
        )

    def review_fn(_msgs: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        events.append("review")
        return _stage_output_response([], info)

    async def holdout_check(bundle: Any, _ctx: Any) -> HoldoutScenarioOutcome:
        events.append("holdout")
        return HoldoutScenarioOutcome(passed="def ok" in bundle.git_patch)

    quality = quality_station(
        FunctionModel(review_fn),
        clean_room_runner=clean_room,
        holdout=(HoldoutScenario(name="patch_contains_ok", check=holdout_check),),
    )

    store = MemoryStore()
    result = quality.run_sync(_sample_bundle(), store=store)
    assert result.outcome == "passed"
    assert result.output_ref is not None
    report = store.get_sync(result.output_ref, QualityReport).payload
    assert report.all_passed
    assert report.green_lane is True
    assert report.risk_score == 0.0
    assert report.review is not None and len(report.review.stages) == 3
    assert report.holdout is not None and report.holdout.all_passed
    assert "clean_room_start" in events and "review" in events and "holdout" in events

    md = render_quality_markdown(report)
    assert "Green Lane" in md
    assert "pytest" in md


def test_quality_station_pauses_at_checkpoint_for_high_risk_changes() -> None:
    high_risk_bundle = _sample_bundle(
        changed_files=("src/auth/tokens.py",),
        git_patch="diff --git a/src/auth/tokens.py b/src/auth/tokens.py\n+TOKEN_TTL = 60\n",
    )
    quality = quality_station(
        review=False,
        clean_room_runner=lambda _b: ValidationReport(
            checks=(CheckResult(name="pytest", command="pytest", exit_code=0, passed=True),)
        ),
        risk_policy=RiskPolicy(),
    )

    @station
    async def produce(_ctx: StationContext, _mission: str) -> BuildBundle:
        return high_risk_bundle

    factory = Factory("demo", [produce, quality])
    store = MemoryStore()
    run = factory.run_sync("Update auth TTL.", store=store)
    assert run.outcome == "waiting"
    assert run.waiting is not None
    assert run.waiting.kind == "approval"

    resumed = factory.resume_sync(run.approve(by="luke"), store=store)
    assert resumed.outcome == "passed"
    assert isinstance(resumed.output, QualityReport)
    report = resumed.output
    assert report.green_lane is False
    assert report.risk_score >= 0.5
    assert any("high-risk" in r for r in report.risk_reasons)


def test_quality_station_applies_patch_in_clean_room_git_worktree(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo)
    patch = (
        "diff --git a/app.py b/app.py\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1 +1 @@\n"
        "-VALUE = 1\n"
        "+VALUE = 42\n"
    )
    bundle = _sample_bundle(base_sha=base_sha, git_patch=patch, changed_files=("app.py",))

    quality = quality_station(
        review=False,
        repo_path=repo,
        checks=(
            (
                "verify_value",
                f'"{sys.executable}" -c "import app; assert app.VALUE == 42"',
            ),
        ),
    )
    store = MemoryStore()
    result = quality.run_sync(bundle, store=store)
    assert result.outcome == "passed", repr(result)
    assert result.output_ref is not None
    report = store.get_sync(result.output_ref, QualityReport).payload
    assert report.clean_room.all_passed
    # Clean-room runner must leave the original repo untouched.
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_quality_station_changed_lines_only_filters_untouched_files() -> None:
    def review_fn(_msgs: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return _stage_output_response(
            [
                {
                    "severity": "critical",
                    "category": "legacy",
                    "location": "src/untouched.py:12",
                    "message": "Pre-existing issue outside this PR.",
                }
            ],
            info,
        )

    quality = quality_station(
        FunctionModel(review_fn),
        changed_lines_only=True,
        review=CompartmentalizedReview(model=FunctionModel(review_fn)),
    )
    store = MemoryStore()
    result = quality.run_sync(_sample_bundle(changed_files=("src/app.py",)), store=store)
    assert result.outcome == "passed"
    assert result.output_ref is not None
    report = store.get_sync(result.output_ref, QualityReport).payload
    assert report.review is not None
    assert report.review.filtered_out_count == 3
    assert report.review.findings == ()


def test_quality_station_failure_reworks_back_to_build_with_bounded_limit() -> None:
    build_attempts = 0

    @station
    async def fake_build(_ctx: StationContext, _mission: str) -> BuildBundle:
        nonlocal build_attempts
        build_attempts += 1
        patch = (
            "diff --git a/src/app.py b/src/app.py\n+VALUE = 1\n"
            if build_attempts == 1
            else "diff --git a/src/app.py b/src/app.py\n+VALUE = 42\n"
        )
        return _sample_bundle(git_patch=patch)

    quality = quality_station(
        review=False,
        holdout=(
            HoldoutScenario(
                name="secret_value_42",
                check=lambda b, _ctx: "VALUE = 42" in b.git_patch,
            ),
        ),
    )

    factory = Factory(
        "build_and_quality",
        [fake_build, quality],
        rework=[Rework(quality, to=fake_build, limit=2, on_limit="escalate")],
    )
    run = factory.run_sync("Compute 42.", store=MemoryStore())
    assert run.outcome == "passed"
    assert build_attempts == 2


def test_software_factory_rejects_quality_without_build() -> None:
    quality = quality_station(review=False)
    with pytest.raises(FactoryDefinitionError, match="quality requires a build station"):
        SoftwareFactory("test", quality=quality)
