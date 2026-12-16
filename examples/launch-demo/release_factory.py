"""Release Readiness Factory — the Pydantic AI Factory launch demo.

Demonstrates every core primitive in one ~170-line Python-first factory:

    triage -> parallel_audit (security_scan || perf_audit + deterministic Gate + Rework)
           -> release_plan (Human Checkpoint)
           -> publish (signed ReleaseVerdict)

Works live with Pydantic AI Gateway (``gateway/anthropic:claude-opus-5-5``) and Logfire
(``LOGFIRE_TOKEN``), or completely offline with ``offline_demo_model()`` for rehearsals and tests.
"""

from __future__ import annotations

import json
import os
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pydantic_ai_factory import (
    Artifact,
    Checkpoint,
    Evidence,
    Factory,
    Parallel,
    Rework,
    StationContext,
    Verdict,
    failed,
    gate,
    passed,
    station,
)

DEFAULT_DEMO_GOAL = (
    "v2.4.0 — Real-time Billing & Webhook Replay: adds idempotent Stripe webhook replay, "
    "streaming usage metering, and a zero-downtime Postgres index migration."
)
DEFAULT_DEMO_MODEL = "gateway/anthropic:claude-opus-5-5"


class ReleaseBrief(BaseModel):
    """Scoped release summary produced by the triage station."""

    version: str
    summary: str
    risk_level: Literal["low", "medium", "high"]
    affected_services: list[str] = Field(min_length=1)


class SecurityAudit(BaseModel):
    """Security review produced inside the parallel audit station."""

    secrets_redacted: bool
    auth_boundaries_verified: bool
    critical_findings: list[str] = Field(default_factory=list)
    notes: str


class PerfAudit(BaseModel):
    """Performance and rollback check produced inside the parallel audit station."""

    p99_regression_ms: int
    rollback_verified: bool
    migration_lock_safe: bool
    notes: str


class ReleasePlan(BaseModel):
    """Rollout checklist presented to a human reviewer at the checkpoint."""

    version: str
    rollout_steps: list[str] = Field(min_length=1)
    rollback_command: str
    release_notes: str


class ReleaseVerdict(BaseModel):
    """Final signed release record after human approval."""

    version: str
    status: Literal["approved_for_production"]
    summary: str
    audit_highlights: list[str] = Field(min_length=1)


def _coerce_security(raw: Any) -> SecurityAudit | None:
    if isinstance(raw, SecurityAudit):
        return raw
    if isinstance(raw, dict):
        return SecurityAudit.model_validate(raw)
    return None


def _coerce_perf(raw: Any) -> PerfAudit | None:
    if isinstance(raw, PerfAudit):
        return raw
    if isinstance(raw, dict):
        return PerfAudit.model_validate(raw)
    return None


@gate(name="release_audit_gate", version="1")
def release_audit_gate(output: Artifact[dict[str, Any]], evidence: Evidence) -> Verdict:
    """Deterministic Python gate: models produce evidence; Python decides the gate."""
    del evidence
    security = _coerce_security(output.payload.get("security_scan"))
    perf = _coerce_perf(output.payload.get("perf_audit"))
    reasons: list[str] = []

    if security is None:
        reasons.append("missing SecurityAudit from security_scan")
    else:
        if security.critical_findings:
            reasons.append(
                f"unresolved critical security findings: {'; '.join(security.critical_findings)}"
            )
        if not security.secrets_redacted:
            reasons.append("secrets redaction check failed — redact secrets before release")
        if not security.auth_boundaries_verified:
            reasons.append("auth boundaries must be verified before release")

    if perf is None:
        reasons.append("missing PerfAudit from perf_audit")
    else:
        if not perf.rollback_verified:
            reasons.append("rollback procedure has not been verified")
        if not perf.migration_lock_safe:
            reasons.append("database migration is not lock-safe")
        if perf.p99_regression_ms > 25:
            reasons.append(f"p99 latency regression {perf.p99_regression_ms}ms exceeds 25ms budget")

    if reasons:
        return failed("; ".join(reasons))
    return passed("security and performance audits meet production release policy")


