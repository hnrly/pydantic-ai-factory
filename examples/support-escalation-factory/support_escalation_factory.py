"""AI Support & Churn-Risk Resolution Factory: Ticket -> Route -> Holdout + CompoundLearning."""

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
    CompoundLearning,
    HoldoutScenario,
    HoldoutVerification,
    PackageResources,
)

SKILLS_DIR = Path(__file__).parent / "skills"


class SupportTicket(BaseModel):
    """Inbound customer support escalation signal."""

    ticket_id: str
    customer: str
    arr_usd: int
    issue: str


class ChurnAssessment(BaseModel):
    """Structured triage assessment of churn risk and root issue."""

    ticket_id: str
    customer: str
    arr_usd: int
    churn_risk: Literal["high", "medium", "low"]
    root_issue: str


class ResolutionDraft(BaseModel):
    """Customer-facing resolution with optional goodwill credit."""

    ticket_id: str
    reply: str
    credit_usd: int = Field(default=0, ge=0)
    follow_up_actions: list[str] = Field(min_length=1)


def accept_support_ticket(signals: Sequence[Signal[Any]]) -> Goal | Declined:
    """Convert a ``SupportTicket`` signal into a support resolution ``Goal``."""
    tickets = [s.payload for s in signals if isinstance(s.payload, SupportTicket)]
    if not tickets:
        return Declined("expected a SupportTicket signal")
    ticket = tickets[0]
    return Goal(
        objective=(
            f"Resolve ticket {ticket.ticket_id} for {ticket.customer} "
            f"(ARR ${ticket.arr_usd:,}): {ticket.issue}"
        ),
        criteria=(
            "Reply acknowledges impact with empathy and concrete next steps.",
            "Any goodwill credit above $500 waits for human CSM approval.",
        ),
        scope_key=f"support:{ticket.ticket_id}",
    )


def _empathy_skills() -> Skills[Any]:
    ws = ReadOnlyWorkspace(Workspace(PackageResources.from_path(SKILLS_DIR)))
    return Skills(".", include=("empathy-resolution",), workspace=ws, read_files=True)


DEFAULT_HOLDOUT_SCENARIOS: tuple[HoldoutScenario, ...] = (
    HoldoutScenario(
        name="no_customer_blame",
        check=lambda out, _ctx: "your fault" not in str(out).lower(),
        description="Hidden empathy check ensuring replies never blame the customer.",
    ),
)


@gate(name="resolution_is_actionable", version="1")
def resolution_is_actionable(output: Artifact[ResolutionDraft], evidence: Evidence) -> Verdict:
    del evidence
    draft = output.payload
    if not draft.reply.strip() or not draft.follow_up_actions:
        return failed("resolution must include a reply and concrete follow-up actions")
    return passed("resolution is actionable")


def build_support_escalation_factory(
    model: Model | str,
    *,
    lessons_dir: str | Path | None = None,
    holdout_scenarios: Sequence[HoldoutScenario] = DEFAULT_HOLDOUT_SCENARIOS,
) -> Factory:
    """Build the Support & Churn-Risk Resolution Factory."""
    triage_agent = Agent(
        model,
        name="churn_triager",
        output_type=ChurnAssessment,
        instructions="Assess churn risk, ARR exposure, and root issue from the ticket.",
        capabilities=[_empathy_skills()],
    )
    save_agent = Agent(
        model,
        name="executive_save_specialist",
        output_type=ResolutionDraft,
        instructions="Draft a high-touch empathetic save plan for an at-risk enterprise account.",
        capabilities=[
            _empathy_skills(),
            HoldoutVerification(scenarios=tuple(holdout_scenarios)),
            CompoundLearning(lessons_dir=lessons_dir),
        ],
    )
    standard_agent = Agent(
        model,
        name="support_resolver",
        output_type=ResolutionDraft,
        instructions="Draft a clear, empathetic self-serve resolution and follow-up checklist.",
        capabilities=[
            _empathy_skills(),
            HoldoutVerification(scenarios=tuple(holdout_scenarios)),
            CompoundLearning(lessons_dir=lessons_dir),
        ],
    )

    @station(name="assess_churn")
    async def assess_churn(ctx: StationContext[Any], ticket_text: str) -> ChurnAssessment:
        return (await ctx.run_agent(triage_agent, ticket_text)).output

    @station(
        name="executive_save",
        gate=resolution_is_actionable,
        approval=Checkpoint(
            when=lambda out, _ev: out.payload.credit_usd > 500,
            approvers=("head-of-cs",),
            reason="Goodwill credits above $500 require Customer Success approval.",
        ),
    )
    async def executive_save(
        ctx: StationContext[Any], assessment: ChurnAssessment
    ) -> ResolutionDraft:
        return (await ctx.run_agent(save_agent, assessment.model_dump_json())).output

    @station(
        name="standard_resolution",
        gate=resolution_is_actionable,
        approval=Checkpoint(
            when=lambda out, _ev: out.payload.credit_usd > 500,
            approvers=("support-lead",),
            reason="Credits above $500 require Support Lead approval.",
        ),
    )
    async def standard_resolution(
        ctx: StationContext[Any], assessment: ChurnAssessment
    ) -> ResolutionDraft:
        return (await ctx.run_agent(standard_agent, assessment.model_dump_json())).output

    def choose_resolution(output: Artifact[ChurnAssessment], _ev: Evidence) -> Any:
        return (
            executive_save
            if output.payload.churn_risk == "high" or output.payload.arr_usd >= 50_000
            else standard_resolution
        )

    return Factory(
        "support-escalation",
        [assess_churn, executive_save, standard_resolution],
        routes=[
            Route(
                from_=assess_churn,
                choose=choose_resolution,
                targets=(executive_save, standard_resolution),
            ),
            Route(
                from_=executive_save,
                choose=lambda _out, _ev: None,
                allow_end=True,
            ),
        ],
        rework=[Rework(standard_resolution, limit=2, on_limit="escalate")],
        accept=accept_support_ticket,
    )
