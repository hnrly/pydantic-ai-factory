"""Offline TestModel / FunctionModel tests for the four non-software AI Factory examples."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any, cast

from pydantic_ai import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import Declined, MemoryStore, Signal
from pydantic_ai_factory.methodologies import (
    AdversarialRefinement,
    CompartmentalizedReview,
    CompoundLearning,
    ElephantGoldfish,
    HoldoutVerification,
    VerificationBeforeCompletion,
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


def _output(info: AgentInfo, payload: dict[str, Any]) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, payload)])


def _output_props(info: AgentInfo) -> set[str]:
    if not info.output_tools:
        return set()
    raw = info.output_tools[0].parameters_json_schema.get("properties")
    if not isinstance(raw, dict):
        return set()
    return set(cast(dict[str, Any], raw).keys())


def test_investment_memo_factory_runs_parallel_diligence_goldfish_and_checkpoint() -> None:
    mod = _load_example("investment-memo-factory", "investment_memo_factory.py")

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del messages
        instr = info.instructions or ""
        props = _output_props(info)
        if "findings" in props:
            return _output(info, {"findings": []})
        if "check_size_usd" in props:
            return _output(
                info,
                {
                    "company": "Acme Robotics",
                    "thesis": "Category leader in warehouse picking with 140% NDR.",
                    "check_size_usd": 2_000_000,
                    "conviction": "strong_yes",
                    "risks": ["Hardware supply lead times"],
                    "verified_metrics": ["ARR $4.2M verified via Stripe export"],
                },
            )
        if "market" in instr.lower():
            return _output(
                info,
                {
                    "track": "market",
                    "key_signals": ["Bottom-up TAM exceeds $2B"],
                    "red_flags": ["Incumbent bundling"],
                },
            )
        return _output(
            info,
            {
                "track": "financial",
                "key_signals": ["140% net dollar retention"],
                "red_flags": [],
            },
        )

    factory = mod.build_investment_memo_factory(
        FunctionModel(respond),
        require_verification=False,
    )
    methods = factory.methodologies()["write_memo"]
    assert any(isinstance(m, ElephantGoldfish) for m in methods)
    assert any(isinstance(m, VerificationBeforeCompletion) for m in methods)

    store = MemoryStore()
    assert isinstance(factory.intake_sync([Signal("spam")], store=store), Declined)
    goal = factory.intake_sync(
        [
            Signal(
                mod.DealPitch(
                    company="Acme Robotics",
                    sector="Industrial AI",
                    arr_usd=4_200_000,
                    check_size_usd=2_000_000,
                    summary="Autonomous warehouse picking robots.",
                ),
                source="deal-flow",
            )
        ],
        store=store,
    )
    assert not isinstance(goal, Declined)

    waiting = factory.run_sync(goal, store=store)
    assert waiting.outcome == "waiting"
    assert waiting.waiting is not None and waiting.waiting.kind == "approval"
    assert waiting.waiting.approvers == ("investment-committee",)

    done = factory.resume_sync(waiting.approve(by="partner"), store=store)
    assert done.outcome == "passed"


def test_incident_response_factory_routes_p1_security_and_p3_standard(tmp_path: Path) -> None:
    mod = _load_example("incident-response-factory", "incident_response_factory.py")

    def make_model(*, severity: str, security: bool) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            del messages
            instr = info.instructions or ""
            if "Classify alert" in instr:
                return _output(
                    info,
                    {
                        "alert_id": "INC-7",
                        "severity": severity,
                        "security_related": security,
                        "suspected_root_cause": "Leaked API token" if security else "Cache expiry",
                        "blast_radius": "Auth API" if security else "Read replica",
                    },
                )
            if "Review" in instr or "Stage:" in instr:
                return _output(info, {"findings": []})
            return _output(
                info,
                {
                    "alert_id": "INC-7",
                    "severity": severity,
                    "actions": ["Revoke token and rotate secrets" if security else "Warm cache"],
                    "rollback_steps": ["Restore prior key version" if security else "Revert TTL"],
                    "postmortem_lesson": "Enforce short-lived workload tokens.",
                },
            )

        return FunctionModel(respond)

    # P1 security alert -> routes to security_containment and pauses at Checkpoint.
    p1_factory = mod.build_incident_response_factory(
        make_model(severity="P1", security=True),
        lessons_dir=tmp_path / "lessons",
    )
    sec_methods = p1_factory.methodologies()["security_containment"]
    assert any(isinstance(m, CompartmentalizedReview) for m in sec_methods)
    assert any(isinstance(m, CompoundLearning) for m in sec_methods)

    store = MemoryStore()
    goal = p1_factory.intake_sync(
        [
            Signal(
                mod.AlertEvent(
                    alert_id="INC-7",
                    service="auth-api",
                    severity="P1",
                    security_related=True,
                    summary="Anomalous token usage from unknown ASN.",
                ),
                source="pagerduty",
            )
        ],
        store=store,
    )
    assert not isinstance(goal, Declined)
    p1_run = p1_factory.run_sync(goal, store=store)
    assert p1_run.outcome == "waiting"
    assert [step.station for step in p1_run.steps] == ["triage", "security_containment"]
    p1_done = p1_factory.resume_sync(p1_run.approve(by="commander"), store=store)
    assert p1_done.outcome == "passed"

    # P3 reliability alert -> routes to standard_remediation with no approval pause.
    p3_factory = mod.build_incident_response_factory(
        make_model(severity="P3", security=False),
        lessons_dir=tmp_path / "lessons",
    )
    p3_run = p3_factory.run_sync("P3 cache miss spike", store=MemoryStore())
    assert p3_run.outcome == "passed"
    assert [step.station for step in p3_run.steps] == ["triage", "standard_remediation"]


def test_content_engine_factory_runs_parallel_adversarial_and_holdout() -> None:
    mod = _load_example("content-engine-factory", "content_engine_factory.py")

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del messages
        instr = info.instructions or ""
        props = _output_props(info)
        if "blog_headline" in props:
            return _output(
                info,
                {
                    "product": "Pydantic AI Factory",
                    "tier": "tier1",
                    "blog_headline": "Composable AI Factories in Production",
                    "blog_body": "Proof: 1,400 offline deterministic tests pass in 60s.",
                    "social_posts": ["Proof: compose methodologies with | and run offline."],
                    "proof_points": ["Proof: 1,400 deterministic tests pass offline."],
                },
            )
        if "blog" in instr.lower():
            return _output(
                info,
                {
                    "channel": "blog",
                    "headline": "Composable AI Factories in Production",
                    "body": "Proof: 1,400 offline deterministic tests pass in 60s.",
                },
            )
        return _output(
            info,
            {
                "channel": "social",
                "headline": "Shipping composable AI factories",
                "body": "Proof: swap methodologies with | and test offline.",
            },
        )

    factory = mod.build_content_engine_factory(FunctionModel(respond))
    qa_methods = factory.methodologies()["brand_qa"]
    assert any(isinstance(m, AdversarialRefinement) for m in qa_methods)
    assert any(isinstance(m, HoldoutVerification) for m in qa_methods)

    store = MemoryStore()
    goal = factory.intake_sync(
        [
            Signal(
                mod.LaunchBrief(
                    product="Pydantic AI Factory",
                    tier="tier1",
                    key_proof="1,400 deterministic offline tests",
                    audience="Python AI engineers",
                ),
                source="gtm",
            )
        ],
        store=store,
    )
    assert not isinstance(goal, Declined)

    waiting = factory.run_sync(goal, store=store)
    assert waiting.outcome == "waiting"
    assert waiting.waiting is not None and waiting.waiting.approvers == ("head-of-marketing",)
    done = factory.resume_sync(waiting.approve(by="cmo"), store=store)
    assert done.outcome == "passed"


def test_support_escalation_factory_routes_by_churn_risk_and_gates_credits(
    tmp_path: Path,
) -> None:
    mod = _load_example("support-escalation-factory", "support_escalation_factory.py")

    def make_model(*, churn_risk: str, arr_usd: int, credit_usd: int) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            del messages
            instr = info.instructions or ""
            if "Assess churn risk" in instr:
                return _output(
                    info,
                    {
                        "ticket_id": "SUP-101",
                        "customer": "Northwind Corp",
                        "arr_usd": arr_usd,
                        "churn_risk": churn_risk,
                        "root_issue": "Webhook delivery retries stalled",
                    },
                )
            return _output(
                info,
                {
                    "ticket_id": "SUP-101",
                    "reply": (
                        "We take full ownership of the webhook delay and have restored delivery."
                    ),
                    "credit_usd": credit_usd,
                    "follow_up_actions": ["Enable dead-letter alerts", "Review SLA report"],
                },
            )

        return FunctionModel(respond)

    # High ARR + $1,000 credit -> executive_save + Checkpoint pause.
    high_factory = mod.build_support_escalation_factory(
        make_model(churn_risk="high", arr_usd=120_000, credit_usd=1_000),
        lessons_dir=tmp_path / "lessons",
    )
    save_methods = high_factory.methodologies()["executive_save"]
    assert any(isinstance(m, HoldoutVerification) for m in save_methods)
    assert any(isinstance(m, CompoundLearning) for m in save_methods)

    store = MemoryStore()
    goal = high_factory.intake_sync(
        [
            Signal(
                mod.SupportTicket(
                    ticket_id="SUP-101",
                    customer="Northwind Corp",
                    arr_usd=120_000,
                    issue="Webhook retries stalled for 3 hours.",
                ),
                source="zendesk",
            )
        ],
        store=store,
    )
    assert not isinstance(goal, Declined)
    waiting = high_factory.run_sync(goal, store=store)
    assert waiting.outcome == "waiting"
    assert [step.station for step in waiting.steps] == ["assess_churn", "executive_save"]
    assert waiting.waiting is not None and waiting.waiting.approvers == ("head-of-cs",)
    done = high_factory.resume_sync(waiting.approve(by="vp-cs"), store=store)
    assert done.outcome == "passed"

    # Low ARR + $0 credit -> standard_resolution, passes without human pause.
    low_factory = mod.build_support_escalation_factory(
        make_model(churn_risk="low", arr_usd=5_000, credit_usd=0),
        lessons_dir=tmp_path / "lessons",
    )
    low_run = low_factory.run_sync("How do I rotate my webhook key?", store=MemoryStore())
    assert low_run.outcome == "passed"
    assert [step.station for step in low_run.steps] == ["assess_churn", "standard_resolution"]

    # Smoke-check factory construction with plain TestModel as well.
    smoke = mod.build_support_escalation_factory(TestModel())
    assert [s.name for s in smoke.stations] == [
        "assess_churn",
        "executive_save",
        "standard_resolution",
    ]
