"""Offline TestModel tests for the four Warp-OFS-style software factory examples."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.capabilities import LocalWorkspace
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import Declined, MemoryStore, Signal
from pydantic_ai_factory.methodologies import (
    CompartmentalizedReview,
    CompoundLearning,
    ElephantGoldfish,
    FreshContextLoop,
    VerificationBeforeCompletion,
)
from pydantic_ai_factory_software import offline_model
from pydantic_ai_factory_software.methodologies import (
    CodeSimplification,
    InnerLoopValidation,
    SpecDriven,
    SystematicDebugging,
    TestDriven,
)

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _load_example(folder: str, filename: str) -> Any:
    path = EXAMPLES_DIR / folder / filename
    spec = importlib.util.spec_from_file_location(f"_example_{folder.replace('-', '_')}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _streaming_offline_model() -> FunctionModel:
    """Wrap ``offline_model()`` with streaming support for workspace-grounded runs."""
    base = offline_model()
    respond = base.function
    assert respond is not None

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        reply = respond(messages, info)
        assert isinstance(reply, ModelResponse)
        for index, part in enumerate(reply.parts):
            if isinstance(part, TextPart):
                yield part.content
            elif isinstance(part, ToolCallPart):
                yield {
                    index: DeltaToolCall(
                        name=part.tool_name,
                        json_args=part.args_as_json_str(),
                        tool_call_id=part.tool_call_id,
                    )
                }

    return FunctionModel(respond, stream_function=stream)


@pytest.mark.skipif(sys.platform == "win32", reason="LocalWorkspace runs only on POSIX")
def test_bug_factory_example_intakes_bug_signal_and_composes_methodologies(
    tmp_path: Path,
) -> None:
    mod = _load_example("bug-factory", "bug_factory.py")
    factory = mod.build_bug_factory(
        _streaming_offline_model(),
        workspace=LocalWorkspace(tmp_path),
        lessons_dir=tmp_path / "lessons",
    )

    assert [s.name for s in factory.stations] == ["design", "build", "quality"]
    assert factory.stations[0].methodologies == ()
    build_methods = factory.stations[1].methodologies
    assert any(isinstance(m, SystematicDebugging) for m in build_methods)
    assert any(isinstance(m, InnerLoopValidation) for m in build_methods)
    assert any(isinstance(m, CodeSimplification) for m in build_methods)
    assert any(isinstance(m, VerificationBeforeCompletion) for m in build_methods)
    quality_methods = factory.stations[2].methodologies
    assert any(isinstance(m, CompartmentalizedReview) for m in quality_methods)
    assert any(isinstance(m, CompoundLearning) for m in quality_methods)

    signal = Signal(
        mod.BugReport(
            issue_id="BUG-42",
            summary="Blank task is added when pressing Enter.",
            repro="Press Enter with an empty input box.",
        ),
        source="issue-tracker",
    )
    store = MemoryStore()
    goal = factory.intake_sync([signal], store=store)
    assert not isinstance(goal, Declined)
    run = factory.run_sync(goal, store=store)
    assert run.outcome == "waiting"
    assert run.waiting is not None and run.waiting.kind == "approval"

    declined = factory.intake_sync([Signal("not a bug")], store=store)
    assert isinstance(declined, Declined)


@pytest.mark.skipif(sys.platform == "win32", reason="LocalWorkspace runs only on POSIX")
def test_feature_factory_example_composes_superpowers_and_compound(tmp_path: Path) -> None:
    mod = _load_example("feature-factory", "feature_factory.py")
    factory = mod.build_feature_factory(
        TestModel(),
        workspace=LocalWorkspace(tmp_path),
        lessons_dir=tmp_path / "lessons",
    )

    assert [s.name for s in factory.stations] == ["design", "build", "quality"]
    assert any(isinstance(m, ElephantGoldfish) for m in factory.stations[0].methodologies)
    build_methods = factory.stations[1].methodologies
    assert any(isinstance(m, TestDriven) for m in build_methods)
    assert any(isinstance(m, SystematicDebugging) for m in build_methods)
    assert any(isinstance(m, CodeSimplification) for m in build_methods)
    assert sum(isinstance(m, VerificationBeforeCompletion) for m in build_methods) == 1
    quality_methods = factory.stations[2].methodologies
    assert any(isinstance(m, CompartmentalizedReview) for m in quality_methods)
    assert any(isinstance(m, CompoundLearning) for m in quality_methods)


@pytest.mark.skipif(sys.platform == "win32", reason="LocalWorkspace runs only on POSIX")
def test_spec_kit_factory_example_wires_constitution_and_delta_mode(tmp_path: Path) -> None:
    mod = _load_example("spec-kit-factory", "spec_kit_factory.py")
    factory = mod.build_spec_kit_factory(
        TestModel(),
        workspace=LocalWorkspace(tmp_path),
    )

    assert [s.name for s in factory.stations] == ["design", "build", "quality"]
    assert any(isinstance(m, ElephantGoldfish) for m in factory.stations[0].methodologies)
    spec_methods = [m for m in factory.stations[1].methodologies if isinstance(m, SpecDriven)]
    assert len(spec_methods) == 1
    assert spec_methods[0].delta_mode is True
    assert spec_methods[0].constitution == mod.DEFAULT_CONSTITUTION


@pytest.mark.skipif(sys.platform == "win32", reason="LocalWorkspace runs only on POSIX")
def test_autonomous_fix_loop_example_runs_fresh_context_loop_from_bare(tmp_path: Path) -> None:
    mod = _load_example("autonomous-fix-loop", "autonomous_fix_loop.py")
    factory = mod.build_autonomous_fix_loop(
        _streaming_offline_model(),
        workspace=LocalWorkspace(tmp_path),
        max_iterations=3,
    )

    assert [s.name for s in factory.stations] == ["design", "build", "quality"]
    assert factory.stations[0].methodologies == ()
    build_methods = factory.stations[1].methodologies
    loops = [m for m in build_methods if isinstance(m, FreshContextLoop)]
    assert len(loops) == 1
    assert loops[0].max_iterations == 3
    build_rework = next(r for r in factory.rework if r.station.name == "build")
    assert build_rework.limit == 2
    assert any(isinstance(m, InnerLoopValidation) for m in build_methods)
    assert any(isinstance(m, VerificationBeforeCompletion) for m in build_methods)
    assert factory.stations[2].methodologies == ()

    signal = Signal(
        mod.CIFailure(
            run_id="run-99",
            workflow="pytest",
            failure_log="AssertionError: expected 200 got 500",
        ),
        source="github-actions",
    )
    store = MemoryStore()
    goal = factory.intake_sync([signal], store=store)
    assert not isinstance(goal, Declined)
    run = factory.run_sync(goal, store=store)
    assert run.outcome == "waiting"
    assert run.waiting is not None and run.waiting.kind == "approval"
