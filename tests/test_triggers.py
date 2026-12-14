"""Tests for pydantic_ai_factory.triggers (Webhook, Cron, GitHub, Slack, and FastAPI router)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pydantic_ai_factory import (
    Declined,
    Factory,
    MemoryStore,
    Mission,
    Signal,
    StationContext,
    station,
)
from pydantic_ai_factory.serve import SQLiteDispatcher
from pydantic_ai_factory.triggers import (
    CronEvent,
    CronSchedule,
    CronTrigger,
    GitHubEvent,
    GitHubTrigger,
    SlackChallenge,
    SlackEvent,
    SlackTrigger,
    TriggerError,
    TriggerSignatureError,
    WebhookEvent,
    WebhookTrigger,
    github_mission,
    slack_mission,
    trigger_router,
)


def _echo_factory() -> Factory:
    @station
    async def echo(ctx: StationContext, mission: Mission) -> str:
        return f"handled: {mission.objective}"

    def accept(signals: Sequence[Signal[Any]]) -> Mission | Declined:
        first = signals[0].payload
        if isinstance(first, WebhookEvent):
            if first.payload.get("skip"):
                return Declined("explicitly skipped")
            return Mission(f"webhook: {first.payload.get('text', '')}")
        if isinstance(first, CronEvent):
            return Mission(f"cron {first.trigger} @ {first.scheduled_for.isoformat()}")
        if isinstance(first, GitHubEvent):
            return github_mission(signals[0])
        if isinstance(first, SlackEvent):
            return slack_mission(signals[0])
        return Declined("unsupported signal")

    return Factory("intake-demo", [echo], accept=accept)


def _sign_hmac(body: bytes, secret: str, prefix: str = "sha256=") -> str:
    return prefix + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _sign_slack(body: bytes, timestamp: int, secret: str) -> str:
    base = f"v0:{timestamp}:".encode() + body
    return "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()


@pytest.mark.anyio
async def test_webhook_trigger_verifies_hmac_and_delivers_signal_to_factory_intake() -> None:
    factory = _echo_factory()
    store = MemoryStore()
    trigger = WebhookTrigger(name="alerts", secret="top-secret")
    body = json.dumps({"text": "disk full"}).encode()
    headers = {
        "X-Hub-Signature-256": _sign_hmac(body, "top-secret"),
        "X-Event-Type": "alert.fired",
        "X-Delivery-Id": "del-1",
    }

    result = await trigger.handle(body, headers, factory=factory, store=store, start_run=True)

    assert result.status == "accepted"
    assert isinstance(result.decision, Mission)
    assert result.decision.objective == "webhook: disk full"
    assert result.signal is not None
    assert result.signal.source == "webhook:alerts"
    assert isinstance(result.signal.payload, WebhookEvent)
    assert result.signal.payload.event_type == "alert.fired"
    assert result.run is not None
    assert result.run.outcome == "passed"
    assert result.run.output == "handled: webhook: disk full"


@pytest.mark.anyio
async def test_webhook_trigger_rejects_bad_or_missing_signature() -> None:
    trigger = WebhookTrigger(name="alerts", secret="top-secret")
    body = b'{"text": "hi"}'

    with pytest.raises(TriggerSignatureError, match="missing"):
        await trigger.handle(body, {})

    with pytest.raises(TriggerSignatureError, match="verification failed"):
        await trigger.handle(body, {"X-Hub-Signature-256": "sha256=deadbeef"})


@pytest.mark.anyio
async def test_webhook_trigger_filters_and_handles_declined_intake() -> None:
    factory = _echo_factory()
    store = MemoryStore()
    trigger = WebhookTrigger(
        name="filtered",
        event_filter=lambda ev: ev.event_type == "wanted",
    )

    ignored = await trigger.handle(
        b'{"text": "no"}', {"X-Event-Type": "other"}, factory=factory, store=store
    )
    assert ignored.status == "ignored"
    assert ignored.signal is None

    declined = await trigger.handle(
        b'{"skip": true}', {"X-Event-Type": "wanted"}, factory=factory, store=store
    )
    assert declined.status == "declined"
    assert isinstance(declined.decision, Declined)
    assert declined.decision.reason == "explicitly skipped"


def test_cron_schedule_parses_matches_and_computes_next_run() -> None:
    schedule = CronSchedule.parse("*/15 9-17 * * 1-5")
    monday_9_00 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    monday_9_05 = datetime(2026, 12, 14, 9, 5, tzinfo=UTC)
    sunday_9_00 = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)

    assert schedule.matches(monday_9_00)
    assert not schedule.matches(monday_9_05)
    assert not schedule.matches(sunday_9_00)
    assert schedule.next_run(monday_9_05) == datetime(2026, 12, 14, 9, 15, tzinfo=UTC)
    assert schedule.next_run(sunday_9_00) == datetime(2026, 12, 14, 9, 0, tzinfo=UTC)

    with pytest.raises(TriggerError, match="5 fields"):
        CronSchedule.parse("0 9 * *")
    with pytest.raises(TriggerError, match="out of range"):
        CronSchedule.parse("65 9 * * *")


@pytest.mark.anyio
async def test_cron_trigger_fires_signal_and_queues_on_dispatcher(tmp_path: Path) -> None:
    factory = _echo_factory()
    store = MemoryStore()
    dispatcher = SQLiteDispatcher(tmp_path / "jobs.db")
    trigger = CronTrigger(schedule="0 9 * * *", name="daily-digest")
    when = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)

    result = await trigger.fire(
        scheduled_for=when,
        factory=factory,
        store=store,
        dispatcher=dispatcher,
    )

    assert result.status == "accepted"
    assert result.job is not None
    assert result.job.by == "trigger:daily-digest"
    assert isinstance(result.decision, Mission)
    assert "daily-digest" in result.decision.objective


@pytest.mark.anyio
async def test_cron_trigger_run_loop_stops_when_stop_event_is_set() -> None:
    trigger = CronTrigger(schedule="0 0 1 1 *", name="yearly")
    stop = asyncio.Event()
    stop.set()

    results = await trigger.run_loop(to_mission=lambda _: Mission("noop"), stop_event=stop)
    assert results == []


@pytest.mark.anyio
async def test_github_trigger_verifies_signature_filters_and_builds_mission() -> None:
    factory = _echo_factory()
    store = MemoryStore()
    trigger = GitHubTrigger(
        name="issues",
        secret="gh-secret",
        events=("issues",),
        actions=("opened", "labeled"),
        labels=("factory",),
        repositories=("acme/app",),
    )
    payload: dict[str, Any] = {
        "action": "opened",
        "repository": {"full_name": "acme/app"},
        "sender": {"login": "octocat"},
        "issue": {
            "number": 42,
            "title": "Fix login timeout",
            "body": "Users see a 504 after 30s.",
            "html_url": "https://github.com/acme/app/issues/42",
            "labels": [{"name": "bug"}, {"name": "factory"}],
        },
    }
    body = json.dumps(payload).encode()
    headers = {
        "X-GitHub-Event": "issues",
        "X-GitHub-Delivery": "gh-del-42",
        "X-Hub-Signature-256": _sign_hmac(body, "gh-secret"),
    }

    result = await trigger.handle(body, headers, factory=factory, store=store, start_run=True)

    assert result.status == "accepted"
    assert result.run is not None
    assert result.run.outcome == "passed"
    assert isinstance(result.decision, Mission)
    assert "#42: Fix login timeout" in result.decision.objective
    assert "https://github.com/acme/app/issues/42" in result.decision.objective

    # Non-matching label is ignored cleanly.
    payload["issue"]["labels"] = [{"name": "wontfix"}]
    body2 = json.dumps(payload).encode()
    headers2 = {**headers, "X-Hub-Signature-256": _sign_hmac(body2, "gh-secret")}
    ignored = await trigger.handle(body2, headers2, factory=factory, store=store)
    assert ignored.status == "ignored"


@pytest.mark.anyio
async def test_slack_trigger_verifies_v0_signature_handles_challenge_and_filters_bots() -> None:
    factory = _echo_factory()
    store = MemoryStore()
    now = 1_700_000_000
    trigger = SlackTrigger(
        name="mentions",
        signing_secret="slack-secret",
        event_types=("app_mention",),
        channels=("C123",),
    )

    # 1. url_verification challenge
    challenge_body = json.dumps({"type": "url_verification", "challenge": "abc-xyz"}).encode()
    challenge_headers = {
        "X-Slack-Request-Timestamp": str(now),
        "X-Slack-Signature": _sign_slack(challenge_body, now, "slack-secret"),
    }
    parsed = trigger.to_signal(challenge_body, challenge_headers, clock=lambda: float(now))
    assert isinstance(parsed, SlackChallenge)
    assert parsed.challenge == "abc-xyz"
    challenge_result = await trigger.handle(
        challenge_body,
        challenge_headers,
        factory=factory,
        store=store,
        clock=lambda: float(now),
    )
    assert challenge_result.status == "challenge"
    assert challenge_result.challenge == "abc-xyz"

    # 2. Valid app_mention event
    event_body = json.dumps(
        {
            "type": "event_callback",
            "team_id": "T1",
            "event": {
                "type": "app_mention",
                "channel": "C123",
                "user": "U999",
                "text": "please release v1.2",
                "ts": "1700000000.000100",
            },
        }
    ).encode()
    event_headers = {
        "X-Slack-Request-Timestamp": str(now),
        "X-Slack-Signature": _sign_slack(event_body, now, "slack-secret"),
    }
    accepted = await trigger.handle(
        event_body,
        event_headers,
        factory=factory,
        store=store,
        start_run=True,
        clock=lambda: float(now),
    )
    assert accepted.status == "accepted"
    assert accepted.run is not None
    assert "please release v1.2" in str(accepted.run.output)

    # 3. Bot message ignored by default
    bot_body = json.dumps(
        {
            "type": "event_callback",
            "event": {
                "type": "app_mention",
                "channel": "C123",
                "bot_id": "B01",
                "text": "automated echo",
            },
        }
    ).encode()
    bot_headers = {
        "X-Slack-Request-Timestamp": str(now),
        "X-Slack-Signature": _sign_slack(bot_body, now, "slack-secret"),
    }
    ignored = await trigger.handle(
        bot_body, bot_headers, factory=factory, store=store, clock=lambda: float(now)
    )
    assert ignored.status == "ignored"

    # 4. Stale timestamp rejected
    with pytest.raises(TriggerSignatureError, match="replay tolerance"):
        await trigger.handle(
            event_body,
            event_headers,
            factory=factory,
            store=store,
            clock=lambda: float(now + 600),
        )


def test_trigger_router_mounts_http_triggers_and_returns_expected_status_codes(
    tmp_path: Path,
) -> None:
    factory = _echo_factory()
    store = MemoryStore()
    dispatcher = SQLiteDispatcher(tmp_path / "router.db")
    gh = GitHubTrigger(name="gh", secret="s1", events=("issues",), to_mission=github_mission)
    sl = SlackTrigger(name="sl")

    app = FastAPI()
    app.include_router(
        trigger_router([gh, sl], factory=factory, store=store, dispatcher=dispatcher)
    )

    with TestClient(app) as client:
        # Unknown trigger -> 404
        assert client.post("/triggers/nope", content=b"{}").status_code == 404

    # Oversized body -> 413 before signature verification
    tiny_app = FastAPI()
    tiny_app.include_router(
        trigger_router([gh], factory=factory, store=store, dispatcher=dispatcher, max_body_bytes=16)
    )
    with TestClient(tiny_app) as tiny_client:
        assert tiny_client.post("/triggers/gh", content=b"x" * 32).status_code == 413

    with TestClient(app) as client:
        # Bad signature -> 401
        bad = client.post(
            "/triggers/gh",
            content=b"{}",
            headers={"X-GitHub-Event": "issues", "X-Hub-Signature-256": "sha256=bad"},
        )
        assert bad.status_code == 401

        # Valid GitHub issue -> 202 with queued job_id and run_id
        body = json.dumps(
            {
                "action": "opened",
                "repository": {"full_name": "acme/repo"},
                "issue": {"number": 7, "title": "Add triggers"},
            }
        ).encode()
        ok = client.post(
            "/triggers/gh",
            content=body,
            headers={
                "X-GitHub-Event": "issues",
                "X-Hub-Signature-256": _sign_hmac(body, "s1"),
            },
        )
        assert ok.status_code == 202
        data = ok.json()
        assert data["status"] == "accepted"
        assert "job_id" in data
        assert "run_id" in data

        # Slack challenge -> 200
        chal = client.post(
            "/triggers/sl",
            content=json.dumps({"type": "url_verification", "challenge": "hello"}).encode(),
        )
        assert chal.status_code == 200
        assert chal.json() == {"challenge": "hello"}


def test_cron_schedule_next_run_handles_dst_spring_forward_and_fall_back() -> None:
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    # 2026-03-08 02:30 does not exist in America/New_York (clocks jump 02:00 -> 03:00).
    sched_spring = CronSchedule.parse("30 2 * * *")
    before_spring = datetime(2026, 3, 8, 1, 59, tzinfo=ny)
    nxt = sched_spring.next_run(before_spring)
    assert nxt.day == 9
    assert nxt.hour == 2 and nxt.minute == 30

    # 2026-11-01 01:30 occurs twice (EDT fold=0, EST fold=1); next_run stays strictly after.
    sched_fall = CronSchedule.parse("30 1 * * *")
    first_0130 = datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    second = sched_fall.next_run(first_0130)
    assert second.astimezone(UTC) > first_0130.astimezone(UTC)
    assert second.hour == 1 and second.minute == 30 and second.fold == 1


def test_cron_schedule_stepped_wildcard_uses_and_semantics_with_weekday() -> None:
    # Odd dates that are also Mondays (Vixie cron treats */2 as wildcard).
    sched = CronSchedule.parse("0 9 */2 * 1")
    # 2026-06-01 is Monday (day 1, odd) -> matches
    assert sched.matches(datetime(2026, 6, 1, 9, 0, tzinfo=UTC))
    # 2026-06-03 is Wednesday (day 3, odd) -> does NOT match
    assert not sched.matches(datetime(2026, 6, 3, 9, 0, tzinfo=UTC))
    # 2026-06-08 is Monday (day 8, even) -> does NOT match
    assert not sched.matches(datetime(2026, 6, 8, 9, 0, tzinfo=UTC))


def test_cron_schedule_next_run_does_not_skip_midnight_at_month_boundary() -> None:
    sched = CronSchedule.parse("0 0 1 1 *")
    dec31 = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)
    nxt = sched.next_run(dec31)
    assert nxt == datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
