"""Autonomous AI SRE / Security Triage Factory: Alert -> Route -> Review + CompoundLearning."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_ai.workspaces import ReadOnlyWorkspace, Workspace
from pydantic_ai_harness import Skills

from pydantic_ai_factory import (
    Artifact,
    Checkpoint,
    Declined,
    Evidence,
    Factory,
    Goal,
    Rework,
    Route,
    Signal,
    StationContext,
    Verdict,
    failed,
    gate,
    passed,
    station,
)
from pydantic_ai_factory.methodologies import (
    CompartmentalizedReview,
    CompoundLearning,
    PackageResources,
    ReviewStage,
)

SKILLS_DIR = Path(__file__).parent / "skills"


class AlertEvent(BaseModel):
    """Inbound observability or security alert signal."""

    alert_id: str
    service: str
    severity: Literal["P1", "P2", "P3"]
    security_related: bool = False
    summary: str


class TriageAssessment(BaseModel):
    """Structured triage decision produced by the first station."""

    alert_id: str
    severity: Literal["P1", "P2", "P3"]
    security_related: bool
    suspected_root_cause: str
    blast_radius: str


class IncidentPlan(BaseModel):
    """Actionable containment or remediation plan."""

    alert_id: str
    severity: Literal["P1", "P2", "P3"]
    actions: list[str] = Field(min_length=1)
    rollback_steps: list[str] = Field(min_length=1)
    postmortem_lesson: str


def accept_alert(signals: Sequence[Signal[Any]]) -> Goal | Declined:
    """Turn an ``AlertEvent`` signal into an incident response ``Goal``."""
    alerts = [s.payload for s in signals if isinstance(s.payload, AlertEvent)]
    if not alerts:
        return Declined("expected an AlertEvent signal")
    alert = alerts[0]
    return Goal(
        objective=(
            f"Triage {alert.severity} alert {alert.alert_id} on {alert.service} "
            f"(security={alert.security_related}): {alert.summary}"
        ),
        criteria=(
            "Severity and blast radius are assessed before taking action.",
            "Plan includes rollback steps and a captured postmortem lesson.",
        ),
        scope_key=f"incident:{alert.alert_id}",
    )


def _triage_skills() -> Skills[Any]:
    ws = ReadOnlyWorkspace(Workspace(PackageResources.from_path(SKILLS_DIR)))
    return Skills(".", include=("incident-triage",), workspace=ws, read_files=True)


@gate(name="plan_has_rollback", version="1")
def plan_has_rollback(output: Artifact[IncidentPlan], evidence: Evidence) -> Verdict:
    del evidence
    plan = output.payload
    if not plan.actions or not plan.rollback_steps:
        return failed("incident plan must include both actions and rollback steps")
    return passed("incident plan verified")


def build_incident_response_factory(
    model: Model | str,
    *,
    lessons_dir: str | Path | None = None,
    reviewer_model: Model | str | None = None,
) -> Factory:
    """Build the Incident Response Factory with Route, Review, and CompoundLearning."""
    triage_agent = Agent(
        model,
        name="triage_sre",
        output_type=TriageAssessment,
        instructions="Classify alert severity, security impact, root cause, and blast radius.",
        capabilities=[_triage_skills()],
    )
    security_review = CompartmentalizedReview(
        model=reviewer_model or model,
        stages=(
            ReviewStage(
                "containment_safety",
                "Verify containment stops active exposure without causing cascading outage.",
            ),
        ),
    )
    security_agent = Agent(
        model,
        name="security_responder",
        output_type=IncidentPlan,
        instructions="Produce an immediate security containment and rollback plan.",
        capabilities=[_triage_skills(), security_review, CompoundLearning(lessons_dir=lessons_dir)],
    )
    remediation_agent = Agent(
        model,
        name="reliability_responder",
        output_type=IncidentPlan,
        instructions="Produce a safe service remediation, rollback, and postmortem lesson.",
        capabilities=[_triage_skills(), CompoundLearning(lessons_dir=lessons_dir)],
    )

    @station(name="triage")
    async def triage(ctx: StationContext[Any], alert_text: str) -> TriageAssessment:
        return (await ctx.run_agent(triage_agent, alert_text)).output

    @station(
        name="security_containment",
        gate=plan_has_rollback,
        approval=Checkpoint(
            when=lambda out, _ev: out.payload.severity == "P1",
            approvers=("incident-commander", "security-oncall"),
            reason="P1 security containment requires Incident Commander approval.",
        ),
    )
    async def security_containment(
        ctx: StationContext[Any], assessment: TriageAssessment
    ) -> IncidentPlan:
        plan = (await ctx.run_agent(security_agent, assessment.model_dump_json())).output
        return plan.model_copy(update={"severity": assessment.severity})

    @station(
        name="standard_remediation",
        gate=plan_has_rollback,
        approval=Checkpoint(
            when=lambda out, _ev: out.payload.severity == "P1",
            approvers=("incident-commander",),
            reason="P1 remediation requires Incident Commander approval.",
        ),
    )
    async def standard_remediation(
        ctx: StationContext[Any], assessment: TriageAssessment
    ) -> IncidentPlan:
        plan = (await ctx.run_agent(remediation_agent, assessment.model_dump_json())).output
        return plan.model_copy(update={"severity": assessment.severity})

    def choose_track(output: Artifact[TriageAssessment], _ev: Evidence) -> Any:
        return (
            security_containment
            if output.payload.security_related or output.payload.severity == "P1"
            else standard_remediation
        )

    return Factory(
        "incident-response",
        [triage, security_containment, standard_remediation],
        routes=[
            Route(
                from_=triage,
                choose=choose_track,
                targets=(security_containment, standard_remediation),
            ),
            Route(
                from_=security_containment,
                choose=lambda _out, _ev: None,
                allow_end=True,
            ),
        ],
        rework=[Rework(standard_remediation, limit=2, on_limit="escalate")],
        accept=accept_alert,
    )
