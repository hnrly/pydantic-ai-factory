"""Tests for Milestone 0.8.0 evals: Git-SHA replay benchmarks, Pareto ModelPolicy, and Scorers."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from pydantic_ai.models.test import TestModel
from pydantic_evals.evaluators import EvaluationReason, Evaluator, EvaluatorContext
from pydantic_evals.online import OnlineEvaluator
from pydantic_evals.online_capability import OnlineEvaluation

from pydantic_ai_factory import Factory, MemoryStore, StationContext, station
from pydantic_ai_factory_evals import (
    ModelPoint,
    ModelPolicy,
    NoEligibleModelError,
    ProductionScorer,
    ReplayArm,
    ReplayArmOutput,
    ReplayError,
    ReplayTask,
    ReplayVerification,
    RepoRef,
    Scorer,
    ScoreRecord,
    detect_trend_alerts,
    materialize_repo_ref,
    pareto_front,
    run_replay_matrix,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_sample_repo(path: Path) -> tuple[str, str]:
    """Create a real local Git repo with two commits and return (sha_v1, sha_v2)."""
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test Author")

    (path / "app.py").write_text("def add(a: int, b: int) -> int:\n    return a - b\n")
    (path / "tests").mkdir()
    (path / "tests" / "hidden_test.py").write_text("SECRET_ASSERTION = True\n")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "initial buggy implementation")
    sha_v1 = _git(path, "rev-parse", "HEAD")

    (path / "app.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n")
    _git(path, "add", "app.py")
    _git(path, "commit", "-m", "fix addition bug")
    sha_v2 = _git(path, "rev-parse", "HEAD")
    return sha_v1, sha_v2


def test_repo_ref_requires_exact_40_char_lowercase_hex_sha() -> None:
    valid = RepoRef(name="repo", repo="/tmp/repo", commit_sha="a" * 40)
    assert valid.commit_sha == "a" * 40

    with pytest.raises(ValidationError):
        RepoRef(name="repo", repo="/tmp/repo", commit_sha="abc1234")

    with pytest.raises(ValidationError):
        RepoRef(name="repo", repo="/tmp/repo", commit_sha="A" * 40)


def test_materialize_repo_ref_pins_sha_strips_git_and_hidden_paths(tmp_path: Path) -> None:
    source = tmp_path / "src-repo"
    sha_v1, _sha_v2 = _init_sample_repo(source)

    dest = tmp_path / "workspace"
    checkout = materialize_repo_ref(
        RepoRef(name="service", repo=str(source), commit_sha=sha_v1),
        dest,
        hidden_paths=("tests/hidden_test.py",),
    )

    assert checkout == dest / "service"
    assert "return a - b" in (checkout / "app.py").read_text()
    assert not (checkout / ".git").exists()
    assert not (checkout / "tests" / "hidden_test.py").exists()


def test_materialize_repo_ref_rejects_escaping_hidden_path(tmp_path: Path) -> None:
    source = tmp_path / "src-repo"
    sha_v1, _ = _init_sample_repo(source)

    with pytest.raises(ReplayError, match="escapes workspace root"):
        materialize_repo_ref(
            RepoRef(name="service", repo=str(source), commit_sha=sha_v1),
            tmp_path / "workspace",
            hidden_paths=("../outside.txt",),
        )


@pytest.mark.anyio
async def test_run_replay_matrix_executes_arms_via_pydantic_evals_and_builds_pareto(
    tmp_path: Path,
) -> None:
    source = tmp_path / "src-repo"
    sha_v1, _ = _init_sample_repo(source)

    def _verify(workspace: Path, delivery: Any) -> ReplayVerification:
        app_text = (workspace / "service" / "app.py").read_text()
        if "return a + b" in app_text:
            return ReplayVerification(passed=True, score=1.0, reason="add fixed")
        return ReplayVerification(passed=False, score=0.25, reason="still subtracts")

    task = ReplayTask(
        name="fix-add",
        prompt="Fix the bug in service/app.py so add(a, b) sums its arguments.",
        starting_repo_refs=(RepoRef(name="service", repo=str(source), commit_sha=sha_v1),),
        hidden_paths=("tests",),
        verify=_verify,
    )

    def _run_standard(_task: ReplayTask, workspace: Path) -> ReplayArmOutput:
        assert not (workspace / "service" / ".git").exists()
        assert not (workspace / "service" / "tests").exists()
        (workspace / "service" / "app.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a + b\n"
        )
        return ReplayArmOutput(delivery="patched", cost_usd=0.12)

    def _run_expensive(_task: ReplayTask, workspace: Path) -> ReplayArmOutput:
        (workspace / "service" / "app.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a + b\n"
        )
        return ReplayArmOutput(delivery="patched", cost_usd=0.60)

    def _run_baseline(_task: ReplayTask, _workspace: Path) -> ReplayArmOutput:
        return ReplayArmOutput(delivery="no-op", cost_usd=0.02)

    arms = (
        ReplayArm(
            name="standard-sonnet",
            model="anthropic:claude-sonnet-4-6",
            methodology="standard",
            run=_run_standard,
        ),
        ReplayArm(
            name="tdd-opus",
            model="anthropic:claude-opus-4-6",
            methodology="tdd-strict",
            run=_run_expensive,
        ),
        ReplayArm(
            name="minimal-haiku",
            model="anthropic:claude-haiku-4-5",
            methodology="none",
            run=_run_baseline,
        ),
    )

    report = await run_replay_matrix([task], arms)
    assert len(report.results) == 3
    assert report.for_arm("standard-sonnet")[0].passed is True
    assert report.for_arm("minimal-haiku")[0].passed is False

    points = report.model_points()
    assert len(points) == 3
    frontier = report.pareto()
    frontier_arms = {p.arm for p in frontier.frontier}
    assert "standard-sonnet" in frontier_arms
    assert "minimal-haiku" in frontier_arms
    table = frontier.to_markdown_table()
    assert "| standard-sonnet |" in table


def test_pareto_front_separates_non_dominated_and_dominated_points() -> None:
    points = (
        ModelPoint(
            arm="a-best-quality",
            model="m-opus",
            quality=0.95,
            cost_usd=0.50,
            latency_seconds=12.0,
        ),
        ModelPoint(
            arm="b-balanced",
            model="m-sonnet",
            quality=0.88,
            cost_usd=0.15,
            latency_seconds=5.0,
        ),
        ModelPoint(
            arm="c-cheap-fast",
            model="m-haiku",
            quality=0.70,
            cost_usd=0.03,
            latency_seconds=1.5,
        ),
        ModelPoint(
            arm="d-dominated",
            model="m-slow-bad",
            quality=0.80,
            cost_usd=0.25,
            latency_seconds=8.0,
        ),
    )

    result = pareto_front(points)
    assert [p.arm for p in result.frontier] == ["a-best-quality", "b-balanced", "c-cheap-fast"]
    assert [p.arm for p in result.dominated] == ["d-dominated"]


def test_model_policy_selects_by_preference_and_constraints() -> None:
    points = (
        ModelPoint(arm="opus", model="m-opus", quality=0.96, cost_usd=0.60, latency_seconds=14.0),
        ModelPoint(
            arm="sonnet", model="m-sonnet", quality=0.90, cost_usd=0.15, latency_seconds=4.5
        ),
        ModelPoint(arm="haiku", model="m-haiku", quality=0.72, cost_usd=0.02, latency_seconds=1.0),
    )
    policy = ModelPolicy.from_points(points)

    assert policy.select(preference="quality").arm == "opus"
    assert policy.select(preference="cost").arm == "haiku"
    assert policy.select(preference="latency").arm == "haiku"
    assert policy.select(preference="balanced").arm == "sonnet"
    assert policy.select(preference="quality", max_cost_usd=0.20).arm == "sonnet"

    with pytest.raises(NoEligibleModelError):
        policy.select(min_quality=0.99)


@dataclass
class _LengthScoreEvaluator(Evaluator[Any, Any, Any]):
    min_chars: int = 10

    def evaluate(self, ctx: EvaluatorContext[Any, Any, Any]) -> dict[str, Any]:
        text = str(ctx.output or "")
        ratio = min(1.0, len(text) / float(self.min_chars))
        return {
            "length_score": ratio,
            "length_pass": EvaluationReason(
                value=len(text) >= self.min_chars,
                reason=f"length={len(text)}",
            ),
        }


@pytest.mark.anyio
async def test_production_scorer_samples_runs_and_detects_trend_alerts() -> None:
    @station
    async def draft(ctx: StationContext, mission: str) -> str:
        return mission

    factory = Factory(name="notes", stations=(draft,))
    store = MemoryStore()

    good_runs = [
        await factory.run(f"Detailed note number {i} with context", store=store) for i in range(4)
    ]
    bad_runs = [await factory.run(f"s{i}", store=store) for i in range(4)]

    scorer = Scorer(
        name="detail-length",
        evaluator=_LengthScoreEvaluator(min_chars=20),
        sampling_rate=1.0,
        scorer_model="heuristic:length",
    )
    prod = ProductionScorer(
        scorers=(scorer,),
        seed=42,
        drop_threshold=0.25,
        min_window=3,
    )

    report = await prod.score_runs([*good_runs, *bad_runs])
    assert report.runs_considered == 8
    assert report.runs_sampled == 8
    assert len(report.records) == 8
    assert len(report.alerts) == 1
    alert = report.alerts[0]
    assert alert.scorer == "detail-length"
    assert alert.baseline_mean == pytest.approx(1.0)
    assert alert.recent_mean < 0.25
    assert "dropped by" in alert.message


def test_production_scorer_deterministic_sampling_and_online_capability() -> None:
    scorer = Scorer.from_rubric(
        "readiness",
        "The output is clear and complete.",
        scorer_model=TestModel(),
        sampling_rate=0.5,
    )
    prod = ProductionScorer(scorers=(scorer,), seed=7)

    first = [prod.should_sample(scorer, f"run-{i}") for i in range(20)]
    second = [prod.should_sample(scorer, f"run-{i}") for i in range(20)]
    assert first == second
    assert any(first) and not all(first)

    online_eval = scorer.to_online_evaluator()
    assert isinstance(online_eval, OnlineEvaluator)
    assert online_eval.sample_rate == 0.5

    capability = prod.as_online_capability(id="prod-scorer-cap")
    assert isinstance(capability, OnlineEvaluation)
    assert capability.id == "prod-scorer-cap"


def test_detect_trend_alerts_ignores_short_or_stable_series() -> None:
    stable = [ScoreRecord(scorer="s", run_id=f"r-{i}", factory="f", score=0.9) for i in range(6)]
    assert detect_trend_alerts(stable, drop_threshold=0.10, min_window=3) == ()
    assert detect_trend_alerts(stable[:4], drop_threshold=0.10, min_window=3) == ()


@pytest.mark.anyio
async def test_replay_matrix_records_failed_tasks_instead_of_dropping_them(
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "repo"
    sha_v1, _ = _init_sample_repo(repo_dir)
    ref = RepoRef(name="app", repo=str(repo_dir), commit_sha=sha_v1)

    task_ok = ReplayTask(
        name="ok-task",
        prompt="Succeed.",
        starting_repo_refs=(ref,),
        verify=lambda _ws, _delivery: ReplayVerification(passed=True, score=1.0),
    )
    task_boom = ReplayTask(
        name="boom-task",
        prompt="Raise inside arm.",
        starting_repo_refs=(ref,),
        verify=lambda _ws, _delivery: ReplayVerification(passed=True, score=1.0),
    )

    def flaky_arm(task: ReplayTask, _ws: Path) -> ReplayArmOutput:
        if task.name == "boom-task":
            raise RuntimeError("arm crashed")
        return ReplayArmOutput(delivery="ok", cost_usd=0.05)

    report = await run_replay_matrix(
        tasks=(task_ok, task_boom),
        arms=(ReplayArm(name="flaky", model="test:flaky", run=flaky_arm),),
    )
    assert len(report.results) == 2
    by_task = {r.task: r for r in report.results}
    assert by_task["ok-task"].passed is True
    assert by_task["boom-task"].passed is False
    assert by_task["boom-task"].score == 0.0
    assert "arm crashed" in by_task["boom-task"].reason
    point = report.model_points()[0]
    assert point.samples == 2
    assert point.quality == pytest.approx(0.5)
    assert point.pass_rate == pytest.approx(0.5)


def test_repo_ref_rejects_dot_and_nested_names_and_preserves_workspace_on_failure(
    tmp_path: Path,
) -> None:
    for bad in (".", "..", "a/b", "/abs"):
        with pytest.raises(ValidationError):
            RepoRef(name=bad, repo="/tmp/repo", commit_sha="a" * 40)

    repo_dir = tmp_path / "repo"
    _init_sample_repo(repo_dir)
    workspace = tmp_path / "workspace"
    existing = workspace / "app"
    existing.mkdir(parents=True)
    sentinel = existing / "keep.txt"
    sentinel.write_text("do not delete")

    bad_ref = RepoRef(name="app", repo=str(repo_dir), commit_sha="0" * 40)
    with pytest.raises(ReplayError):
        materialize_repo_ref(bad_ref, workspace)
    assert sentinel.read_text() == "do not delete"


@pytest.mark.anyio
async def test_replay_matrix_rejects_duplicate_arm_names_and_model_points_separates_models(
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "repo"
    sha_v1, _ = _init_sample_repo(repo_dir)
    task = ReplayTask(
        name="t1",
        prompt="Run.",
        starting_repo_refs=(RepoRef(name="app", repo=str(repo_dir), commit_sha=sha_v1),),
        verify=lambda _ws, _d: True,
    )
    dup_arms = (
        ReplayArm(name="same", model="test:a", run=lambda _t, _w: "a"),
        ReplayArm(name="same", model="test:b", run=lambda _t, _w: "b"),
    )
    with pytest.raises(ValueError, match="duplicate ReplayArm name"):
        await run_replay_matrix(tasks=(task,), arms=dup_arms)

    from pydantic_ai_factory_evals import ReplayMatrixReport, ReplayRunResult

    manual = ReplayMatrixReport(
        results=(
            ReplayRunResult(arm="same", model="test:a", task="t1", passed=True, score=1.0),
            ReplayRunResult(arm="same", model="test:b", task="t1", passed=False, score=0.0),
        )
    )
    points = manual.model_points()
    assert len(points) == 2
    assert {p.model for p in points} == {"test:a", "test:b"}


def test_materialize_repo_ref_ignores_gitattributes_export_rules(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo"
    _init_sample_repo(repo_dir)
    (repo_dir / ".gitattributes").write_text("ignored.txt export-ignore\nsubst.txt export-subst\n")
    (repo_dir / "ignored.txt").write_text("still here")
    (repo_dir / "subst.txt").write_text("literal $Format:%H$")
    _git(repo_dir, "add", ".gitattributes", "ignored.txt", "subst.txt")
    _git(repo_dir, "commit", "-m", "add export attributes")
    sha = _git(repo_dir, "rev-parse", "HEAD")

    checked_out = materialize_repo_ref(
        RepoRef(name="app", repo=str(repo_dir), commit_sha=sha),
        tmp_path / "ws",
    )
    assert (checked_out / "ignored.txt").read_text() == "still here"
    assert (checked_out / "subst.txt").read_text() == "literal $Format:%H$"
    assert not (checked_out / ".git").exists()


def test_remove_hidden_paths_unlinks_symlink_without_deleting_visible_target(
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "repo"
    _init_sample_repo(repo_dir)
    link_path = repo_dir / "tests" / "hidden_link.py"
    link_path.symlink_to("../app.py")
    _git(repo_dir, "add", "tests/hidden_link.py")
    _git(repo_dir, "commit", "-m", "add symlink in tests")
    sha = _git(repo_dir, "rev-parse", "HEAD")

    checked_out = materialize_repo_ref(
        RepoRef(name="app", repo=str(repo_dir), commit_sha=sha),
        tmp_path / "ws",
        hidden_paths=("tests/hidden_link.py",),
    )
    assert not (checked_out / "tests" / "hidden_link.py").exists()
    assert not (checked_out / "tests" / "hidden_link.py").is_symlink()
    assert (checked_out / "app.py").exists()


def test_materialize_repo_ref_refuses_symlink_checkout_target(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo"
    sha_v1, _ = _init_sample_repo(repo_dir)
    workspace = tmp_path / "ws"
    sibling = workspace / "sibling"
    sibling.mkdir(parents=True)
    sentinel = sibling / "important.txt"
    sentinel.write_text("keep me")
    (workspace / "app").symlink_to(sibling)

    with pytest.raises(ReplayError, match="symlink"):
        materialize_repo_ref(
            RepoRef(name="app", repo=str(repo_dir), commit_sha=sha_v1),
            workspace,
        )
    assert sentinel.read_text() == "keep me"


def test_materialize_repo_ref_works_for_bare_mirrors_and_monorepo_subdirectories(
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "repo"
    sha_v1, _ = _init_sample_repo(repo_dir)

    bare_dir = tmp_path / "mirror.git"
    subprocess.run(
        ["git", "clone", "--bare", str(repo_dir), str(bare_dir)],
        capture_output=True,
        check=True,
    )
    from_bare = materialize_repo_ref(
        RepoRef(name="app", repo=str(bare_dir), commit_sha=sha_v1),
        tmp_path / "ws-bare",
    )
    assert (from_bare / "app.py").exists()
    assert not (from_bare / ".git").exists()

    sub_dir = repo_dir / "packages" / "sub"
    sub_dir.mkdir(parents=True)
    (sub_dir / "mod.py").write_text("VALUE = 42\n")
    _git(repo_dir, "add", "packages/sub/mod.py")
    _git(repo_dir, "commit", "-m", "add monorepo subpackage")
    sha_sub = _git(repo_dir, "rev-parse", "HEAD")

    from_sub = materialize_repo_ref(
        RepoRef(name="sub", repo=str(sub_dir), commit_sha=sha_sub),
        tmp_path / "ws-sub",
    )
    assert (from_sub / "mod.py").read_text() == "VALUE = 42\n"
    assert not (from_sub / "packages").exists()


@pytest.mark.anyio
async def test_replay_matrix_preserves_cost_and_latency_when_verifier_raises(
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "repo"
    sha_v1, _ = _init_sample_repo(repo_dir)
    ref = RepoRef(name="app", repo=str(repo_dir), commit_sha=sha_v1)

    def crashing_verifier(_ws: Path, _delivery: Any) -> ReplayVerification:
        raise RuntimeError("verifier exploded")

    task = ReplayTask(
        name="verify-boom",
        prompt="Run paid arm.",
        starting_repo_refs=(ref,),
        verify=crashing_verifier,
    )
    arm = ReplayArm(
        name="paid-arm",
        model="test:paid",
        run=lambda _t, _w: ReplayArmOutput(delivery="patch", cost_usd=0.50),
    )
    report = await run_replay_matrix(tasks=(task,), arms=(arm,))
    assert len(report.results) == 1
    res = report.results[0]
    assert res.passed is False
    assert res.score == 0.0
    assert res.cost_usd == pytest.approx(0.50)
    assert res.latency_seconds >= 0.0
    assert "verifier exploded" in res.reason
    assert report.model_points()[0].cost_usd == pytest.approx(0.50)
