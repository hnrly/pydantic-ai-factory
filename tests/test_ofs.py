"""Tests for the OFS-inspired single-file YAML manifest codec (``pydantic_ai_factory.ofs``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent, AgentSpec
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import (
    Artifact,
    Budget,
    Checkpoint,
    Evidence,
    Factory,
    Gate,
    Goal,
    MemoryStore,
    OutputFormat,
    Rework,
    Verdict,
    station,
)
from pydantic_ai_factory.ofs import (
    OFS_VERSION,
    OFSResolutionError,
    OFSSpec,
    OFSValidationError,
    compile_ofs,
    dump_ofs,
    dumps_ofs,
    export_ofs,
    load_ofs,
    loads_ofs,
    parse_ofs_yaml,
)


def sample_non_empty_gate(artifact: Artifact[Any], _evidence: Evidence) -> Verdict:
    text = str(artifact.payload).strip()
    if text:
        return Verdict(judgement="passed", reasons=("Output is non-empty.",))
    return Verdict(judgement="failed", reasons=("Output must not be empty.",))


SAMPLE_OFS_YAML = """
ofs_version: "0.1"
name: editorial-pipeline
version: "2"
description: Two-stage drafting and review pipeline.
budget:
  max_cost_usd: 2.50
  max_requests: 20
x-pydantic-factory:
  default_model: test
stations:
  - name: draft
    version: "1"
    worker:
      name: drafter
      instructions: Draft a short brief from the goal.
    x-pydantic-factory:
      gate: non_empty
      methodology: custom_method
      output_format: markdown
  - name: review
    version: "1"
    worker:
      name: reviewer
      instructions: Review the brief and suggest edits.
    x-pydantic-factory:
      gate: non_empty
    approval:
      approvers:
        - security
        - alice
      reason: Human sign-off required.
    rework:
      to: draft
      limit: 2
      on_limit: escalate
"""


def test_parse_ofs_yaml_uses_native_pydantic_ai_agent_spec() -> None:
    spec = parse_ofs_yaml(SAMPLE_OFS_YAML)
    assert isinstance(spec, OFSSpec)
    assert spec.ofs_version == OFS_VERSION
    assert spec.name == "editorial-pipeline"
    assert spec.budget is not None and spec.budget.max_cost_usd == pytest.approx(2.50)
    assert len(spec.stations) == 2
    assert isinstance(spec.stations[0].worker, AgentSpec)
    assert spec.stations[0].worker.name == "drafter"
    assert spec.stations[0].x_pydantic_factory is not None
    assert spec.stations[0].x_pydantic_factory.gate == "non_empty"
    assert spec.stations[0].x_pydantic_factory.methodology == "custom_method"


@pytest.mark.anyio
async def test_loads_ofs_compiles_with_agent_from_spec_and_runs_end_to_end() -> None:
    from pydantic_ai.capabilities import AbstractCapability

    class _NoopMethodology(AbstractCapability[Any]):
        pass

    gate: Gate[Any] = Gate("non_empty", "1", sample_non_empty_gate)
    factory = loads_ofs(
        SAMPLE_OFS_YAML,
        model=TestModel(call_tools=[], custom_output_text="Clean brief."),
        gates={"non_empty": gate},
        methodologies={"custom_method": _NoopMethodology()},
    )
    assert isinstance(factory, Factory)
    assert factory.name == "editorial-pipeline"
    assert factory.version == "2"
    assert factory.budget is not None and factory.budget.max_cost_usd == pytest.approx(2.50)
    assert [s.name for s in factory.stations] == ["draft", "review"]
    assert factory.stations[0].output_format is OutputFormat.MARKDOWN
    assert factory.stations[0].gate is gate
    assert isinstance(factory.stations[1].approval, Checkpoint)
    assert factory.stations[1].approval.approvers == ("security", "alice")
    assert len(factory.rework) == 1
    assert factory.rework[0].station.name == "review"
    assert factory.rework[0].to is not None and factory.rework[0].to.name == "draft"

    # Run end-to-end with a request-based budget (TestModel has no USD pricing table).
    runnable = loads_ofs(
        SAMPLE_OFS_YAML.replace("max_cost_usd: 2.50\n", ""),
        model=TestModel(call_tools=[], custom_output_text="Clean brief."),
        gates={"non_empty": gate},
        methodologies={"custom_method": _NoopMethodology()},
    )
    store = MemoryStore()
    run = await runnable.run(Goal("Write Q4 summary"), store=store)
    assert run.outcome == "waiting"
    assert run.waiting is not None and run.waiting.station == "review"
    done = await runnable.resume(run.approve(by="alice"), store=store)
    assert done.outcome == "passed"


def test_compile_ofs_rejects_dotted_import_by_default_and_allows_opt_in() -> None:
    yaml_text = f"""
