"""Tests for SignalSink, InProcessSignalSink, TemporalSignalSink, and DBOSSignalSink."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from dbos import DBOS, DBOSConfig
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from temporalio.testing import WorkflowEnvironment

from pydantic_ai_factory import (
    Declined,
    Factory,
    Goal,
    InProcessSignalSink,
    MemoryStore,
    Signal,
    SignalReceipt,
    SignalSink,
    StationContext,
    station,
)
from pydantic_ai_factory.runtime import (
    CronTickWorkflow,
    DBOSRuntime,
    DBOSSignalSink,
    TemporalRuntime,
    TemporalSignalSink,
    register_cron_schedule,
    register_temporal_intake,
    unregister_temporal_intake,
)
from pydantic_ai_factory.triggers import (
    CronTrigger,
    GitHubTrigger,
    SlackTrigger,
    WebhookTrigger,
    trigger_router,
)


def _echo_factory(name: str = "signal-factory") -> Factory:
    agent: Agent[None, str] = Agent(TestModel(custom_output_text="handled"), name=f"{name}_agent")

    @station
    async def handle(ctx: StationContext, goal: Goal) -> str:
        res = await ctx.run_agent(agent, goal.as_prompt())
        return f"{res.output}:{goal.objective}"

    def accept(signals: Sequence[Signal[Any]]) -> Goal | Declined:
        first: Any = signals[0].payload
        if isinstance(first, dict):
            payload_dict = cast(dict[str, Any], first)
            nested_raw: Any = payload_dict.get("payload")
            nested = cast(dict[str, Any], nested_raw) if isinstance(nested_raw, dict) else None
            if nested is not None and nested.get("ignore"):
                return Declined("ignored by intake")
            title: Any = (
                payload_dict.get("title")
                or (nested.get("title") if nested is not None else None)
                or payload_dict.get("text")
                or payload_dict.get("trigger_name")
                or "event"
            )
            return Goal(f"Handle {title}")
        title_attr: Any = getattr(first, "title", None) or getattr(first, "text", None)
        if title_attr:
            return Goal(f"Handle {title_attr}")
        raw_payload: Any = getattr(first, "payload", None)
        if isinstance(raw_payload, dict):
            sub = cast(dict[str, Any], raw_payload)
            if sub.get("ignore"):
                return Declined("ignored by intake")
            return Goal(f"Handle {sub.get('title', 'webhook')}")
        return Goal(f"Handle {signals[0].source or 'signal'}")

    return Factory(name, [handle], accept=accept)


@pytest.mark.anyio
async def test_in_process_signal_sink_delivers_deduplicates_and_propagates_scope_key() -> None:
    factory = _echo_factory("inproc")
    store = MemoryStore()
    sink = InProcessSignalSink(factory, store)
    assert isinstance(sink, SignalSink)

    sig = Signal({"title": "login-bug"}, source="webhook")
    r1 = await sink.deliver(sig, scope_key="repo:acme/web", idempotency_key="deliv-1")
    assert isinstance(r1, SignalReceipt)
    assert r1.transport == "in_process"
    assert r1.duplicate is False
    assert r1.run_id is not None
    assert isinstance(r1.decision, Goal)
    assert r1.decision.scope_key == "repo:acme/web"

    run = await store.get_run(r1.run_id)
    assert run.outcome == "passed"
    assert run.output == "handled:Handle login-bug"

    # Same idempotency_key returns the previous receipt marked duplicate=True without a second run.
    r2 = await sink.deliver(sig, scope_key="repo:acme/web", idempotency_key="deliv-1")
    assert r2.duplicate is True
    assert r2.run_id == r1.run_id
    assert len(await store.list_runs()) == 1


@pytest.mark.anyio
async def test_triggers_and_fastapi_router_deliver_to_signal_sink_without_factory() -> None:
    factory = _echo_factory("web-sink")
    store = MemoryStore()
    sink = InProcessSignalSink(factory, store)

    webhook = WebhookTrigger(name="hooks")
    gh = GitHubTrigger(name="gh", events=("issues",), actions=("opened",))
    slack = SlackTrigger(name="slack", event_types=("app_mention",))
    cron = CronTrigger(name="nightly", schedule="0 2 * * *")

    # Direct trigger calls with sink= (no factory/store passed to trigger).
    gh_res = await gh.handle(
        json.dumps(
            {
                "action": "opened",
                "repository": {"full_name": "acme/api"},
                "issue": {"number": 7, "title": "Fix timeout"},
            }
        ),
        {"X-GitHub-Event": "issues", "X-GitHub-Delivery": "gh-7"},
        sink=sink,
    )
    assert gh_res.status == "accepted"
    assert gh_res.receipt is not None
    assert gh_res.receipt.signal_id == "gh-7"
    assert gh_res.receipt.target_id == "in_process:web-sink:acme/api"

    slack_res = await slack.handle(
        json.dumps(
            {
                "type": "event_callback",
                "event_id": "Ev123",
                "event": {"type": "app_mention", "channel": "C1", "user": "U1", "text": "deploy"},
            }
        ),
        sink=sink,
    )
    assert slack_res.status == "accepted"
    assert slack_res.receipt is not None
    assert slack_res.receipt.signal_id == "Ev123"
    assert slack_res.receipt.target_id == "in_process:web-sink:C1"

    cron_res = await cron.fire(scheduled_for=datetime(2026, 12, 14, 2, 0, tzinfo=UTC), sink=sink)
    assert cron_res.status == "accepted"
    assert cron_res.receipt is not None
    assert cron_res.receipt.signal_id.startswith("nightly:")

    # FastAPI router mounted with only sink= (web process holds zero factory/model state).
    app = FastAPI()
    app.include_router(trigger_router([webhook], sink=sink, scope_key="prod"))
    with TestClient(app) as client:
        resp = client.post(
            "/triggers/hooks",
            json={"title": "alert-1"},
            headers={"X-Delivery-Id": "wh-1"},
        )
        assert resp.status_code == 202
        body = resp.json()
        assert body["status"] == "accepted"
        assert body["signal_id"] == "wh-1"
        assert body["transport"] == "in_process"
        assert body["target_id"] == "in_process:web-sink:prod"
        assert body["run_id"] is not None


@pytest.mark.anyio
async def test_temporal_signal_sink_signal_with_start_and_dedup() -> None:
    factory = _echo_factory("temporal-intake")
    store = MemoryStore()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        runtime = TemporalRuntime(client=env.client, task_queue="intake-test-q")
        register_temporal_intake(factory, store, runtime=runtime)
        try:
            async with runtime.worker():
                sink = runtime.signal_sink(factory.name)
                assert isinstance(sink, TemporalSignalSink)
                assert isinstance(sink, SignalSink)

                webhook = WebhookTrigger(name="inbound")
                res1 = await webhook.handle(
                    json.dumps({"title": "crash-on-startup"}),
                    {"X-Delivery-Id": "evt-100"},
                    sink=sink,
                    scope_key="repo:acme/app",
                )
                assert res1.status == "accepted"
                assert res1.receipt is not None
                assert res1.receipt.transport == "temporal_signal"
                assert res1.receipt.target_id == "intake:temporal-intake:repo:acme/app"

                # Duplicate delivery with same idempotency_key is ignored by FactoryIntakeWorkflow.
                res2 = await webhook.handle(
                    json.dumps({"title": "crash-on-startup"}),
                    {"X-Delivery-Id": "evt-100"},
                    sink=sink,
                    scope_key="repo:acme/app",
                )
                assert res2.receipt is not None
                assert res2.receipt.target_id == res1.receipt.target_id

                # Wait for intake activity + TemporalRuntime run to finish.
                handle = env.client.get_workflow_handle(res1.receipt.target_id)
                for _ in range(100):
                    if await handle.query("processed_count") >= 1:
                        break
                    await asyncio.sleep(0.05)

                assert await handle.query("processed_count") == 1
                last = await handle.query("last_decision")
                assert last is not None
                assert last["kind"] == "goal"
                assert last["run_id"] is not None

                # Wait for the durably started FactoryWorkflow to finish.
                run_handle = env.client.get_workflow_handle(
                    runtime.workflow_id_for(factory.name, last["run_id"])
                )
                await run_handle.result()

                runs = await store.list_runs()
                assert len(runs) == 1
                assert runs[0].outcome == "passed"
                assert runs[0].output == "handled:Handle crash-on-startup"

                # Cleanly shut down the entity workflow.
                await handle.signal("shutdown")
                summary = await handle.result()
                assert summary["processed"] == 1
        finally:
            unregister_temporal_intake(factory.name)


@pytest.mark.anyio
async def test_temporal_cron_tick_workflow_and_schedule_registration() -> None:
    factory = _echo_factory("temporal-cron")
    store = MemoryStore()
    cron = CronTrigger(name="daily-audit", schedule="0 9 * * *", timezone="UTC")

    # Verify register_cron_schedule constructs a native Temporal Schedule with cron_expressions.
    recorded: list[tuple[str, Any]] = []

    class _FakeScheduleClient:
        async def create_schedule(self, schedule_id: str, schedule: Any) -> None:
            recorded.append((schedule_id, schedule))

    sid = await register_cron_schedule(
        _FakeScheduleClient(),  # type: ignore[arg-type]
        cron,
        factory_name=factory.name,
        task_queue="cron-q",
        scope_key="audit",
    )
    assert sid == "schedule:temporal-cron:daily-audit"
    assert len(recorded) == 1
    _, sched = recorded[0]
    assert list(sched.spec.cron_expressions) == ["0 9 * * *"]
    assert sched.spec.time_zone_name == "UTC"

    # Also verify _CronTickWorkflow runs end-to-end on Temporal's time-skipping test server.
    async with await WorkflowEnvironment.start_time_skipping() as env:
        runtime = TemporalRuntime(client=env.client, task_queue="cron-q")
        register_temporal_intake(factory, store, runtime=runtime)
        try:
            async with runtime.worker():
                decision = await env.client.execute_workflow(
                    CronTickWorkflow.run,
                    args=[
                        factory.name,
                        cron.name,
                        cron.source or "cron",
                        "audit",
                        cron.schedule,
                    ],
                    id="cron-tick-test-1",
                    task_queue="cron-q",
                )
                assert decision["kind"] == "goal"
                assert decision["run_id"] is not None
                run_handle = env.client.get_workflow_handle(
                    runtime.workflow_id_for(factory.name, decision["run_id"])
                )
                await run_handle.result()
                runs = await store.list_runs()
                assert len(runs) == 1
                assert runs[0].outcome == "passed"
                assert runs[0].output == "handled:Handle daily-audit"
        finally:
            unregister_temporal_intake(factory.name)


@pytest.mark.anyio
async def test_dbos_signal_sink_delivers_and_deduplicates_durably(tmp_path: Path) -> None:
    db_path = tmp_path / "dbos_signal_sink.sqlite"
    config: DBOSConfig = {
        "name": "test-dbos-signal-sink",
        "system_database_url": f"sqlite:///{db_path}",
    }
    DBOS.destroy(destroy_registry=True)
    DBOS(config=config)
    DBOS.launch()
    try:
        factory = _echo_factory("dbos-intake")
        store = MemoryStore()
        runtime = DBOSRuntime()
        sink = runtime.signal_sink(factory, store)
        assert isinstance(sink, DBOSSignalSink)
        assert isinstance(sink, SignalSink)

        sig = Signal({"title": "billing-sync"}, source="webhook")
        r1 = await sink.deliver(sig, scope_key="acct:42", idempotency_key="dbos-evt-1")
        assert r1.transport == "dbos_workflow"
        assert r1.duplicate is False
        assert r1.run_id is not None

        run = await store.get_run(r1.run_id)
        assert run.outcome == "passed"
        assert run.output == "handled:Handle billing-sync"

        # Duplicate idempotency_key replays the existing DBOS workflow result without a second run.
        r2 = await sink.deliver(sig, scope_key="acct:42", idempotency_key="dbos-evt-1")
        assert r2.duplicate is True
        assert r2.run_id == r1.run_id
        assert len(await store.list_runs()) == 1
    finally:
        DBOS.destroy(destroy_registry=True)
