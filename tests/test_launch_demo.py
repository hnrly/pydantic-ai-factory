"""Offline end-to-end tests for the Release Readiness launch demo."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
from starlette.testclient import TestClient

from pydantic_ai_factory import SQLiteStore

DEMO_DIR = Path(__file__).resolve().parents[1] / "examples" / "launch-demo"


def _load_demo_module(name: str) -> ModuleType:
    if str(DEMO_DIR) not in sys.path:
        sys.path.insert(0, str(DEMO_DIR))
    spec = importlib.util.spec_from_file_location(name, DEMO_DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def demo_modules() -> Iterator[tuple[ModuleType, ModuleType]]:
    release_factory = _load_demo_module("release_factory")
    demo = _load_demo_module("demo")
    yield release_factory, demo
    for mod_name in ("demo", "demo_board", "release_factory"):
        sys.modules.pop(mod_name, None)


def test_launch_demo_factory_shape_declares_parallel_rework_and_checkpoint(
    demo_modules: tuple[ModuleType, ModuleType],
) -> None:
    release_factory, _ = demo_modules
    factory = release_factory.build_release_factory(release_factory.offline_demo_model())
    shape = factory.shape()

    station_names = [s.name for s in shape.stations]
    assert station_names == ["triage", "parallel_audit", "release_plan", "publish"]
    assert shape.stations[1].gate is not None
    assert shape.stations[1].gate.name == "release_audit_gate"
    assert shape.stations[2].approval is True
    assert len(shape.rework) == 1
    assert shape.rework[0].station == "parallel_audit"
    assert shape.rework[0].limit == 2


@pytest.mark.anyio
async def test_launch_demo_replays_gate_failure_rework_changes_and_approval(
    tmp_path: Path,
    demo_modules: tuple[ModuleType, ModuleType],
) -> None:
    release_factory, _ = demo_modules
    store = SQLiteStore(tmp_path / "demo.db")
    factory = release_factory.build_release_factory(release_factory.offline_demo_model())

    run = await factory.run(release_factory.DEFAULT_DEMO_GOAL, store=store)

    # Expect: triage, parallel_audit fail -> rework -> pass, release_plan waiting
    assert run.outcome == "waiting"
    step_summary = [(s.station, s.attempt, s.outcome) for s in run.steps]
    assert step_summary == [
        ("triage", 1, "not_judged"),
        ("parallel_audit", 1, "failed"),
        ("parallel_audit", 2, "passed"),
        ("release_plan", 1, "waiting"),
    ]
    assert run.steps[1].decision is not None
    verdict_text = " ".join(run.steps[1].decision.reasons).lower()
    assert "unredacted" in verdict_text or "redact" in verdict_text

    # Request changes at the checkpoint -> planner revises and pauses again
    revised = await factory.resume(
        run.request_changes(by="release-manager", note="Hold canary at 10% for 15 minutes."),
        store=store,
    )
    assert revised.outcome == "waiting"
    assert revised.steps[-1].station == "release_plan"
    assert revised.steps[-1].attempt == 2
    assert revised.steps[-1].output_ref is not None
    revised_plan = (
        await store.get(revised.steps[-1].output_ref, release_factory.ReleasePlan)
    ).payload
    assert any("15 minutes" in step for step in revised_plan.rollout_steps)

    # Approve -> resumes cleanly and publishes final ReleaseVerdict
    finished = await factory.resume(
        revised.approve(by="release-manager", note="Ship it."),
        store=store,
    )
    assert finished.outcome == "passed"
    assert isinstance(finished.output, release_factory.ReleaseVerdict)
    assert finished.output.status == "approved_for_production"
    assert finished.output.version == "v2.4.0"


def test_launch_demo_cli_runs_end_to_end_offline(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    demo_modules: tuple[ModuleType, ModuleType],
) -> None:
    _, demo = demo_modules
    store_path = tmp_path / "cli-demo.db"
    code = demo.main(["--offline", "--auto", "--no-colour", "--store", str(store_path)])

    out = capsys.readouterr().out
    assert code == 0
    assert "GATE FAIL -> REWORK" in out
    assert "WAITING (HUMAN CHECKPOINT)" in out
    assert "APPROVED FOR PRODUCTION" in out
    assert store_path.exists()


def test_launch_demo_board_serves_and_accepts_goal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    demo_modules: tuple[ModuleType, ModuleType],
) -> None:
    del demo_modules
    monkeypatch.setenv("LAUNCH_DEMO_DB", str(tmp_path / "board-demo.db"))
    demo_board = _load_demo_module("demo_board")

    client = TestClient(demo_board.app)
    board = client.get("/api/board")
    assert board.status_code == 200
    assert board.json()["shape"]["name"] == "release-readiness"

    created = client.post(
        "/api/runs",
        json={"goal": "v2.4.0 smoke test"},
        headers={"X-Factory-Name": "release-manager"},
    )
    assert created.status_code in (200, 201, 202)
