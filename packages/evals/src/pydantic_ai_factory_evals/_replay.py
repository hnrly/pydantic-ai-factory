"""Git-SHA replay benchmarks composed natively on ``pydantic-evals``.

A :class:`ReplayTask` pins one or more repositories to exact 40-character Git commit SHAs
(``starting_repo_refs``). Before an arm runs, :func:`materialize_repo_ref` extracts the
pinned tree with ``.git`` history stripped and ``hidden_paths`` removed so the system
under test cannot peek at merged PR tests or future commits.

:func:`run_replay_matrix` executes every :class:`ReplayArm` across every task via
``pydantic_evals.Dataset``, runs each task's hidden verifier on the resulting workspace
and delivery, and emits a :class:`ReplayMatrixReport` whose :meth:`model_points` feed
directly into :func:`~pydantic_ai_factory_evals.pareto_front` and
:class:`~pydantic_ai_factory_evals.ModelPolicy`.
"""

from __future__ import annotations

import inspect
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_ai.models import Model
from pydantic_evals import Case as EvalsCase
from pydantic_evals import Dataset
from pydantic_evals.evaluators import EvaluationReason, Evaluator, EvaluatorContext

from ._pareto import ModelPoint, ParetoFrontier, pareto_front


class _EvalRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")


class ReplayError(RuntimeError):
    """Raised when a Git-SHA replay workspace cannot be materialised or verified."""


class RepoRef(_EvalRecord):
    """A repository pinned to an exact 40-character hexadecimal Git commit SHA."""

    name: str = Field(min_length=1, description="Logical checkout folder name in the workspace.")
    repo: str = Field(min_length=1, description="Local path or Git URL of the source repository.")
    commit_sha: str = Field(description="Exact 40-character lowercase hexadecimal Git commit SHA.")

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        stripped = value.strip()
        if (
            not stripped
            or stripped != value
            or stripped in {".", ".."}
            or "/" in stripped
            or "\\" in stripped
            or Path(stripped).is_absolute()
        ):
            raise ValueError(
                f"RepoRef.name must be a single relative folder name (not '.' or '..'), "
                f"got {value!r}"
            )
        return value

    @field_validator("commit_sha")
    @classmethod
    def _validate_sha(cls, value: str) -> str:
        if not _SHA40_RE.match(value):
            raise ValueError(
                f"commit_sha must be an exact 40-character lowercase hex Git SHA, got {value!r}"
            )
        return value


class ReplayVerification(_EvalRecord):
    """Structured outcome returned by a :class:`ReplayTask` hidden verifier."""

    passed: bool = Field(description="True when the hidden verification suite passed.")
    score: float = Field(ge=0.0, le=1.0, description="Continuous quality score in [0.0, 1.0].")
    reason: str = Field(
        default="", description="Plain-code explanation of the verification result."
    )


ReplayVerifier = Callable[
    [Path, Any],
    bool | float | ReplayVerification | Awaitable[bool | float | ReplayVerification],
]
"""Plain-code verifier taking ``(workspace_root, delivery)`` after an arm finishes."""


class ReplayArmOutput(_EvalRecord):
    """Structured output returned by a :class:`ReplayArm` runner."""

    delivery: Any = Field(default=None, description="Delivered artifact, patch, or text.")
    cost_usd: float = Field(default=0.0, ge=0.0, description="Measured model spend in USD.")
    metadata: dict[str, Any] = Field(default_factory=dict, description="Extra arm telemetry.")


@dataclass(frozen=True, kw_only=True)
class ReplayTask:
    """One Git-SHA replay benchmark task with hidden verification."""

    name: str
    prompt: str
    starting_repo_refs: tuple[RepoRef, ...]
    verify: ReplayVerifier
    hidden_paths: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=lambda: {})

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("ReplayTask.name must be non-empty")
        if not self.starting_repo_refs:
            raise ValueError("ReplayTask.starting_repo_refs must contain at least one RepoRef")
        seen: set[str] = set()
        for ref in self.starting_repo_refs:
            if ref.name in seen:
                raise ValueError(f"duplicate RepoRef name {ref.name!r} in task {self.name!r}")
            seen.add(ref.name)


ReplayArmRunner = Callable[
    [ReplayTask, Path],
    ReplayArmOutput | Any | Awaitable[ReplayArmOutput | Any],
]
"""Callable that executes one arm on ``(task, workspace_root)``."""


@dataclass(frozen=True, kw_only=True)
class ReplayArm:
    """One system under test in a replay comparison matrix (model, harness, methodology)."""

    name: str
    model: Model | str
    run: ReplayArmRunner
    methodology: str = "none"

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("ReplayArm.name must be non-empty")

    @property
    def model_label(self) -> str:
        """Human-readable model identifier for reports and :class:`ModelPoint` records."""
        if isinstance(self.model, str):
            return self.model
        return self.model.model_id


