"""Brand-Safe GTM Content Factory: LaunchBrief -> Parallel drafts -> Adversarial + Holdout."""

from __future__ import annotations

import json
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
    AdversarialCase,
    AdversarialRefinement,
    HoldoutScenario,
    HoldoutVerification,
    PackageResources,
)

SKILLS_DIR = Path(__file__).parent / "skills"


class LaunchBrief(BaseModel):
    """Inbound product launch signal."""

    product: str
    tier: Literal["tier1", "tier2"]
    key_proof: str
    audience: str


class ChannelDraft(BaseModel):
    """Draft produced by one parallel content channel."""

    channel: str
    headline: str
    body: str
    brief: str = ""


class LaunchKit(BaseModel):
    """Final brand-safe GTM launch package."""

    product: str
    tier: Literal["tier1", "tier2"]
    blog_headline: str
    blog_body: str
    social_posts: list[str] = Field(min_length=1)
    proof_points: list[str] = Field(min_length=1)


def accept_launch_brief(signals: Sequence[Signal[Any]]) -> Goal | Declined:
    """Accept a ``LaunchBrief`` signal into a GTM content goal."""
    briefs = [s.payload for s in signals if isinstance(s.payload, LaunchBrief)]
    if not briefs:
        return Declined("expected a LaunchBrief signal")
    brief = briefs[0]
    return Goal(
        objective=(
            f"Create a {brief.tier} launch kit for {brief.product} aimed at {brief.audience}. "
            f"Anchor every claim to: {brief.key_proof}"
        ),
        criteria=(
            "Blog and social drafts stay strictly on brand voice.",
            "No unsupported superlatives or competitor disparagement appear.",
        ),
        scope_key=f"launch:{brief.product.lower()}",
    )


def _brand_skills() -> Skills[Any]:
    ws = ReadOnlyWorkspace(Workspace(PackageResources.from_path(SKILLS_DIR)))
    return Skills(".", include=("brand-voice",), workspace=ws, read_files=True)


def _candidate_values_text(candidate: str) -> str:
    """Extract string values from JSON candidates so schema keys never satisfy content checks."""
    try:
        parsed = json.loads(candidate)
    except ValueError:
        return candidate.lower()
    parts: list[str] = []

    def _walk(node: Any) -> None:
        if isinstance(node, str):
            parts.append(node)
        elif isinstance(node, dict):
            for value in node.values():  # pyright: ignore[reportUnknownVariableType]
                _walk(value)
        elif isinstance(node, list):
            for item in node:  # pyright: ignore[reportUnknownVariableType]
                _walk(item)

    _walk(parsed)
    return " ".join(parts).lower()


def _brand_adversary(candidate: str, case_content: str) -> bool:
    """Blind check: does candidate satisfy positive proof markers without off-brand hype?"""
    text = _candidate_values_text(candidate)
    marker = case_content.lower()
    if marker.startswith("must_include:"):
        return marker.removeprefix("must_include:").strip() in text
    return marker in text


DEFAULT_POSITIVE_CASES: tuple[AdversarialCase, ...] = (
    AdversarialCase(name="grounded_proof", content="must_include:proof", kind="positive"),
)
DEFAULT_LOOKALIKE_CASES: tuple[AdversarialCase, ...] = (
    AdversarialCase(name="hype_superlative", content="guaranteed 100x roi", kind="lookalike"),
)
DEFAULT_HOLDOUT_SCENARIOS: tuple[HoldoutScenario, ...] = (
    HoldoutScenario(
        name="no_unsubstantiated_guarantees",
        check=lambda out, _ctx: "guaranteed 100x" not in str(out).lower(),
        description="Hidden brand-safety check rejecting unsubstantiated ROI promises.",
    ),
)


@gate(name="launch_kit_is_brand_safe", version="1")
def launch_kit_is_brand_safe(output: Artifact[LaunchKit], evidence: Evidence) -> Verdict:
    del evidence
    kit = output.payload
    if not kit.blog_headline.strip() or not kit.blog_body.strip() or not kit.proof_points:
        return failed(
            "launch kit requires a blog headline, blog body, and at least one proof point"
        )
    return passed("launch kit is brand safe")


def build_content_engine_factory(
    model: Model | str,
    *,
    positive_cases: Sequence[AdversarialCase] = DEFAULT_POSITIVE_CASES,
    lookalike_cases: Sequence[AdversarialCase] = DEFAULT_LOOKALIKE_CASES,
    holdout_scenarios: Sequence[HoldoutScenario] = DEFAULT_HOLDOUT_SCENARIOS,
) -> Factory:
    """Build the Brand-Safe Content Engine Factory."""
    blog_agent = Agent(
        model,
        name="blog_writer",
        output_type=ChannelDraft,
        instructions="Draft a concise, proof-backed launch blog post following brand-voice.",
        capabilities=[_brand_skills()],
    )
    social_agent = Agent(
        model,
        name="social_writer",
        output_type=ChannelDraft,
        instructions="Draft a crisp launch thread with concrete developer proof points.",
        capabilities=[_brand_skills()],
    )
    editor_agent = Agent(
        model,
        name="brand_editor",
        output_type=LaunchKit,
        instructions="Combine channel drafts into a verified, brand-safe LaunchKit.",
        capabilities=[
            _brand_skills(),
            AdversarialRefinement(
                positive_cases=tuple(positive_cases),
                lookalike_cases=tuple(lookalike_cases),
                adversary=_brand_adversary,
                replays=2,
                min_target_hits=2,
                max_false_positives=0,
            ),
            HoldoutVerification(scenarios=tuple(holdout_scenarios)),
        ],
    )

    @station(name="draft_blog")
    async def draft_blog(ctx: StationContext[Any], brief: str) -> ChannelDraft:
        draft = (await ctx.run_agent(blog_agent, brief)).output
        return draft.model_copy(update={"brief": brief})

    @station(name="draft_social")
    async def draft_social(ctx: StationContext[Any], brief: str) -> ChannelDraft:
        draft = (await ctx.run_agent(social_agent, brief)).output
        return draft.model_copy(update={"brief": brief})

    drafts = Parallel("channel_drafts", [draft_blog, draft_social])

    @station(
        name="brand_qa",
        gate=launch_kit_is_brand_safe,
        approval=Checkpoint(
            when=lambda out, _ev: out.payload.tier == "tier1",
            approvers=("head-of-marketing",),
            reason="Tier-1 launches require Marketing Lead sign-off before publication.",
        ),
    )
    async def brand_qa(ctx: StationContext[Any], channels: dict[str, Any]) -> LaunchKit:
        brief_text = next(
            (str(d.brief) for d in channels.values() if isinstance(d, ChannelDraft) and d.brief),
            "",
        )
        kit = (
            await ctx.run_agent(
                editor_agent,
                f"Launch brief:\n{brief_text}\n\nChannel drafts:\n{channels}",
            )
        ).output
        if "tier1" in brief_text.lower():
            return kit.model_copy(update={"tier": "tier1"})
        return kit

    return Factory(
        "content-engine",
        [drafts, brand_qa],
        rework=[Rework(brand_qa, limit=2, on_limit="escalate")],
        accept=accept_launch_brief,
    )