def configure_logfire(service_name: str = "release-readiness-factory") -> bool:
    """Configure Logfire and instrument Pydantic AI when ``LOGFIRE_TOKEN`` is set."""
    if not os.environ.get("LOGFIRE_TOKEN"):
        return False
    try:
        import logfire
    except ImportError:
        return False
    logfire.configure(service_name=service_name, console=False)
    logfire.instrument_pydantic_ai()
    return True


def build_release_factory(model: Model | str = DEFAULT_DEMO_MODEL) -> Factory:
    """Build the Release Readiness Factory."""
    triage_agent = Agent(
        model,
        name="release_triager",
        output_type=ReleaseBrief,
        instructions=(
            "Extract the release version, concise summary, risk level, and affected services "
            "from the release goal."
        ),
    )
    security_agent = Agent(
        model,
        name="security_auditor",
        output_type=SecurityAudit,
        instructions=(
            "Audit the release for secret handling, auth boundaries, and critical security "
            "findings. If rework feedback lists a failing gate check, resolve it and explain how."
        ),
    )
    perf_agent = Agent(
        model,
        name="perf_auditor",
        output_type=PerfAudit,
        instructions=(
            "Evaluate p99 latency impact, database migration lock safety, and rollback readiness."
        ),
    )
    planner_agent = Agent(
        model,
        name="release_planner",
        output_type=ReleasePlan,
        instructions=(
            "Produce a clear staged rollout plan, a one-line rollback command, and crisp release "
            "notes incorporating the security and performance audit findings."
        ),
    )
    publisher_agent = Agent(
        model,
        name="release_publisher",
        output_type=ReleaseVerdict,
        instructions=(
            "Produce the final signed ReleaseVerdict summarising the approved rollout plan "
            "and key audit highlights."
        ),
    )

    @station
    async def triage(ctx: StationContext, goal: str) -> ReleaseBrief:
        return (await ctx.run_agent(triage_agent, goal)).output

    @station
    async def security_scan(ctx: StationContext, brief: ReleaseBrief) -> SecurityAudit:
        prompt = f"Audit release {brief.version} ({brief.risk_level} risk): {brief.summary}"
        if ctx.feedback is not None:
            reasons = "; ".join(ctx.feedback.reasons)
            prompt += f"\n\nPrevious gate failure (attempt {ctx.attempt}): {reasons}"
        return (await ctx.run_agent(security_agent, prompt)).output

    @station
    async def perf_audit(ctx: StationContext, brief: ReleaseBrief) -> PerfAudit:
        prompt = (
            f"Check latency, migration locks, and rollback safety for {brief.version} "
            f"across {', '.join(brief.affected_services)}: {brief.summary}"
        )
        return (await ctx.run_agent(perf_agent, prompt)).output

    parallel_audit = Parallel(
        "parallel_audit",
        (security_scan, perf_audit),
        gate=release_audit_gate,
    )

    @station(
        approval=Checkpoint(
            reason="Approve this release plan for production rollout?",
        )
    )
    async def release_plan(ctx: StationContext, audits: dict[str, Any]) -> ReleasePlan:
        security = _coerce_security(audits.get("security_scan"))
        perf = _coerce_perf(audits.get("perf_audit"))
        sec_notes = security.notes if security is not None else str(audits.get("security_scan"))
        perf_notes = (
            f"{perf.notes} (p99 +{perf.p99_regression_ms}ms)"
            if perf is not None
            else str(audits.get("perf_audit"))
        )
        prompt = (
            f"Create the production rollout plan.\nSecurity: {sec_notes}\nPerformance: {perf_notes}"
        )
        if ctx.feedback is not None:
            reasons = "; ".join(ctx.feedback.reasons)
            prompt += f"\n\nReviewer requested changes: {reasons}"
        return (await ctx.run_agent(planner_agent, prompt)).output

    @station
    async def publish(ctx: StationContext, plan: ReleasePlan) -> ReleaseVerdict:
        prompt = (
            f"Finalise release {plan.version} after human approval.\n"
            f"Rollout: {'; '.join(plan.rollout_steps)}\n"
            f"Notes: {plan.release_notes}"
        )
        return (await ctx.run_agent(publisher_agent, prompt)).output

    return Factory(
        "release-readiness",
        [triage, parallel_audit, release_plan, publish],
        rework=[
            Rework(station=parallel_audit, limit=2, on_limit="escalate"),
        ],
    )


