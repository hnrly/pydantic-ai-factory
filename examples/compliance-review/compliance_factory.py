"""Non-software Compliance Review reference factory.

Demonstrates that the generic ``pydantic-ai-factory`` core and Pydantic AI are sufficient
to build a full multi-station domain factory with typed contracts, methodologies,
plain-code gates, and human checkpoints — without importing ``pydantic-ai-factory-software``
or modifying the core.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent
from pydantic_ai.models import Model

from pydantic_ai_factory import (
    Artifact,
    Checkpoint,
    Evidence,
    Factory,
    Gate,
    Rework,
    StationContext,
    Verdict,
    failed,
    passed,
    station,
)
from pydantic_ai_factory.methodologies import HoldoutScenario, HoldoutVerification

RiskTier = Literal["low", "medium", "high"]
FindingSeverity = Literal["info", "warning", "blocking"]


class _ComplianceModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ComplianceBrief(_ComplianceModel):
    """Input document submitted for compliance review."""

    document_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    body: str = Field(min_length=1)
    required_disclosures: tuple[str, ...] = ()


class ComplianceFinding(_ComplianceModel):
    """One policy finding raised during compliance assessment."""

    code: str = Field(min_length=1)
    severity: FindingSeverity
    clause: str = Field(min_length=1)
    detail: str = Field(min_length=1)


class PolicyAssessment(_ComplianceModel):
    """Structured output of the assessment station."""

    document_id: str = Field(min_length=1)
    required_disclosures: tuple[str, ...] = ()
    checked_disclosures: tuple[str, ...] = ()
    findings: tuple[ComplianceFinding, ...] = ()
    risk_tier: RiskTier = "low"
    summary: str = Field(min_length=1)


class ComplianceDecision(_ComplianceModel):
    """Final sign-off record emitted by the compliance review factory."""

    document_id: str = Field(min_length=1)
    approved: bool
    risk_tier: RiskTier
    finding_count: int = Field(ge=0)
    sign_off_notes: str = Field(min_length=1)


def _check_zero_blocking(
    artifact: Artifact[PolicyAssessment],
    _evidence: Evidence,
) -> Verdict:
    assessment = artifact.payload
    checked = set(assessment.checked_disclosures)
    missing = [d for d in assessment.required_disclosures if d not in checked]
    if missing:
        return failed(f"required disclosure(s) not checked: {', '.join(missing)}")
    blocking = [f for f in assessment.findings if f.severity == "blocking"]
    if blocking:
        codes = ", ".join(f.code for f in blocking)
        return failed(f"blocking compliance finding(s) remain: {codes}")
    return passed(f"zero blocking findings ({len(assessment.findings)} non-blocking)")


def build_compliance_factory(
    *,
    assessor_model: Model | str = "anthropic:claude-sonnet-4-6",
    reviewer_model: Model | str = "anthropic:claude-sonnet-4-6",
    require_human_sign_off: bool = False,
) -> Factory:
    """Construct a runnable Compliance Review factory using only core primitives."""
    holdout = HoldoutVerification(
        scenarios=(
            HoldoutScenario(
                name="summary_is_substantive",
                check=lambda out, _ctx: (
                    isinstance(out, PolicyAssessment) and len(out.summary.strip()) >= 10
                ),
            ),
        ),
        max_model_retries=1,
    )

    assessor: Agent[None, PolicyAssessment] = Agent(
        assessor_model,
        name="compliance-assessor",
        output_type=PolicyAssessment,
        instructions=(
            "Assess the submitted document against required disclosures and regulatory clauses. "
            "List every checked disclosure and classify each finding as info, warning, or blocking."
        ),
        capabilities=[holdout],
    )

    reviewer: Agent[None, ComplianceDecision] = Agent(
        reviewer_model,
        name="compliance-reviewer",
        output_type=ComplianceDecision,
        instructions=(
            "Review the PolicyAssessment and issue a final ComplianceDecision with clear "
            "sign-off notes."
        ),
    )

    @station(
        gate=Gate(name="zero_blocking_findings", version="1", check=_check_zero_blocking),
    )
    async def assess(ctx: StationContext, brief: ComplianceBrief) -> PolicyAssessment:
        prompt = (
            f"Document {brief.document_id}: {brief.title}\n"
            f"Required disclosures: {', '.join(brief.required_disclosures) or 'none'}\n\n"
            f"{brief.body}"
        )
        result = await ctx.run_agent(assessor, prompt)
        return result.output.model_copy(
            update={
                "document_id": brief.document_id,
                "required_disclosures": brief.required_disclosures,
            }
        )

    approval: bool | Checkpoint = (
        Checkpoint(
            approvers=("compliance_officer",),
            reason="Compliance officer sign-off required before publication",
        )
        if require_human_sign_off
        else False
    )

    @station(approval=approval)
    async def sign_off(
        ctx: StationContext,
        assessment: PolicyAssessment,
    ) -> ComplianceDecision:
        prompt = (
            f"Issue final compliance decision for {assessment.document_id} "
            f"(risk={assessment.risk_tier}, findings={len(assessment.findings)}): "
            f"{assessment.summary}"
        )
        result = await ctx.run_agent(reviewer, prompt)
        return result.output.model_copy(
            update={
                "document_id": assessment.document_id,
                "risk_tier": assessment.risk_tier,
                "finding_count": len(assessment.findings),
            }
        )

    return Factory(
        name="compliance-review",
        stations=(assess, sign_off),
        rework=(Rework(station=assess, limit=2),),
    )
