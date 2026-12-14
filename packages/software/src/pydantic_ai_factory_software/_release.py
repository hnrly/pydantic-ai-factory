"""The Release station: GitHub PR / stacked-PR creation and bounded CI self-healing."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import shutil
import subprocess
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, cast, runtime_checkable

from pydantic import Field
from pydantic_ai import Agent
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model

from pydantic_ai_factory import (
    Artifact,
    Budget,
    Evidence,
    FactoryDefinitionError,
    Gate,
    Station,
    StationContext,
    Verdict,
    failed,
    gate,
    passed,
    station,
)
from pydantic_ai_factory.contracts import Record

from ._build import BuildBundle
from ._quality import QualityReport, render_quality_markdown

CIStatus = Literal["passed", "failed", "pending"]
"""Status of a single CI check on a pull request."""

DEFAULT_MAX_CI_HEAL_ROUNDS = 2
"""Default upper bound on CI self-healing rounds before escalating to a person."""


class PullRequestRef(Record):
    """Reference to a pull request opened by a :class:`Forge`."""

    number: int = Field(ge=1, description="Pull request number.")
    url: str = Field(min_length=1, description="Clickable pull request URL.")
    title: str = Field(min_length=1, description="Pull request title.")
    head_branch: str = Field(min_length=1, description="Branch containing the changes.")
    base_branch: str = Field(min_length=1, description="Target base branch.")
    draft: bool = Field(default=False, description="True when opened as a draft pull request.")


class CICheckStatus(Record):
    """Result of one CI check on a pull request."""

    name: str = Field(min_length=1, description="Check or workflow name.")
    status: CIStatus = Field(description="Whether the check passed, failed, or is still pending.")
    details: str = Field(default="", description="Optional short diagnostic output.")


class CIHealingAttempt(Record):
    """Audit record of one bounded CI self-healing round."""

    round_number: int = Field(ge=1, description="1-based self-healing round number.")
    failed_checks: tuple[str, ...] = Field(
        default=(), description="Names of the checks that triggered this repair round."
    )
    fix_summary: str = Field(default="", description="Short summary of the pushed fix.")
    patch_applied: bool = Field(
        default=False, description="True when a non-empty fix patch was pushed."
    )


class ReleaseReport(Record):
    """Immutable record emitted by :func:`release_station`."""

    pull_requests: tuple[PullRequestRef, ...] = Field(
        default=(), description="Pull requests opened (bottom-to-top when stacked)."
    )
    ci_checks: tuple[CICheckStatus, ...] = Field(
        default=(), description="Latest CI check results on the top pull request."
    )
    ci_passed: bool = Field(default=True, description="True when all observed CI checks passed.")
    healing_attempts: tuple[CIHealingAttempt, ...] = Field(
        default=(), description="Bounded CI self-healing rounds executed."
    )
    auto_merged: bool = Field(
        default=False,
        description="Whether any pull request was auto-merged (always False by default).",
    )
    stacked: bool = Field(
        default=False, description="True when multiple stacked pull requests were opened."
    )
    quality_summary: str = Field(
        default="", description="Short summary carried forward from the Quality report."
    )

    @property
    def primary_pr(self) -> PullRequestRef | None:
        """The top pull request in the release, or ``None`` if none were opened."""
        return self.pull_requests[-1] if self.pull_requests else None


def render_release_markdown(report: ReleaseReport) -> str:
    """Render a :class:`ReleaseReport` as concise Markdown."""
    lines = ["# Release Report", ""]
    if report.pull_requests:
        lines.append("## Pull requests")
        lines.append("")
        for pr in report.pull_requests:
            draft_tag = " (draft)" if pr.draft else ""
            lines.append(
                f"- [#{pr.number} {pr.title}]({pr.url}){draft_tag} "
                f"(`{pr.head_branch}` -> `{pr.base_branch}`)"
            )
    else:
        lines.append("- No pull requests opened.")

    lines.extend(["", "## CI", ""])
    if report.ci_checks:
        for check in report.ci_checks:
            lines.append(f"- `{check.name}`: {check.status}")
    else:
        lines.append("- No CI checks reported.")

    if report.healing_attempts:
        lines.extend(["", "## CI self-healing", ""])
        for attempt in report.healing_attempts:
            failed_list = ", ".join(attempt.failed_checks) or "none"
            lines.append(
                f"- Round {attempt.round_number} (failed: {failed_list}): "
                f"{attempt.fix_summary or 'no patch pushed'}"
            )
    return "\n".join(lines)


@dataclass(frozen=True)
class StackSlice:
    """One pull-request slice in a stacked PR plan."""

    slug: str
    title: str
    git_patch: str
    changed_files: tuple[str, ...] = ()


def _split_patch_by_file(git_patch: str) -> list[tuple[str, str]]:
    """Split a unified ``git diff`` patch into ``(path, section)`` pairs."""
    if not git_patch.strip():
        return []
    sections: list[tuple[str, str]] = []
    current_path: str | None = None
    current_lines: list[str] = []
    header_re = re.compile(r'^diff --git (?:"a/(.+?)"|a/(.+?)) (?:"b/(.+?)"|b/(.+?))$')
    for line in git_patch.splitlines(keepends=True):
        match = header_re.match(line.rstrip("\r\n"))
        if match is not None:
            if current_path is not None:
                sections.append((current_path, "".join(current_lines)))
            current_path = match.group(3) or match.group(4)
            current_lines = [line]
        else:
            current_lines.append(line)
    if current_path is not None:
        sections.append((current_path, "".join(current_lines)))
    elif current_lines:
        sections.append(("changes", "".join(current_lines)))
    return sections


@dataclass(frozen=True)
class StackedPRs:
    """Configuration for splitting a large :class:`BuildBundle` into stacked pull requests."""

    max_files_per_pr: int = 12
    branch_prefix: str = "factory"
    draft: bool = False

    def __post_init__(self) -> None:
        problems: list[str] = []
        if self.max_files_per_pr < 1:
            problems.append("max_files_per_pr must be at least 1")
        if not self.branch_prefix.strip():
            problems.append("branch_prefix must be non-empty")
        if problems:
            raise FactoryDefinitionError("StackedPRs", problems)

    def plan(
        self,
        bundle: BuildBundle,
        *,
        title_prefix: str = "feat",
    ) -> tuple[StackSlice, ...]:
        """Partition ``bundle`` into 1 or more ordered, reviewable :class:`StackSlice` items."""
        file_sections = _split_patch_by_file(bundle.git_patch)
        if not file_sections or len(file_sections) <= self.max_files_per_pr:
            summary = bundle.summary.strip() or "apply verified changes"
            files = tuple(path for path, _ in file_sections) or bundle.changed_files
            return (
                StackSlice(
                    slug="01-changes",
                    title=f"{title_prefix}: {summary[:72]}",
                    git_patch=bundle.git_patch,
                    changed_files=files,
                ),
            )

        slices: list[StackSlice] = []
        total_chunks = (len(file_sections) + self.max_files_per_pr - 1) // self.max_files_per_pr
        base_summary = bundle.summary.strip() or "apply verified changes"
        for idx in range(0, len(file_sections), self.max_files_per_pr):
            chunk = file_sections[idx : idx + self.max_files_per_pr]
            part = (idx // self.max_files_per_pr) + 1
            patch_text = "".join(section for _, section in chunk)
            files = tuple(path for path, _ in chunk)
            slices.append(
                StackSlice(
                    slug=f"{part:02d}-part-{part}",
                    title=f"{title_prefix}: {base_summary[:60]} ({part}/{total_chunks})",
                    git_patch=patch_text,
                    changed_files=files,
                )
            )
        return tuple(slices)


@runtime_checkable
class Forge(Protocol):
    """Protocol for a code forge capable of opening PRs, reading CI, and pushing fixes."""

    async def create_pull_request(
        self,
        *,
        title: str,
        body: str,
        head_branch: str,
        base_branch: str,
        git_patch: str,
        draft: bool = False,
        base_sha: str | None = None,
    ) -> PullRequestRef:
        """Create and return a pull request for ``git_patch``."""
        ...

    async def check_ci(self, pr: PullRequestRef) -> tuple[CICheckStatus, ...]:
        """Return the current CI check statuses for ``pr``."""
        ...

    async def push_fix(self, pr: PullRequestRef, *, git_patch: str, message: str) -> None:
        """Apply ``git_patch`` onto ``pr.head_branch`` and push a repair commit."""
        ...


@dataclass(frozen=True)
class GitHubForge:
    """GitHub forge backed by ``git`` and the GitHub CLI (``gh``).

    Applies patches in an isolated temporary git worktree so the caller's working tree
    is never mutated, pushes the branch, and opens a pull request via ``gh pr create``.
    Never auto-merges pull requests.
    """

    repo: str
    base_branch: str = "main"
    repo_path: Path | None = None
    remote: str = "origin"
    draft: bool = False
    timeout_seconds: float = 120.0

    def __post_init__(self) -> None:
        problems: list[str] = []
        if not self.repo.strip() or "/" not in self.repo:
            problems.append("repo must be in 'owner/name' format")
        if not self.base_branch.strip():
            problems.append("base_branch must be non-empty")
        if problems:
            raise FactoryDefinitionError("GitHubForge", problems)

    def _run_cmd(
        self,
        args: list[str],
        *,
        cwd: Path,
        input_text: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            args,
            cwd=str(cwd),
            input=input_text,
            capture_output=True,
            text=True,
            timeout=self.timeout_seconds,
            check=False,
        )

    def _create_pr_sync(
        self,
        *,
        title: str,
        body: str,
        head_branch: str,
        base_branch: str,
        git_patch: str,
        draft: bool,
        base_sha: str | None = None,
    ) -> PullRequestRef:
        repo_root = (self.repo_path or Path.cwd()).resolve()
        tmp_root = Path(tempfile.mkdtemp(prefix="paf-release-"))
        worktree_dir = tmp_root / "wt"
        created = False
        start_point = base_sha if base_sha else base_branch
        try:
            add_proc = self._run_cmd(
                [
                    "git",
                    "-C",
                    str(repo_root),
                    "worktree",
                    "add",
                    "-B",
                    head_branch,
                    str(worktree_dir),
                    start_point,
                ],
                cwd=repo_root,
            )
            if add_proc.returncode != 0:
                raise RuntimeError(
                    f"git worktree add failed: {(add_proc.stderr or add_proc.stdout).strip()}"
                )
            created = True

            if git_patch.strip():
                apply_proc = self._run_cmd(
                    ["git", "apply", "--index", "--whitespace=nowarn", "-"],
                    cwd=worktree_dir,
                    input_text=git_patch,
                )
                if apply_proc.returncode != 0:
                    raise RuntimeError(
                        f"git apply failed: {(apply_proc.stderr or apply_proc.stdout).strip()}"
                    )
                commit_proc = self._run_cmd(
                    ["git", "commit", "-m", title],
                    cwd=worktree_dir,
                )
                if commit_proc.returncode != 0:
                    raise RuntimeError(
                        f"git commit failed: {(commit_proc.stderr or commit_proc.stdout).strip()}"
                    )

            push_proc = self._run_cmd(
                ["git", "push", "-u", self.remote, head_branch],
                cwd=worktree_dir,
            )
            if push_proc.returncode != 0:
                raise RuntimeError(
                    f"git push failed: {(push_proc.stderr or push_proc.stdout).strip()}"
                )

            gh_args = [
                "gh",
                "pr",
                "create",
                "--repo",
                self.repo,
                "--base",
                base_branch,
                "--head",
                head_branch,
                "--title",
                title,
                "--body",
                body,
            ]
            if draft or self.draft:
                gh_args.append("--draft")
            pr_proc = self._run_cmd(gh_args, cwd=worktree_dir)
            if pr_proc.returncode != 0:
                raise RuntimeError(
                    f"gh pr create failed: {(pr_proc.stderr or pr_proc.stdout).strip()}"
                )
            url = pr_proc.stdout.strip().splitlines()[-1].strip()
            number_match = re.search(r"/pull/(\d+)$", url)
            pr_number = int(number_match.group(1)) if number_match else 1
            return PullRequestRef(
                number=pr_number,
                url=url,
                title=title,
                head_branch=head_branch,
                base_branch=base_branch,
                draft=draft or self.draft,
            )
        finally:
            if created:
                self._run_cmd(
                    [
                        "git",
                        "-C",
                        str(repo_root),
                        "worktree",
                        "remove",
                        "--force",
                        str(worktree_dir),
                    ],
                    cwd=repo_root,
                )
            shutil.rmtree(tmp_root, ignore_errors=True)

    async def create_pull_request(
        self,
        *,
        title: str,
        body: str,
        head_branch: str,
        base_branch: str,
        git_patch: str,
        draft: bool = False,
        base_sha: str | None = None,
    ) -> PullRequestRef:
        return await asyncio.to_thread(
            self._create_pr_sync,
            title=title,
            body=body,
            head_branch=head_branch,
            base_branch=base_branch,
            git_patch=git_patch,
            draft=draft,
            base_sha=base_sha,
        )

    def _check_ci_sync(self, pr: PullRequestRef) -> tuple[CICheckStatus, ...]:
        repo_root = (self.repo_path or Path.cwd()).resolve()
        proc = self._run_cmd(
            [
                "gh",
                "pr",
                "checks",
                str(pr.number),
                "--repo",
                self.repo,
                "--json",
                "name,state,description",
            ],
            cwd=repo_root,
        )
        if proc.returncode != 0 and not proc.stdout.strip():
            return ()
        try:
            raw: Any = json.loads(proc.stdout or "[]")
        except json.JSONDecodeError:
            return ()
        results: list[CICheckStatus] = []
        entries = cast(list[Any], raw) if isinstance(raw, list) else []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            row = cast(dict[str, Any], entry)
            name = str(row.get("name") or "check")
            state = str(row.get("state") or "").upper()
            if state in {"SUCCESS", "PASS", "NEUTRAL", "SKIPPED"}:
                status: CIStatus = "passed"
            elif state in {"FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED"}:
                status = "failed"
            else:
                status = "pending"
            results.append(
                CICheckStatus(
                    name=name,
                    status=status,
                    details=str(row.get("description") or ""),
                )
            )
        return tuple(results)

    async def check_ci(self, pr: PullRequestRef) -> tuple[CICheckStatus, ...]:
        return await asyncio.to_thread(self._check_ci_sync, pr)

    def _push_fix_sync(self, pr: PullRequestRef, *, git_patch: str, message: str) -> None:
        if not git_patch.strip():
            return
        repo_root = (self.repo_path or Path.cwd()).resolve()
        tmp_root = Path(tempfile.mkdtemp(prefix="paf-release-fix-"))
        worktree_dir = tmp_root / "wt"
        created = False
        try:
            add_proc = self._run_cmd(
                [
                    "git",
                    "-C",
                    str(repo_root),
                    "worktree",
                    "add",
                    str(worktree_dir),
                    pr.head_branch,
                ],
                cwd=repo_root,
            )
            if add_proc.returncode != 0:
                raise RuntimeError(
                    f"git worktree add failed: {(add_proc.stderr or add_proc.stdout).strip()}"
                )
            created = True
            apply_proc = self._run_cmd(
                ["git", "apply", "--index", "--whitespace=nowarn", "-"],
                cwd=worktree_dir,
                input_text=git_patch,
            )
            if apply_proc.returncode != 0:
                raise RuntimeError(
                    f"git apply failed: {(apply_proc.stderr or apply_proc.stdout).strip()}"
                )
            commit_proc = self._run_cmd(["git", "commit", "-m", message], cwd=worktree_dir)
            if commit_proc.returncode != 0:
                raise RuntimeError(
                    f"git commit failed: {(commit_proc.stderr or commit_proc.stdout).strip()}"
                )
            push_proc = self._run_cmd(
                ["git", "push", self.remote, pr.head_branch],
                cwd=worktree_dir,
            )
            if push_proc.returncode != 0:
                raise RuntimeError(
                    f"git push failed: {(push_proc.stderr or push_proc.stdout).strip()}"
                )
        finally:
            if created:
                self._run_cmd(
                    [
                        "git",
                        "-C",
                        str(repo_root),
                        "worktree",
                        "remove",
                        "--force",
                        str(worktree_dir),
                    ],
                    cwd=repo_root,
                )
            shutil.rmtree(tmp_root, ignore_errors=True)

    async def push_fix(self, pr: PullRequestRef, *, git_patch: str, message: str) -> None:
        await asyncio.to_thread(self._push_fix_sync, pr, git_patch=git_patch, message=message)


CIHealer = Callable[
    [PullRequestRef, tuple[CICheckStatus, ...], QualityReport],
    tuple[str, str] | Awaitable[tuple[str, str]],
]
"""Callable invoked on CI failure; returns ``(fix_patch, fix_summary)``."""


def make_release_gate(
    *,
    require_ci_green: bool = True,
    allow_auto_merge: bool = False,
) -> Gate[ReleaseReport]:
    """Build the plain-code gate for :func:`release_station`."""

    @gate(name="release_is_ready", version="1")
    def _release_is_ready(output: Artifact[ReleaseReport], _evidence: Evidence) -> Verdict:
        report = output.payload
        reasons: list[str] = []
        if not report.pull_requests:
            reasons.append("no pull request was opened")
        if require_ci_green and not report.ci_passed:
            if not report.ci_checks:
                reasons.append("no CI checks were reported")
            else:
                failed_names = [c.name for c in report.ci_checks if c.status != "passed"]
                detail = ", ".join(failed_names) if failed_names else "unknown check"
                reasons.append(f"CI checks are not green: {detail}")
        if not allow_auto_merge and report.auto_merged:
            reasons.append("auto-merge is disabled by release policy")
        if reasons:
            return failed("; ".join(reasons))
        return passed(f"opened {len(report.pull_requests)} pull request(s) with green CI")

    return _release_is_ready


release_is_ready: Gate[ReleaseReport] = make_release_gate()
"""Default plain-code gate requiring at least one PR, green CI, and no auto-merge."""


def release_station(
    *,
    forge: Forge,
    model: Model | str | None = None,
    methods: Sequence[AbstractCapability[Any]] = (),
    name: str = "release",
    base_branch: str = "main",
    branch_prefix: str = "factory",
    title_prefix: str = "feat",
    draft: bool = False,
    stacked_prs: StackedPRs | None = None,
    ci_healer: CIHealer | None = None,
    max_ci_heal_rounds: int = DEFAULT_MAX_CI_HEAL_ROUNDS,
    ci_poll_attempts: int = 3,
    ci_poll_interval_seconds: float = 0.0,
    require_ci_green: bool = True,
    budget: Budget | None = None,
    version: str = "1",
) -> Station[QualityReport, ReleaseReport]:
    """Build the Release station: PR / stacked-PR creation + bounded CI self-healing.

    Opens one pull request (or a bottom-to-top stack when ``stacked_prs`` splits the
    diff), inspects CI on the top pull request, and runs up to ``max_ci_heal_rounds``
    (default 2) repair rounds via ``ci_healer`` when checks fail. Never auto-merges.

    Pass ``methods=(...)`` (uniform across all four software station builders) along with
    ``model=`` to attach post-release methodology capabilities such as
    :class:`~pydantic_ai_factory.methodologies.CompoundLearning`.
    """
    problems: list[str] = []
    if not isinstance(forge, Forge):  # pyright: ignore[reportUnnecessaryIsInstance]
        problems.append(
            "forge must implement the Forge protocol (create_pull_request, check_ci, push_fix)"
        )
    if max_ci_heal_rounds < 0:
        problems.append("max_ci_heal_rounds must be 0 or greater")
    if not base_branch.strip():
        problems.append("base_branch must be non-empty")
    for item in methods:
        if not isinstance(item, AbstractCapability):  # pyright: ignore[reportUnnecessaryIsInstance]
            problems.append(
                f"{item!r} is not a methodology capability; pass AbstractCapability instances"
            )
    if methods and model is None:
        problems.append("methods on release_station require a model")
    if problems:
        raise FactoryDefinitionError(f"station {name!r}", problems)

    release_gate = make_release_gate(require_ci_green=require_ci_green, allow_auto_merge=False)
    planner = stacked_prs or StackedPRs(
        max_files_per_pr=10_000,
        branch_prefix=branch_prefix,
        draft=draft,
    )
    release_method_agent: Agent[None, str] | None = None
    if methods and model is not None:
        release_method_agent = Agent(
            model,
            name=f"{name}_methods",
            instructions=(
                "Apply the attached release methodology capabilities to the completed "
                "release report and record any required evidence."
            ),
            capabilities=list(methods),
        )

    @station(
        name=name,
        version=version,
        gate=release_gate,
        budget=budget,
        agents=[release_method_agent] if release_method_agent is not None else (),
    )
    async def run(ctx: StationContext[Any], quality: QualityReport) -> ReleaseReport:
        bundle: BuildBundle = quality.bundle
        slices = planner.plan(bundle, title_prefix=title_prefix)
        body = render_quality_markdown(quality)
        opened: list[PullRequestRef] = []
        current_base = base_branch

        for idx, item in enumerate(slices, start=1):
            attempt_part = f"a{ctx.attempt}-" if ctx.attempt > 1 else ""
            head_branch = f"{planner.branch_prefix}/{ctx.run_id[:8]}-{attempt_part}{item.slug}"
            slice_body = body
            if len(slices) > 1:
                slice_body = (
                    f"Part {idx} of {len(slices)} in stacked release `{ctx.run_id[:8]}`.\n\n{body}"
                )
            create_kwargs: dict[str, Any] = {
                "title": item.title,
                "body": slice_body,
                "head_branch": head_branch,
                "base_branch": current_base,
                "git_patch": item.git_patch,
                "draft": draft or planner.draft,
            }
            if idx == 1 and bundle.base_sha:
                sig = inspect.signature(forge.create_pull_request)
                if "base_sha" in sig.parameters:
                    create_kwargs["base_sha"] = bundle.base_sha
            pr = await forge.create_pull_request(**create_kwargs)
            opened.append(pr)
            current_base = pr.head_branch

        top_pr = opened[-1]

        def _ci_ok(checks: tuple[CICheckStatus, ...]) -> bool:
            return bool(checks) and all(check.status == "passed" for check in checks)

        def _has_pending(checks: tuple[CICheckStatus, ...]) -> bool:
            return not checks or any(check.status == "pending" for check in checks)

        async def _poll_ci(pr: PullRequestRef) -> tuple[CICheckStatus, ...]:
            latest = await forge.check_ci(pr)
            for _ in range(max(0, ci_poll_attempts - 1)):
                if not _has_pending(latest):
                    break
                if ci_poll_interval_seconds > 0:
                    await asyncio.sleep(ci_poll_interval_seconds)
                latest = await forge.check_ci(pr)
            return latest

        ci_checks = await _poll_ci(top_pr)
        healing_attempts: list[CIHealingAttempt] = []

        for round_num in range(1, max_ci_heal_rounds + 1):
            failed_checks = tuple(c.name for c in ci_checks if c.status == "failed")
            if _ci_ok(ci_checks) or not failed_checks or ci_healer is None:
                break
            healed = ci_healer(top_pr, ci_checks, quality)
            fix_patch, fix_summary = await healed if inspect.isawaitable(healed) else healed
            patch_applied = bool(fix_patch.strip())
            if patch_applied:
                await forge.push_fix(
                    top_pr,
                    git_patch=fix_patch,
                    message=f"fix(ci): {fix_summary or 'heal failing CI checks'}",
                )
                ci_checks = await _poll_ci(top_pr)
            healing_attempts.append(
                CIHealingAttempt(
                    round_number=round_num,
                    failed_checks=failed_checks,
                    fix_summary=fix_summary,
                    patch_applied=patch_applied,
                )
            )
            if not patch_applied:
                break

        report = ReleaseReport(
            pull_requests=tuple(opened),
            ci_checks=ci_checks,
            ci_passed=_ci_ok(ci_checks),
            healing_attempts=tuple(healing_attempts),
            auto_merged=False,
            stacked=len(opened) > 1,
            quality_summary=f"risk={quality.risk_score:.2f}, green_lane={quality.green_lane}",
        )
        await ctx.record(report, type="ReleaseAudit")
        if release_method_agent is not None:
            await ctx.run_agent(release_method_agent, render_release_markdown(report))
        return report

    return run