class ReplayRunResult(_EvalRecord):
    """Recorded outcome of running one :class:`ReplayArm` on one :class:`ReplayTask`."""

    arm: str = Field(min_length=1)
    model: str = Field(min_length=1)
    methodology: str = Field(default="none")
    task: str = Field(min_length=1)
    passed: bool
    score: float = Field(ge=0.0, le=1.0)
    reason: str = Field(default="")
    cost_usd: float = Field(default=0.0, ge=0.0)
    latency_seconds: float = Field(default=0.0, ge=0.0)
    starting_repo_refs: tuple[RepoRef, ...] = ()
    metadata: dict[str, Any] = Field(default_factory=dict)


class ReplayMatrixReport(_EvalRecord):
    """Aggregated results of a replay benchmark matrix across arms and tasks."""

    results: tuple[ReplayRunResult, ...] = ()

    def for_arm(self, arm: str) -> tuple[ReplayRunResult, ...]:
        """Return every run result recorded for ``arm``."""
        return tuple(item for item in self.results if item.arm == arm)

    def model_points(self) -> tuple[ModelPoint, ...]:
        """Aggregate per-(arm, model, methodology) mean quality, cost, latency, and pass rate."""
        grouped: dict[tuple[str, str, str], list[ReplayRunResult]] = {}
        for item in self.results:
            key = (item.arm, item.model, item.methodology)
            grouped.setdefault(key, []).append(item)

        points: list[ModelPoint] = []
        for (arm_name, model_name, methodology), items in grouped.items():
            n = len(items)
            points.append(
                ModelPoint(
                    arm=arm_name,
                    model=model_name,
                    methodology=methodology,
                    quality=sum(r.score for r in items) / n,
                    pass_rate=sum(1.0 for r in items if r.passed) / n,
                    cost_usd=sum(r.cost_usd for r in items) / n,
                    latency_seconds=sum(r.latency_seconds for r in items) / n,
                    samples=n,
                )
            )
        return tuple(points)

    def pareto(self) -> ParetoFrontier:
        """Compute the Pareto frontier across all arms in this matrix."""
        return pareto_front(self.model_points())


def _remove_hidden_paths(root: Path, hidden_paths: Sequence[str]) -> None:
    resolved_root = root.resolve()
    for rel in hidden_paths:
        cleaned = rel.strip().lstrip("/")
        if not cleaned:
            continue
        rel_path = Path(cleaned)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            raise ReplayError(f"hidden_path {rel!r} escapes workspace root")

        # Validate intermediate parent containment without resolving a final symlink.
        raw_target = resolved_root / rel_path
        parent_resolved = raw_target.parent.resolve()
        try:
            parent_resolved.relative_to(resolved_root)
        except ValueError as exc:
            raise ReplayError(f"hidden_path {rel!r} escapes workspace root") from exc

        candidate = parent_resolved / raw_target.name
        if candidate == resolved_root:
            raise ReplayError(f"hidden_path {rel!r} cannot target the workspace root")
        if candidate.is_symlink():
            candidate.unlink()
        elif candidate.is_dir():
            shutil.rmtree(candidate)
        elif candidate.exists():
            candidate.unlink()


def _extract_git_tree(repo_dir: Path, commit_sha: str, dest: Path) -> None:
    """Extract the exact tracked tree of ``commit_sha`` without ``.git`` or archive rules.

    Uses ``git --git-dir=... --work-tree=... read-tree`` + ``checkout-index`` with a temporary
    ``GIT_INDEX_FILE`` so bare mirrors, monorepo subdirectories, and ``.gitattributes``
    ``export-ignore``/``export-subst`` rules are all handled accurately.
    """
    git_dir_proc = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "--git-dir"],
        capture_output=True,
        check=False,
    )
    if git_dir_proc.returncode != 0:
        stderr = git_dir_proc.stderr.decode("utf-8", errors="replace").strip()
        raise ReplayError(f"not a git repository: {repo_dir}: {stderr}")
    raw_git_dir = Path(git_dir_proc.stdout.decode("utf-8", errors="replace").strip())
    git_dir = raw_git_dir if raw_git_dir.is_absolute() else (repo_dir / raw_git_dir).resolve()

    prefix_proc = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "--show-prefix"],
        capture_output=True,
        check=False,
    )
    sub_prefix = (
        prefix_proc.stdout.decode("utf-8", errors="replace").strip().rstrip("/")
        if prefix_proc.returncode == 0
        else ""
    )
    if sub_prefix:
        raise ReplayError(
            f"RepoRef.repo must point to a repository root or bare mirror, "
            f"not subdirectory {sub_prefix!r} inside {repo_dir}"
        )

    dest.mkdir(parents=True, exist_ok=True)
    resolved_dest = dest.resolve()
    with tempfile.TemporaryDirectory(prefix="paf-replay-index-") as idx_dir:
        index_file = Path(idx_dir) / "index"
        env = {**os.environ, "GIT_INDEX_FILE": str(index_file)}
        base_cmd = ["git", f"--git-dir={git_dir}", f"--work-tree={resolved_dest}"]
        read_proc = subprocess.run(
            [*base_cmd, "read-tree", commit_sha],
            capture_output=True,
            check=False,
            env=env,
        )
        if read_proc.returncode != 0:
            stderr = read_proc.stderr.decode("utf-8", errors="replace").strip()
            raise ReplayError(f"git read-tree failed for {repo_dir}@{commit_sha}: {stderr}")

        checkout_proc = subprocess.run(
            [*base_cmd, "checkout-index", "-a", "-f"],
            capture_output=True,
            check=False,
            env=env,
        )
        if checkout_proc.returncode != 0:
            stderr = checkout_proc.stderr.decode("utf-8", errors="replace").strip()
            raise ReplayError(f"git checkout-index failed for {repo_dir}@{commit_sha}: {stderr}")


