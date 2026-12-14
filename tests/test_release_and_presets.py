"""Tests for release_station, StackedPRs, GitHubForge, and 3-tier SoftwareFactory presets."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic_ai.capabilities import LocalWorkspace
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import FactoryDefinitionError, MemoryStore
from pydantic_ai_factory.methodologies import CompartmentalizedReview
from pydantic_ai_factory_software import (
    BuildBundle,
    CheckResult,
    CICheckStatus,
    GitHubForge,
    PullRequestRef,
    QualityReport,
    ReleaseReport,
    SoftwareFactory,
    StackedPRs,
    ValidationReport,
    release_station,
    render_release_markdown,
)
from pydantic_ai_factory_software.methodologies import (
    InnerLoopValidation,
    SpecDriven,
    TestDriven,
)


def _sample_patch(files: tuple[str, ...]) -> str:
    chunks: list[str] = []
    for path in files:
        chunks.append(
            f"diff --git a/{path} b/{path}\n"
            f"--- a/{path}\n"
            f"+++ b/{path}\n"
            "@@ -1 +1,2 @@\n"
            " line1\n"
            "+line2\n"
        )
    return "".join(chunks)


def _sample_quality(files: tuple[str, ...] = ("src/app.py",)) -> QualityReport:
    bundle = BuildBundle(
        base_sha="a" * 40,
        git_patch=_sample_patch(files),
        changed_files=files,
        summary="Add retry backoff",
        validation=ValidationReport(
            checks=(CheckResult(name="pytest", command="pytest", exit_code=0, passed=True),),
            attempts=1,
        ),
    )
    return QualityReport(
        bundle=bundle,
        clean_room=bundle.validation,
        risk_score=0.1,
        green_lane=True,
    )


@dataclass
class _FakeForge:
    ci_sequence: list[tuple[CICheckStatus, ...]]
    opened: list[PullRequestRef] = field(default_factory=lambda: [])
    pushed_fixes: list[tuple[int, str, str]] = field(default_factory=lambda: [])
    _ci_calls: int = 0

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
        _ = (body, git_patch, base_sha)
        num = len(self.opened) + 1
        pr = PullRequestRef(
            number=num,
            url=f"https://github.com/acme/repo/pull/{num}",
            title=title,
            head_branch=head_branch,
            base_branch=base_branch,
            draft=draft,
        )
        self.opened.append(pr)
        return pr

    async def check_ci(self, pr: PullRequestRef) -> tuple[CICheckStatus, ...]:
        _ = pr
        idx = min(self._ci_calls, len(self.ci_sequence) - 1)
        self._ci_calls += 1
        return self.ci_sequence[idx]

    async def push_fix(self, pr: PullRequestRef, *, git_patch: str, message: str) -> None:
        self.pushed_fixes.append((pr.number, git_patch, message))


def test_release_station_opens_pr_and_passes_when_ci_is_green() -> None:
    forge = _FakeForge(ci_sequence=[(CICheckStatus(name="pytest", status="passed"),)])
    station = release_station(forge=forge, base_branch="main")
    store = MemoryStore()

    result = station.run_sync(_sample_quality(), store=store)

    assert result.outcome == "passed"
    assert result.output_ref is not None
    report = store.get_sync(result.output_ref, ReleaseReport).payload
    assert len(report.pull_requests) == 1
    assert report.primary_pr is not None
    assert report.primary_pr.base_branch == "main"
    assert report.ci_passed is True
    assert report.auto_merged is False
    assert report.stacked is False
    assert "# Release Report" in render_release_markdown(report)


def test_release_station_opens_stacked_prs_when_diff_exceeds_slice_limit() -> None:
    forge = _FakeForge(ci_sequence=[(CICheckStatus(name="pytest", status="passed"),)])
    station = release_station(
        forge=forge,
        base_branch="main",
        stacked_prs=StackedPRs(max_files_per_pr=2, branch_prefix="stack"),
    )
    store = MemoryStore()
    files = ("a.py", "b.py", "c.py", "d.py", "e.py")

    result = station.run_sync(_sample_quality(files), store=store)

    assert result.outcome == "passed"
    assert result.output_ref is not None
    report = store.get_sync(result.output_ref, ReleaseReport).payload
    assert report.stacked is True
    assert len(report.pull_requests) == 3
    assert report.pull_requests[0].base_branch == "main"
    assert report.pull_requests[1].base_branch == report.pull_requests[0].head_branch
    assert report.pull_requests[2].base_branch == report.pull_requests[1].head_branch


def test_release_station_heals_ci_within_bounded_two_rounds() -> None:
    forge = _FakeForge(
        ci_sequence=[
            (CICheckStatus(name="lint", status="failed", details="unused import"),),
            (CICheckStatus(name="lint", status="passed"),),
        ]
    )

    def healer(
        pr: PullRequestRef,
        checks: tuple[CICheckStatus, ...],
        quality: QualityReport,
    ) -> tuple[str, str]:
        _ = (pr, checks, quality)
        return ("diff --git a/x.py b/x.py\n+fix\n", "remove unused import")

    station = release_station(forge=forge, ci_healer=healer, max_ci_heal_rounds=2)
    store = MemoryStore()

    result = station.run_sync(_sample_quality(), store=store)

    assert result.outcome == "passed"
    assert result.output_ref is not None
    report = store.get_sync(result.output_ref, ReleaseReport).payload
    assert report.ci_passed is True
    assert len(report.healing_attempts) == 1
    assert report.healing_attempts[0].patch_applied is True
    assert len(forge.pushed_fixes) == 1


def test_release_station_fails_gate_after_exhausting_ci_heal_rounds() -> None:
    forge = _FakeForge(
        ci_sequence=[
            (CICheckStatus(name="pytest", status="failed"),),
            (CICheckStatus(name="pytest", status="failed"),),
            (CICheckStatus(name="pytest", status="failed"),),
        ]
    )

    def healer(
        pr: PullRequestRef,
        checks: tuple[CICheckStatus, ...],
        quality: QualityReport,
    ) -> tuple[str, str]:
        _ = (pr, checks, quality)
        return ("diff --git a/x.py b/x.py\n+attempt\n", "retry fix")

    station = release_station(forge=forge, ci_healer=healer, max_ci_heal_rounds=2)
    store = MemoryStore()

    result = station.run_sync(_sample_quality(), store=store)

    assert result.outcome == "failed"
    assert result.output_ref is not None
    report = store.get_sync(result.output_ref, ReleaseReport).payload
    assert report.ci_passed is False
    assert len(report.healing_attempts) == 2
    assert len(forge.pushed_fixes) == 2


def test_github_forge_and_stacked_prs_validate_configuration() -> None:
    with pytest.raises(FactoryDefinitionError, match="owner/name"):
        GitHubForge(repo="invalid-repo")
    with pytest.raises(FactoryDefinitionError, match="max_files_per_pr"):
        StackedPRs(max_files_per_pr=0)


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Pydantic AI's LocalWorkspace runs only on POSIX",
)
def test_software_factory_tier1_zero_config_and_presets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYDANTIC_AI_FACTORY_MODEL", "test")
    default_factory = SoftwareFactory()
    assert [s.name for s in default_factory.stations] == ["design"]

    ws = LocalWorkspace(tmp_path)
    forge = _FakeForge(ci_sequence=[(CICheckStatus(name="ci", status="passed"),)])

    standard = SoftwareFactory.from_preset(
        "standard",
        model=TestModel(),
        workspace=ws,
        checks=[("pytest", "pytest")],
        forge=forge,
    )
    assert [s.name for s in standard.stations] == ["design", "build", "quality", "release"]
    build_methods = standard.stations[1].methodologies
    assert any(isinstance(m, InnerLoopValidation) for m in build_methods)

    strict = SoftwareFactory.from_preset(
        "tdd-strict",
        model=TestModel(),
        workspace=ws,
        checks=[("pytest", "pytest")],
    )
    assert [s.name for s in strict.stations] == ["design", "build", "quality"]
    strict_methods = strict.stations[1].methodologies
    assert any(isinstance(m, TestDriven) for m in strict_methods)
    assert any(isinstance(m, SpecDriven) for m in strict_methods)

    fast = SoftwareFactory.from_preset("fast-fix", model=TestModel(), workspace=ws)
    assert [s.name for s in fast.stations] == ["design", "build", "quality"]

    minimal = SoftwareFactory.from_preset("minimal", model=TestModel())
    assert [s.name for s in minimal.stations] == ["design"]
    assert minimal.stations[0].methodologies == ()

    with pytest.raises(FactoryDefinitionError, match="unknown preset"):
        SoftwareFactory.from_preset("nonexistent", model=TestModel())  # type: ignore[arg-type]


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Pydantic AI's LocalWorkspace runs only on POSIX",
)
def test_software_factory_tier2_methodology_kwargs_and_validation(tmp_path: Path) -> None:
    ws = LocalWorkspace(tmp_path)
    factory = SoftwareFactory(
        TestModel(),
        workspace=ws,
        design_method=None,
        build_methodologies=[TestDriven()],
        quality_review=CompartmentalizedReview(),
    )
    assert [s.name for s in factory.stations] == ["design", "build", "quality"]
    assert factory.stations[0].methodologies == ()
    assert any(isinstance(m, TestDriven) for m in factory.stations[1].methodologies)

    forge = _FakeForge(ci_sequence=[(CICheckStatus(name="ci", status="passed"),)])
    with pytest.raises(FactoryDefinitionError, match="release requires a quality station"):
        SoftwareFactory(TestModel(), release=release_station(forge=forge))
