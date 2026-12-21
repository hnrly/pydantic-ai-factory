"""Tests for release_station, StackedPRs, GitHubForge, and 3-tier SoftwareFactory presets."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic_ai.capabilities import LocalWorkspace
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import FactoryDefinitionError, MemoryStore
from pydantic_ai_factory.methodologies import (
    CompartmentalizedReview,
    CompoundLearning,
    ElephantGoldfish,
    VerificationBeforeCompletion,
)
from pydantic_ai_factory_software import (
    BuildBundle,
    CheckResult,
    CICheckStatus,
    GitHubForge,
    PullRequestRef,
    QualityReport,
    ReleaseReport,
    RiskPolicy,
    SoftwareFactory,
    SoftwareMethodologies,
    StackedPRs,
    ValidationReport,
    bare,
    bug_fix,
    build_station,
    compound,
    design_station,
    quality_station,
    release_station,
    render_release_markdown,
    resolve_methodology_pack,
    rigorous,
    spec_kit,
    superpowers,
)
from pydantic_ai_factory_software.methodologies import (
    CodeSimplification,
    InnerLoopValidation,
    SpecDriven,
    SystematicDebugging,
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
def test_software_factory_lightweight_default_and_composable_packs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYDANTIC_AI_FACTORY_MODEL", "test")
    default_factory = SoftwareFactory()
    assert [s.name for s in default_factory.stations] == ["design"]
    assert default_factory.stations[0].methodologies == ()

    ws = LocalWorkspace(tmp_path)
    forge = _FakeForge(ci_sequence=[(CICheckStatus(name="ci", status="passed"),)])

    lightweight = SoftwareFactory(
        TestModel(),
        workspace=ws,
        checks=[("pytest", "pytest")],
        forge=forge,
    )
    assert [s.name for s in lightweight.stations] == ["design", "build", "quality", "release"]
    assert lightweight.stations[0].methodologies == ()
    build_methods = lightweight.stations[1].methodologies
    assert any(isinstance(m, InnerLoopValidation) for m in build_methods)
    assert any(isinstance(m, VerificationBeforeCompletion) for m in build_methods)
    quality_reviews = [
        m for m in lightweight.stations[2].methodologies if isinstance(m, CompartmentalizedReview)
    ]
    assert len(quality_reviews) == 1
    assert len(quality_reviews[0].stages) == 1

    stripped = SoftwareFactory(TestModel(), workspace=ws, methodologies=bare())
    assert [s.name for s in stripped.stations] == ["design", "build", "quality"]
    assert stripped.stations[0].methodologies == ()
    assert stripped.stations[1].methodologies == ()
    assert stripped.stations[2].methodologies == ()

    composed = superpowers() | compound()
    assert any(isinstance(m, ElephantGoldfish) for m in composed.design)
    assert any(isinstance(m, TestDriven) for m in composed.build)
    assert any(isinstance(m, SystematicDebugging) for m in composed.build)
    assert any(isinstance(m, CodeSimplification) for m in composed.build)
    assert any(isinstance(m, CompartmentalizedReview) for m in composed.quality)
    assert any(isinstance(m, CompoundLearning) for m in composed.quality)
    # Duplicate VerificationBeforeCompletion is deduplicated by methodology name.
    vbc_count = sum(isinstance(m, VerificationBeforeCompletion) for m in composed.build)
    assert vbc_count == 1

    spec_factory = SoftwareFactory(
        TestModel(),
        workspace=ws,
        methodologies=spec_kit(constitution=("Keep functions small.",)),
        checks=[("pytest", "pytest")],
    )
    assert any(isinstance(m, SpecDriven) for m in spec_factory.stations[1].methodologies)
    assert any(
        isinstance(m, InnerLoopValidation) and len(m.checks) == 1
        for m in spec_factory.stations[1].methodologies
    )

    bug_factory = SoftwareFactory(TestModel(), workspace=ws, methodologies=bug_fix())
    assert bug_factory.stations[0].methodologies == ()
    assert any(isinstance(m, SystematicDebugging) for m in bug_factory.stations[1].methodologies)

    rigorous_factory = SoftwareFactory(TestModel(), workspace=ws, methodologies=rigorous())
    assert any(isinstance(m, ElephantGoldfish) for m in rigorous_factory.stations[0].methodologies)
    assert any(isinstance(m, TestDriven) for m in rigorous_factory.stations[1].methodologies)
    assert any(isinstance(m, SpecDriven) for m in rigorous_factory.stations[1].methodologies)

    cli_pack = resolve_methodology_pack("superpowers+compound", model=TestModel())
    assert any(isinstance(m, TestDriven) for m in cli_pack.build)
    assert any(isinstance(m, CompoundLearning) for m in cli_pack.quality)

    with pytest.raises(FactoryDefinitionError, match="unknown methodology"):
        resolve_methodology_pack("nonexistent")


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Pydantic AI's LocalWorkspace runs only on POSIX",
)
def test_uniform_methods_parameter_and_factory_validation(tmp_path: Path) -> None:
    ws = LocalWorkspace(tmp_path)
    forge = _FakeForge(ci_sequence=[(CICheckStatus(name="ci", status="passed"),)])

    d = design_station(TestModel(), methods=(VerificationBeforeCompletion(),))
    b = build_station(TestModel(), workspace=ws, methods=(TestDriven(),))
    q = quality_station(
        TestModel(),
        methods=(CompartmentalizedReview(), CompoundLearning()),
        risk_policy=RiskPolicy(green_lane_threshold=0.25),
    )
    r = release_station(forge=forge, model=TestModel(), methods=(CompoundLearning(),))

    assert any(isinstance(m, VerificationBeforeCompletion) for m in d.methodologies)
    assert any(isinstance(m, TestDriven) for m in b.methodologies)
    assert any(isinstance(m, CompartmentalizedReview) for m in q.methodologies)
    assert any(isinstance(m, CompoundLearning) for m in q.methodologies)
    assert any(isinstance(m, CompoundLearning) for m in r.methodologies)

    custom = SoftwareFactory(
        TestModel(),
        workspace=ws,
        methodologies=SoftwareMethodologies(build=(TestDriven(),), quality=(CompoundLearning(),)),
    )
    assert custom.stations[0].methodologies == ()
    assert any(isinstance(m, TestDriven) for m in custom.stations[1].methodologies)
    assert any(isinstance(m, CompoundLearning) for m in custom.stations[2].methodologies)

    with pytest.raises(FactoryDefinitionError, match="release requires a quality station"):
        SoftwareFactory(TestModel(), release=release_station(forge=forge))
    with pytest.raises(FactoryDefinitionError, match="forge requires a workspace"):
        SoftwareFactory(TestModel(), forge=forge)
    with pytest.raises(FactoryDefinitionError, match="SoftwareMethodologies"):
        SoftwareFactory(TestModel(), methodologies="superpowers")  # type: ignore[arg-type]