ofs_version: "0.1"
name: dotted-gate
stations:
  - name: draft
    worker:
      name: drafter
      instructions: Draft a note.
    x-pydantic-factory:
      gate: {__name__}:sample_non_empty_gate
"""
    with pytest.raises(OFSResolutionError, match="allow_imports=True"):
        loads_ofs(yaml_text, model=TestModel())

    factory = loads_ofs(yaml_text, model=TestModel(), allow_imports=True)
    assert factory.stations[0].gate is not None
    assert factory.stations[0].gate.name == "sample_non_empty_gate"


@pytest.mark.parametrize(
    "methodology_name",
    [
        "elephant_goldfish",
        "compartmentalized_review",
        "holdout_verification",
        "adversarial_refinement",
        "verification_before_completion",
        "compound_learning",
        "fresh_context_loop",
    ],
)
def test_compile_and_export_ofs_supports_all_seven_builtin_methodologies(
    methodology_name: str,
) -> None:
    yaml_text = f"""
ofs_version: "0.1"
name: builtin-methodology
stations:
  - name: draft
    worker:
      name: drafter
      instructions: Draft a design.
    x-pydantic-factory:
      methodology: {methodology_name}
"""
    factory = loads_ofs(yaml_text, model=TestModel())
    assert factory.stations[0].name == "draft"
    exported = export_ofs(factory, default_model="test")
    assert exported.stations[0].x_pydantic_factory is not None
    assert exported.stations[0].x_pydantic_factory.methodology == methodology_name


def test_export_and_round_trip_factory_via_factory_yaml(tmp_path: Path) -> None:
    drafter = Agent("test", name="drafter", instructions="Write a brief.")
    reviewer = Agent("test", name="reviewer", instructions="Review the brief.")

    draft_st = station(
        drafter,
        name="draft",
        gate=Gate("non_empty", "1", sample_non_empty_gate),
        output_format=OutputFormat.MARKDOWN,
    )
    review_st = station(
        reviewer,
        name="review",
        gate=Gate("non_empty", "1", sample_non_empty_gate),
        approval=Checkpoint(approvers=("security",)),
    )
    original = Factory(
        "release-notes",
        [draft_st, review_st],
        rework=[Rework(station=review_st, to=draft_st, limit=2)],
        budget=Budget(max_cost_usd=1.25),
    )

    exported = export_ofs(original, default_model="test")
    assert exported.name == "release-notes"
    assert isinstance(exported.stations[0].worker, AgentSpec)
    assert exported.stations[0].worker.name == "drafter"
    assert exported.stations[0].x_pydantic_factory is not None
    assert exported.stations[0].x_pydantic_factory.gate == "non_empty"
    assert exported.stations[0].x_pydantic_factory.output_format == "markdown"
    assert exported.stations[1].rework is not None
    assert exported.stations[1].rework.to == "draft"

    yaml_file = dump_ofs(original, tmp_path / "factory.yaml", default_model="test")
    assert "x-pydantic-factory:" in yaml_file.read_text(encoding="utf-8")
    assert "ofs_version: '0.1'" in dumps_ofs(exported) or 'ofs_version: "0.1"' in dumps_ofs(
        exported
    )

    non_empty_gate = Gate("non_empty", "1", sample_non_empty_gate)
    reloaded = load_ofs(yaml_file, model=TestModel(), gates={"non_empty": non_empty_gate})
    assert reloaded.name == "release-notes"
    assert [s.name for s in reloaded.stations] == ["draft", "review"]
    assert reloaded.stations[0].gate is not None
    assert isinstance(reloaded.stations[1].approval, Checkpoint)
    assert reloaded.stations[1].approval.approvers == ("security",)
    assert reloaded.budget is not None and reloaded.budget.max_cost_usd == pytest.approx(1.25)


def test_export_ofs_preserves_multiple_methodologies_on_station_round_trip() -> None:
    from pydantic_ai_factory.methodologies import compound_learning, verification_before_completion

    drafter = Agent(
        "test",
        name="drafter",
        instructions="Draft with verification.",
        capabilities=[verification_before_completion(), compound_learning()],
    )
    original = Factory("multi-method", [station(drafter, name="draft")])
    exported = export_ofs(original, default_model="test")
    ext = exported.stations[0].x_pydantic_factory
    assert ext is not None
    assert ext.methodology is None
    assert ext.methodologies == ["verification_before_completion", "compound_learning"]

    reloaded = compile_ofs(exported, model=TestModel())
    re_exported = export_ofs(reloaded, default_model="test")
    assert re_exported.stations[0].x_pydantic_factory is not None
    assert re_exported.stations[0].x_pydantic_factory.methodologies == [
        "verification_before_completion",
        "compound_learning",
    ]


def test_export_ofs_preserves_instructions_provider_and_gate_identity() -> None:
    class _FakeProviderModel:
        model_id = "anthropic:claude-opus-5-5"
        model_name = "claude-opus-5-5"

    class _FakeEvidence:
        pass

    inline_gate: Gate[Any] = Gate(
        "non_empty",
        "1.0",
        lambda _a, _e: Verdict(judgement="passed", reasons=()),
    )
    evidence_gate: Gate[Any] = Gate(
        "needs_evidence",
        "1.0",
        sample_non_empty_gate,
        requires=(_FakeEvidence,),
    )
    agent: Any = Agent("test", name="writer", instructions="Write concisely.")
    agent._model = _FakeProviderModel()
    draft_st = station(agent, name="draft", gate=inline_gate)
    review_st = station(Agent("test", name="rev"), name="review", gate=evidence_gate)
    factory = Factory("export-check", [draft_st, review_st])

    spec = export_ofs(factory)
    assert spec.stations[0].worker.model == "anthropic:claude-opus-5-5"
    assert spec.stations[0].worker.instructions == "Write concisely."
    assert spec.stations[0].x_pydantic_factory is not None
    assert spec.stations[0].x_pydantic_factory.gate == "non_empty"
    assert spec.stations[1].x_pydantic_factory is not None
    assert spec.stations[1].x_pydantic_factory.gate == "needs_evidence"


def test_parse_ofs_rejects_invalid_version_or_missing_stations() -> None:
    with pytest.raises(OFSValidationError):
        parse_ofs_yaml("ofs_version: '9.9'\nname: bad\nstations: []\n")

    with pytest.raises(OFSValidationError):
        parse_ofs_yaml("- not-a-mapping\n")


def test_compile_ofs_raises_resolution_error_for_unknown_gate_or_methodology() -> None:
    bad_gate = parse_ofs_yaml(
        """
ofs_version: "0.1"
name: bad-gate
stations:
  - name: s1
    worker:
      name: w1
    x-pydantic-factory:
      gate: nonexistent_gate
"""
    )
    with pytest.raises(OFSResolutionError, match="nonexistent_gate"):
        compile_ofs(bad_gate, model=TestModel())

    bad_method = parse_ofs_yaml(
        """
ofs_version: "0.1"
name: bad-method
stations:
  - name: s1
    worker:
      name: w1
    x-pydantic-factory:
      methodology: nonexistent_methodology
"""
    )
    with pytest.raises(OFSResolutionError, match="nonexistent_methodology"):
        compile_ofs(bad_method, model=TestModel())