def offline_demo_model() -> FunctionModel:
    """Scripted model that replays the full launch-demo arc with no API key.

    On ``security_scan`` attempt 1 it intentionally returns an unredacted webhook secret finding
    so the deterministic Python gate rejects the audit and ``Rework`` triggers attempt 2, which
    remediates the finding and passes.
    """

    def _respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = "\n".join(
            part.content
            for message in messages
            for part in message.parts
            if hasattr(part, "content") and isinstance(part.content, str)
        )
        output_tools = info.output_tools
        if not output_tools:
            return ModelResponse(parts=[TextPart("ok")])

        tool_name = output_tools[0].name
        schema = output_tools[0].parameters_json_schema
        title = schema.get("title", "")

        if title == "ReleaseBrief":
            payload: dict[str, Any] = {
                "version": "v2.4.0",
                "summary": (
                    "Idempotent Stripe webhook replay, streaming usage metering, "
                    "and zero-downtime Postgres index migration."
                ),
                "risk_level": "high",
                "affected_services": ["billing-api", "webhook-worker", "postgres-primary"],
            }
        elif title == "SecurityAudit":
            if "Previous gate failure" not in prompt:
                payload = {
                    "secrets_redacted": False,
                    "auth_boundaries_verified": True,
                    "critical_findings": [
                        "Stripe webhook signing secret logged in debug replay handler"
                    ],
                    "notes": "Found unredacted signing secret in replay debug logs.",
                }
            else:
                payload = {
                    "secrets_redacted": True,
                    "auth_boundaries_verified": True,
                    "critical_findings": [],
                    "notes": (
                        "Remediated: routed replay logger through SecretRedactor and "
                        "removed raw header dump; HMAC signature verification confirmed."
                    ),
                }
        elif title == "PerfAudit":
            payload = {
                "p99_regression_ms": 4,
                "rollback_verified": True,
                "migration_lock_safe": True,
                "notes": (
                    "CREATE INDEX CONCURRENTLY verified lock-free on staging; "
                    "p99 webhook ingest +4ms (well inside 25ms budget)."
                ),
            }
        elif title == "ReleasePlan":
            marker = "A person asked for changes to your last output.\n"
            if marker in prompt:
                latest_note = " ".join(
                    line.strip()
                    for line in prompt.rsplit(marker, maxsplit=1)[1].splitlines()
                    if line.strip()
                )
                extra_step = f"Apply reviewer note: {latest_note}"
            else:
                extra_step = "Canary 10% traffic for 10 minutes with Logfire p99 alert watching."
            payload = {
                "version": "v2.4.0",
                "rollout_steps": [
                    "Run concurrent Postgres index migration on billing-primary.",
                    "Deploy webhook-worker with redacted replay logging.",
                    extra_step,
                    "Promote billing-api to 100% and enable replay dashboard.",
                ],
                "rollback_command": "kubectl rollout undo deploy/billing-api deploy/webhook-worker",
                "release_notes": (
                    "v2.4.0 ships idempotent Stripe webhook replay and streaming usage metering "
                    "with verified secret redaction and lock-free DB migration."
                ),
            }
        else:
            payload = {
                "version": "v2.4.0",
                "status": "approved_for_production",
                "summary": (
                    "Release v2.4.0 approved after deterministic security/perf gate pass "
                    "and human checkpoint sign-off."
                ),
                "audit_highlights": [
                    "Deterministic gate caught unredacted webhook secret on attempt 1",
                    "Automatic Rework remediated the finding and passed on attempt 2",
                    "p99 latency +4ms, lock-free migration, rollback command verified",
                ],
            }

        return ModelResponse(
            parts=[ToolCallPart(tool_name=tool_name, args=json.dumps(payload))],
        )

    return FunctionModel(_respond)
