"""AI VC / Diligence Memo Factory: DealPitch -> Parallel diligence -> ElephantGoldfish memo."""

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
    Parallel,
    Rework,
    Signal,
    StationContext,
    Verdict,
    failed,
    gate,
    passed,
    station,
)
from pydantic_ai_factory.methodologies import (
    ElephantGoldfish,
    Goldfish,
    PackageResources,
    VerificationBeforeCompletion,
)

SKILLS_DIR = Path(__file__).parent / "skills"


class DealPitch(BaseModel):
    """Inbound startup pitch signal."""

    company: str
    sector: str
    arr_usd: int
    check_size_usd: int
    summary: str


class DiligenceTrack(BaseModel):
    """Findings from one parallel diligence branch."""

    track: str
    key_signals: list[str] = Field(min_length=1)
    red_flags: list[str] = Field(default_factory=list)
    brief: str = ""


class InvestmentMemo(BaseModel):
    """Partner-ready investment committee memo."""

    company: str
    thesis: str
    check_size_usd: int
    conviction: Literal["strong_yes", "yes", "pass"]
    risks: list[str] = Field(min_length=1)
    verified_metrics: list[str] = Field(default_factory=list)


def accept_deal_pitch(signals: Sequence[Signal[Any]]) -> Goal | Declined:
    """Accept inbound ``DealPitch`` signals; decline non-pitch noise."""
    pitches = [s.payload for s in signals if isinstance(s.payload, DealPitch)]
    if not pitches:
        return Declined("expected a DealPitch signal")
    pitch = pitches[0]
    return Goal(
        objective=(
            f"Diligence {pitch.company} ({pitch.sector}, ARR ${pitch.arr_usd:,}, "
            f"check ${pitch.check_size_usd:,}): {pitch.summary}"
        ),
        criteria=(
            "Market and financial diligence tracks both complete.",
            "Memo thesis, risks, and verified metrics survive skeptical review.",
        ),
        scope_key=f"deal:{pitch.company.lower()}",
    )


def _diligence_skills() -> Skills[Any]:
    ws = ReadOnlyWorkspace(Workspace(PackageResources.from_path(SKILLS_DIR)))
    return Skills(".", include=("diligence-memo",), workspace=ws, read_files=True)


@gate(name="memo_is_grounded", version="1")
def memo_is_grounded(output: Artifact[InvestmentMemo], evidence: Evidence) -> Verdict:
    del evidence
    memo = output.payload
    if not memo.thesis.strip():
        return failed("memo thesis is empty")
    if memo.conviction != "pass" and not memo.verified_metrics:
        return failed("positive conviction requires verified metrics")
    return passed("memo is grounded")


def build_investment_memo_factory(
    model: Model | str,
    *,
    reviewer_model: Model | str | None = None,
    require_verification: bool = True,
) -> Factory:
    """Build the Investment Memo Factory with Parallel diligence + ElephantGoldfish."""
    market_agent = Agent(
        model,
        name="market_analyst",
        output_type=DiligenceTrack,
        instructions="Assess market size, timing, and competitive moat for the deal.",
        capabilities=[_diligence_skills()],
    )
    finance_agent = Agent(
        model,
        name="financial_analyst",
        output_type=DiligenceTrack,
        instructions="Assess ARR quality, unit economics, and burn multiple.",
        capabilities=[_diligence_skills()],
    )
    memo_goldfish = (
        Goldfish(
            "skeptic",
            "critique",
            "Challenge unit economics, TAM claims, and unverified growth.",
        ),
        Goldfish(
            "operator",
            "readiness",
            "Challenge go-to-market execution and hiring risks.",
        ),
    )
    memo_agent = Agent(
        model,
        name="memo_partner",
        output_type=InvestmentMemo,
        instructions="Synthesise diligence tracks into a concise partner investment memo.",
        capabilities=[
            _diligence_skills(),
            ElephantGoldfish(
                goldfish=memo_goldfish,
                rounds=2,
                clean_rounds=1,
                model=reviewer_model or model,
            ),
            VerificationBeforeCompletion(require_verification=require_verification),
        ],
    )

    @station(name="market_diligence")
    async def market_diligence(ctx: StationContext[Any], brief: str) -> DiligenceTrack:
        track = (await ctx.run_agent(market_agent, brief)).output
        return track.model_copy(update={"brief": brief})

    @station(name="financial_diligence")
    async def financial_diligence(ctx: StationContext[Any], brief: str) -> DiligenceTrack:
        track = (await ctx.run_agent(finance_agent, brief)).output
        return track.model_copy(update={"brief": brief})

    diligence = Parallel("diligence", [market_diligence, financial_diligence])

    @station(
        name="write_memo",
        gate=memo_is_grounded,
        approval=Checkpoint(
            when=lambda out, _ev: (
                out.payload.check_size_usd >= 1_000_000 and out.payload.conviction != "pass"
            ),
            approvers=("investment-committee",),
            reason="Checks of $1M+ require Investment Committee sign-off.",
        ),
    )
    async def write_memo(ctx: StationContext[Any], tracks: dict[str, Any]) -> InvestmentMemo:
        pitch_text = next(
            (str(t.brief) for t in tracks.values() if isinstance(t, DiligenceTrack) and t.brief),
            "",
        )
        return (
            await ctx.run_agent(
                memo_agent,
                f"Deal brief:\n{pitch_text}\n\nDiligence tracks:\n{tracks}",
            )
        ).output

    return Factory(
        "investment-memo",
        [diligence, write_memo],
        rework=[Rework(write_memo, limit=2, on_limit="escalate")],
        accept=accept_deal_pitch,
    )