def materialize_repo_ref(
    ref: RepoRef,
    dest: Path,
    *,
    hidden_paths: Sequence[str] = (),
) -> Path:
    """Materialise ``ref`` at its exact ``commit_sha`` with ``.git`` history stripped.

    Any ``hidden_paths`` (such as merged PR tests or ground-truth files) are removed
    before the workspace is handed to an arm.
    """
    dest.mkdir(parents=True, exist_ok=True)
    resolved_dest = dest.resolve()
    target = resolved_dest / ref.name
    if target == resolved_dest or target.parent != resolved_dest:
        raise ReplayError(f"RepoRef.name {ref.name!r} must resolve to a direct child of {dest}")
    if target.is_symlink():
        raise ReplayError(f"checkout target {target} is a symlink; refusing to overwrite")

    with tempfile.TemporaryDirectory(prefix=".paf-replay-stage-", dir=resolved_dest) as stage_dir:
        staged = Path(stage_dir) / ref.name
        local_repo = Path(ref.repo)
        if local_repo.exists():
            _extract_git_tree(local_repo, ref.commit_sha, staged)
        else:
            with tempfile.TemporaryDirectory(prefix="paf-replay-clone-") as tmp_dir:
                clone_dir = Path(tmp_dir) / "repo"
                proc = subprocess.run(
                    ["git", "clone", "--no-checkout", ref.repo, str(clone_dir)],
                    capture_output=True,
                    check=False,
                )
                if proc.returncode != 0:
                    stderr = proc.stderr.decode("utf-8", errors="replace").strip()
                    raise ReplayError(f"git clone failed for {ref.repo}: {stderr}")
                _extract_git_tree(clone_dir, ref.commit_sha, staged)

        git_dir = staged / ".git"
        if git_dir.exists():
            shutil.rmtree(git_dir)
        _remove_hidden_paths(staged, hidden_paths)

        if target.exists():
            shutil.rmtree(target)
        shutil.move(str(staged), str(target))
    return target


def _normalise_verification(raw: bool | float | ReplayVerification) -> ReplayVerification:
    if isinstance(raw, ReplayVerification):
        return raw
    if isinstance(raw, bool):
        return ReplayVerification(passed=raw, score=1.0 if raw else 0.0)
    score = max(0.0, min(1.0, float(raw)))
    return ReplayVerification(passed=score >= 1.0, score=score)


@dataclass
class _ReplayTaskOutcome:
    """Internal output passed from a ``pydantic_evals`` task function to its evaluator."""

    task: ReplayTask
    workspace: Path
    delivery: Any
    cost_usd: float
    latency_seconds: float
    verification: ReplayVerification
    metadata: dict[str, Any]


@dataclass
class _ReplayVerificationEvaluator(Evaluator[ReplayTask, _ReplayTaskOutcome, None]):
    """Pydantic Evals evaluator that surfaces the hidden verifier's score and pass/fail."""

    def evaluate(
        self,
        ctx: EvaluatorContext[ReplayTask, _ReplayTaskOutcome, None],
    ) -> dict[str, float | EvaluationReason]:
        ver = ctx.output.verification
        return {
            "replay_score": ver.score,
            "replay_passed": EvaluationReason(value=ver.passed, reason=ver.reason or None),
        }


