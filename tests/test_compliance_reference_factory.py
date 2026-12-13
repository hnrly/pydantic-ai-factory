"""Runnable tests for the non-software Compliance Review reference factory."""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import MemoryStore

_EXAMPLE_FILE = (
    Path(__file__).resolve().parent.parent
    / "examples"
    / "compliance-review"
    / "compliance_factory.py"
)


def _load_example_module() -> Any:
    spec = importlib.util.spec_from_file_location("compliance_factory", _EXAMPLE_FILE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_compliance_reference_factory_imports_zero_software_domain_packages() -> None:
    tree = ast.parse(_EXAMPLE_FILE.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)

    assert not any("pydantic_ai_factory_software" in name for name in imported)
    assert any(name == "pydantic_ai_factory" for name in imported)


@pytest.mark.anyio
async def test_compliance_reference_factory_passes_clean_document_end_to_end() -> None:
    mod = _load_example_module()
    brief = mod.ComplianceBrief(
        document_id="DOC-2026-01",
        title="Q4 Product Launch Announcement",
        body="Includes forward-looking risk disclosure and data privacy notice.",
        required_disclosures=("risk_disclosure", "privacy_notice"),
    )

    assessor_model = TestModel(
        custom_output_args={
            "document_id": "DOC-2026-01",
            "checked_disclosures": ["risk_disclosure", "privacy_notice"],
            "findings": [],
            "risk_tier": "low",
            "summary": "All required disclosures are present and accurate.",
        },
        call_tools=[],
    )
    reviewer_model = TestModel(
        custom_output_args={
            "document_id": "DOC-2026-01",
            "approved": True,
            "risk_tier": "low",
            "finding_count": 0,
            "sign_off_notes": "Cleared for external release.",
        },
        call_tools=[],
    )

    factory = mod.build_compliance_factory(
        assessor_model=assessor_model,
        reviewer_model=reviewer_model,
        require_human_sign_off=False,
    )
    run = await factory.run(brief, store=MemoryStore())

    assert run.outcome == "passed"
    assert isinstance(run.output, mod.ComplianceDecision)
    assert run.output.approved is True
    assert run.output.document_id == "DOC-2026-01"


@pytest.mark.anyio
async def test_compliance_reference_factory_reworks_blocking_finding_and_supports_checkpoint() -> (
    None
):
    mod = _load_example_module()
    brief = mod.ComplianceBrief(
        document_id="DOC-2026-02",
        title="Enterprise Pricing Policy",
        body="Updated pricing terms.",
        required_disclosures=("fee_schedule",),
    )

    attempts = 0

    def assessor_fn(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal attempts
        attempts += 1
        tool_name = info.output_tools[0].name
        if attempts == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name=tool_name,
                        args={
                            "document_id": "DOC-2026-02",
                            "checked_disclosures": ["fee_schedule"],
                            "findings": [
                                {
                                    "code": "DISC-001",
                                    "severity": "blocking",
                                    "clause": "Section 4.2",
                                    "detail": "Missing fee schedule disclosure.",
                                }
                            ],
                            "risk_tier": "high",
                            "summary": "Blocking disclosure omission detected on first pass.",
                        },
                    )
                ]
            )
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=tool_name,
                    args={
                        "document_id": "DOC-2026-02",
                        "checked_disclosures": ["fee_schedule"],
                        "findings": [
                            {
                                "code": "DISC-002",
                                "severity": "info",
                                "clause": "Section 4.2",
                                "detail": "Fee schedule verified after remediation.",
                            }
                        ],
                        "risk_tier": "medium",
                        "summary": "Fee schedule disclosure verified with zero blocking findings.",
                    },
                )
            ]
        )

    reviewer_model = TestModel(
        custom_output_args={
            "document_id": "DOC-2026-02",
            "approved": True,
            "risk_tier": "medium",
            "finding_count": 1,
            "sign_off_notes": "Approved after fee schedule remediation.",
        },
        call_tools=[],
    )

    store = MemoryStore()
    factory = mod.build_compliance_factory(
        assessor_model=FunctionModel(assessor_fn),
        reviewer_model=reviewer_model,
        require_human_sign_off=True,
    )

    paused = await factory.run(brief, store=store)
    assert attempts == 2
    assert paused.outcome == "waiting"
    assert paused.waiting is not None

    resumed = await factory.resume(
        paused.approve(by="compliance-officer", note="Verified."),
        store=store,
    )
    assert resumed.outcome == "passed"
    assert isinstance(resumed.output, mod.ComplianceDecision)
    assert resumed.output.approved is True


@pytest.mark.anyio
async def test_compliance_reference_factory_rejects_unchecked_required_disclosures() -> None:
    mod = _load_example_module()
    brief = mod.ComplianceBrief(
        document_id="DOC-2026-03",
        title="Missing Disclosure Test",
        body="Draft announcement.",
        required_disclosures=("risk_disclosure", "privacy_notice"),
    )
    assessor_model = TestModel(
        custom_output_args={
            "document_id": "DOC-2026-03",
            "checked_disclosures": ["risk_disclosure"],
            "findings": [],
            "risk_tier": "low",
            "summary": "Only checked one disclosure.",
        },
        call_tools=[],
    )
    reviewer_model = TestModel(
        custom_output_args={
            "document_id": "DOC-2026-03",
            "approved": True,
            "risk_tier": "low",
            "finding_count": 0,
            "sign_off_notes": "Should never be reached.",
        },
        call_tools=[],
    )
    factory = mod.build_compliance_factory(
        assessor_model=assessor_model,
        reviewer_model=reviewer_model,
    )
    run = await factory.run(brief, store=MemoryStore())
    assert run.outcome == "failed"
    assert run.steps[-1].decision is not None
    assert any("privacy_notice" in reason for reason in run.steps[-1].decision.reasons)


@pytest.mark.anyio
async def test_compliance_reference_factory_pins_document_id_risk_tier_and_finding_count() -> None:
    mod = _load_example_module()
    brief = mod.ComplianceBrief(
        document_id="DOC-REAL-99",
        title="Pinned Identity Test",
        body="Body text.",
        required_disclosures=("risk_disclosure",),
    )
    assessor_model = TestModel(
        custom_output_args={
            "document_id": "WRONG-DOC",
            "checked_disclosures": ["risk_disclosure"],
            "findings": [
                {
                    "code": "WARN-1",
                    "severity": "warning",
                    "clause": "Section 1",
                    "detail": "Minor wording note.",
                }
            ],
            "risk_tier": "medium",
            "summary": "One non-blocking warning noted during review.",
        },
        call_tools=[],
    )
    reviewer_model = TestModel(
        custom_output_args={
            "document_id": "ANOTHER-WRONG-DOC",
            "approved": True,
            "risk_tier": "low",
            "finding_count": 0,
            "sign_off_notes": "Cleared with note.",
        },
        call_tools=[],
    )
    factory = mod.build_compliance_factory(
        assessor_model=assessor_model,
        reviewer_model=reviewer_model,
    )
    run = await factory.run(brief, store=MemoryStore())
    assert run.outcome == "passed"
    assert isinstance(run.output, mod.ComplianceDecision)
    assert run.output.document_id == "DOC-REAL-99"
    assert run.output.risk_tier == "medium"
    assert run.output.finding_count == 1
