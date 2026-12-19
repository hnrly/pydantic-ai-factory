"""Tests for VersionedFactory draining and FactoryShape compatibility checks."""

from __future__ import annotations

from pathlib import Path

import pytest

from pydantic_ai_factory import (
    ApprovalRefused,
    Factory,
    FactoryDefinitionError,
    InProcessRuntime,
    MemoryStore,
    SQLiteStore,
    StationContext,
    UnknownFactoryVersion,
    VersionedFactory,
    compare_shapes,
    station,
)


def _build_v1_and_v2() -> tuple[Factory, Factory]:
    @station(approval=True, version="1")
    async def draft(ctx: StationContext, brief: str) -> str:
        return f"v1-draft:{brief}"

    @station(name="publish", version="1")
    async def publish_v1(ctx: StationContext, text: str) -> str:
        return f"v1-published:{text}"

    @station(name="draft", approval=True, version="2")
    async def draft_v2(ctx: StationContext, brief: str) -> str:
        return f"v2-draft:{brief}"

    @station(name="polish", version="2")
    async def polish_v2(ctx: StationContext, text: str) -> str:
        return f"v2-polished:{text}"

    @station(name="publish", version="2")
    async def publish_v2(ctx: StationContext, text: str) -> str:
        return f"v2-published:{text}"

    v1 = Factory("notes", [draft, publish_v1], version="1")
    v2 = Factory("notes", [draft_v2, polish_v2, publish_v2], version="2")
    return v1, v2


@pytest.mark.anyio
async def test_in_flight_v1_runs_drain_on_pinned_shape_while_new_runs_start_on_v2(
    tmp_path: Path,
) -> None:
    v1, v2 = _build_v1_and_v2()
    store = SQLiteStore(tmp_path / "drain.db")

    # Start a run on v1; it pauses at draft's approval checkpoint.
    v1_waiting = await v1.run("launch note", store=store)
    assert v1_waiting.outcome == "waiting"
    assert v1_waiting.factory_digest == v1.digest

    # Deploy v2 via VersionedFactory with v1 kept for draining.
    vf = VersionedFactory(current=v2, previous=(v1,))

    # New runs immediately start on v2.
    v2_waiting = await vf.run("second note", store=store)
    assert v2_waiting.outcome == "waiting"
    assert v2_waiting.factory_digest == v2.digest
    assert v2_waiting.waiting is not None
    assert v2_waiting.waiting.station == "draft"

    # Drain report shows 1 waiting run on v1 (cannot retire yet) and 1 on v2.
    report = await vf.drain_status(store)
    assert not report.drained
    assert report.retiring_runs == 1
    by_version = {entry.version: entry for entry in report.versions}
    assert by_version["2"].active is True
    assert by_version["2"].waiting == 1
    assert by_version["1"].active is False
    assert by_version["1"].waiting == 1
    assert by_version["1"].can_retire is False

    # Resume the v1 run through VersionedFactory: it finishes on v1's 2-station shape!
    v1_done = await vf.resume(v1_waiting.approve(by="luke"), store=store)
    assert v1_done.outcome == "passed"
    assert v1_done.factory_digest == v1.digest
    assert v1_done.output == "v1-published:v1-draft:launch note"
    assert [step.station for step in v1_done.steps] == ["draft", "publish"]

    # Now v1 is completely drained and safe to retire, while v2 still has its active run.
    report_after = await vf.drain_status(store)
    assert report_after.drained
    assert report_after.retiring_runs == 0
    by_version_after = {entry.version: entry for entry in report_after.versions}
    assert by_version_after["1"].can_retire is True

    # Resume the v2 run: it runs through all 3 v2 stations (draft -> polish -> publish).
    v2_done = await vf.resume(v2_waiting.approve(by="luke"), store=store)
    assert v2_done.outcome == "passed"
    assert v2_done.factory_digest == v2.digest
    assert v2_done.output == "v2-published:v2-polished:v2-draft:second note"
    assert [step.station for step in v2_done.steps] == ["draft", "polish", "publish"]


@pytest.mark.anyio
async def test_versioned_factory_works_with_in_process_runtime() -> None:
    v1, v2 = _build_v1_and_v2()
    store = MemoryStore()
    runtime = InProcessRuntime()

    v1_waiting = await v1.run("via runtime", store=store, runtime=runtime)
    vf = VersionedFactory(current=v2, previous=(v1,))

    resumed = await vf.resume(v1_waiting.approve(by="luke"), store=store, runtime=runtime)
    assert resumed.outcome == "passed"
    assert resumed.factory_digest == v1.digest
    assert resumed.output == "v1-published:v1-draft:via runtime"


def test_versioned_factory_rejects_mismatched_names_and_duplicate_digests() -> None:
    @station
    async def s1(ctx: StationContext, text: str) -> str:
        return text

    f1 = Factory("alpha", [s1], version="1")
    other = Factory("beta", [s1], version="1")

    with pytest.raises(FactoryDefinitionError, match="does not match current name"):
        VersionedFactory(current=f1, previous=(other,))

    with pytest.raises(FactoryDefinitionError, match="duplicate factory digest"):
        VersionedFactory(current=f1, previous=(f1,))


def test_versioned_factory_reports_unknown_factory_version_cleanly() -> None:
    v1, v2 = _build_v1_and_v2()
    store = MemoryStore()
    v1_waiting = v1.run_sync("orphan", store=store)

    # Deploy v2 without v1 in previous: factory_for raises UnknownFactoryVersion,
    # check returns an AnswerProblem, and resume raises ApprovalRefused.
    vf = VersionedFactory(current=v2)
    with pytest.raises(UnknownFactoryVersion):
        vf.factory_for(v1_waiting)

    answer = v1_waiting.approve(by="luke")
    problem = vf.check(v1_waiting, answer)
    assert problem is not None
    assert "not registered" in problem.reason

    with pytest.raises(ApprovalRefused, match="not registered"):
        vf.resume_sync(answer, store=store)


def test_compare_shapes_distinguishes_compatible_and_breaking_changes() -> None:
    @station(version="1")
    async def step_a(ctx: StationContext, text: str) -> str:
        return text

    @station(version="1")
    async def step_b(ctx: StationContext, text: str) -> str:
        return text

    @station(version="1")
    async def step_c(ctx: StationContext, text: str) -> str:
        return text

    @station(name="step_a", version="2")
    async def step_a_int(ctx: StationContext, count: int) -> int:
        return count

    f_base = Factory("pipe", [step_a, step_b], version="1")
    f_appended = Factory("pipe", [step_a, step_b, step_c], version="2")
    f_removed = Factory("pipe", [step_a], version="2")
    f_reordered = Factory("pipe", [step_b, step_a], version="2")
    f_type_change = Factory("pipe", [step_a_int], version="2")

    diff_ok = compare_shapes(f_base.shape(), f_appended.shape())
    assert diff_ok.compatible is True
    assert diff_ok.added_stations == ("step_c",)
    assert diff_ok.breaking_reasons == ()

    diff_removed = compare_shapes(f_base.shape(), f_removed.shape())
    assert diff_removed.compatible is False
    assert diff_removed.removed_stations == ("step_b",)

    diff_reordered = compare_shapes(f_base.shape(), f_reordered.shape())
    assert diff_reordered.compatible is False
    assert any("reordered" in r for r in diff_reordered.breaking_reasons)

    diff_types = compare_shapes(f_base.shape(), f_type_change.shape())
    assert diff_types.compatible is False
    assert any("input type changed" in r for r in diff_types.breaking_reasons)