async def run_replay_matrix(
    tasks: Sequence[ReplayTask],
    arms: Sequence[ReplayArm],
    *,
    work_dir: Path | None = None,
    max_concurrency: int = 1,
) -> ReplayMatrixReport:
    """Execute every ``arm`` on every ``task`` via ``pydantic_evals.Dataset``.

    Each ``(arm, task)`` pair receives a fresh checkout of ``task.starting_repo_refs``
    with ``.git`` history and ``task.hidden_paths`` stripped.
    """
    if max_concurrency < 1:
        raise ValueError(f"max_concurrency must be >= 1, got {max_concurrency}")

    seen_arms: set[str] = set()
    for arm in arms:
        if arm.name in seen_arms:
            raise ValueError(f"duplicate ReplayArm name {arm.name!r}")
        seen_arms.add(arm.name)

    collected: list[ReplayRunResult] = []
    temp_ctx: tempfile.TemporaryDirectory[str] | None = None
    if work_dir is None:
        temp_ctx = tempfile.TemporaryDirectory(prefix="paf-replay-matrix-")
        base_dir = Path(temp_ctx.name)
    else:
        base_dir = work_dir
        base_dir.mkdir(parents=True, exist_ok=True)

    try:
        for arm in arms:
            dataset: Dataset[ReplayTask, _ReplayTaskOutcome, None] = Dataset(
                name=arm.name,
                cases=[EvalsCase(name=task.name, inputs=task) for task in tasks],
                evaluators=[_ReplayVerificationEvaluator()],
            )

            async def _run_one(
                task: ReplayTask,
                *,
                _arm: ReplayArm = arm,
                _base: Path = base_dir,
            ) -> _ReplayTaskOutcome:
                run_root = _base / _arm.name / task.name
                if run_root.exists():
                    shutil.rmtree(run_root)
                run_root.mkdir(parents=True, exist_ok=True)

                for ref in task.starting_repo_refs:
                    materialize_repo_ref(ref, run_root, hidden_paths=task.hidden_paths)

                started = time.perf_counter()
                try:
                    raw_out = _arm.run(task, run_root)
                    if inspect.isawaitable(raw_out):
                        raw_out = await raw_out
                except Exception as exc:
                    elapsed = time.perf_counter() - started
                    return _ReplayTaskOutcome(
                        task=task,
                        workspace=run_root,
                        delivery=None,
                        cost_usd=0.0,
                        latency_seconds=elapsed,
                        verification=ReplayVerification(
                            passed=False,
                            score=0.0,
                            reason=f"arm failed: {exc}",
                        ),
                        metadata={"error": str(exc)},
                    )
                elapsed = time.perf_counter() - started

                if isinstance(raw_out, ReplayArmOutput):
                    arm_out = raw_out
                else:
                    arm_out = ReplayArmOutput(delivery=raw_out)

                meta = dict(arm_out.metadata)
                try:
                    raw_ver = task.verify(run_root, arm_out.delivery)
                    if inspect.isawaitable(raw_ver):
                        raw_ver = await raw_ver
                    verification = _normalise_verification(raw_ver)
                except Exception as exc:
                    meta["error"] = str(exc)
                    verification = ReplayVerification(
                        passed=False,
                        score=0.0,
                        reason=f"verification failed: {exc}",
                    )

                return _ReplayTaskOutcome(
                    task=task,
                    workspace=run_root,
                    delivery=arm_out.delivery,
                    cost_usd=arm_out.cost_usd,
                    latency_seconds=elapsed,
                    verification=verification,
                    metadata=meta,
                )

            report = await dataset.evaluate(
                _run_one,
                name=arm.name,
                max_concurrency=max_concurrency,
                progress=False,
            )
            for case_result in report.cases:
                outcome = case_result.output
                collected.append(
                    ReplayRunResult(
                        arm=arm.name,
                        model=arm.model_label,
                        methodology=arm.methodology,
                        task=outcome.task.name,
                        passed=outcome.verification.passed,
                        score=outcome.verification.score,
                        reason=outcome.verification.reason,
                        cost_usd=outcome.cost_usd,
                        latency_seconds=outcome.latency_seconds,
                        starting_repo_refs=outcome.task.starting_repo_refs,
                        metadata=outcome.metadata,
                    )
                )
            for failure in report.failures:
                failed_task = failure.inputs
                collected.append(
                    ReplayRunResult(
                        arm=arm.name,
                        model=arm.model_label,
                        methodology=arm.methodology,
                        task=failed_task.name,
                        passed=False,
                        score=0.0,
                        reason=f"task failed: {failure.error_message}",
                        cost_usd=0.0,
                        latency_seconds=0.0,
                        starting_repo_refs=failed_task.starting_repo_refs,
                        metadata={"error": failure.error_message},
                    )
                )
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()

    return ReplayMatrixReport(results=tuple(collected))
