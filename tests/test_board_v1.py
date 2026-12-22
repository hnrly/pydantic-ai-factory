"""Tests for Board 1.0: live SSE, RBAC (Actor/Authorizer), cost badges, and RuntimeDispatcher."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_ai.models.test import TestModel

from pydantic_ai_factory import (
    Actor,
    AlreadyRestarted,
    Budget,
    Checkpoint,
    CheckpointAuthorizer,
    Dispatcher,
    Factory,
    Goal,
    InProcessRuntime,
    MemoryStore,
    RuntimeDispatcher,
    StationContext,
    UnauthorizedAnswerError,
    runtime_dispatcher,
    station,
)
from pydantic_ai_factory.serve import board_app
from pydantic_ai_factory.stations import UsageSummary


def _build_approval_factory(
    model: Model | str | None = None,
    *,
    approvers: tuple[str, ...] = ("security", "alice"),
    budget: Budget | None = None,
) -> Factory:
    writer = Agent(
        TestModel() if model is None else model, name="writer", instructions="Draft a short note."
    )

    @station(approval=Checkpoint(approvers=approvers))
    async def draft(ctx: StationContext, goal: Goal) -> str:
        result = await ctx.run_agent(writer, goal.objective)
        return str(result.output)

    @station
    async def publish(ctx: StationContext, text: str) -> str:
        return f"published: {text}"

    return Factory("editorial", [draft, publish], budget=budget)


def test_actor_and_checkpoint_authorizer_match_ids_roles_and_prefixes() -> None:
    alice = Actor(id="alice", roles=("dev",))
    sec = Actor(id="maintainer", roles=("security", "reviewer"))
    admin = Actor(id="root", roles=("admin",))

    assert alice.matches(("alice",))
    assert alice.matches(("user:alice",))
    assert not alice.matches(("security",))
    assert sec.matches(("security",))
    assert sec.matches(("role:security",))
    assert not sec.matches(("alice",))

    auth = CheckpointAuthorizer(allowed_starters=("dev", "security"), admin_roles=("admin",))
    assert auth.authorize(alice, "start")
    assert auth.authorize(sec, "answer", approvers=("security",))
    assert not auth.authorize(alice, "answer", approvers=("security",))
    assert auth.authorize(admin, "answer", approvers=("security",))
    # Username matching an admin role name without holding that role must not grant admin access.
    impostor = Actor(id="admin", roles=("dev",))
    assert not auth.authorize(impostor, "answer", approvers=("security",))
    assert auth.authorize(alice, "answer", approvers=())

    strict = CheckpointAuthorizer(allow_open=False)
    assert not strict.authorize(alice, "answer", approvers=())


def test_unauthorized_answer_error_carries_actor_and_approvers() -> None:
    actor = Actor(id="maintainer", roles=("dev",))
    err = UnauthorizedAnswerError(
        actor, action="answer", run_id="r1", station="draft", approvers=("security", "alice")
    )
    assert err.actor == actor
    assert err.station == "draft"
    assert err.approvers == ("security", "alice")
    assert "security" in str(err)


@pytest.mark.anyio
async def test_runtime_dispatcher_drives_start_answer_restart_and_list_jobs() -> None:
    factory = _build_approval_factory()
    store = MemoryStore()
    runtime = InProcessRuntime()
    dispatcher = runtime.as_dispatcher(factory, store=store, background=False)
    assert isinstance(dispatcher, Dispatcher)
    assert isinstance(dispatcher, RuntimeDispatcher)

    # Start -> pauses at draft checkpoint
    start_job = await dispatcher.start(Goal("Ship Board 1.0"), by="alice")
    assert start_job.state == "done"
    run = await store.get_run(start_job.run_id)
    assert run.outcome == "waiting"
    assert run.waiting is not None and run.waiting.station == "draft"

    # Answer -> completes factory
    answer_job = await dispatcher.answer(run.approve(by="alice"))
    assert answer_job.state == "done"
    done = await store.get_run(start_job.run_id)
    assert done.outcome == "passed"

    # Restart uniqueness enforced
    r1 = await dispatcher.start(Goal("Again"), by="alice", restart_of=start_job.run_id)
    assert r1.restart_of == start_job.run_id
    with pytest.raises(AlreadyRestarted):
        await dispatcher.start(Goal("Again 2"), by="alice", restart_of=start_job.run_id)

    # Filtering works per Dispatcher contract
    fetched = await dispatcher.job(start_job.job_id)
    assert fetched.job_id == start_job.job_id
    latest = await dispatcher.list_jobs(latest_per_run=True, run_id=start_job.run_id)
    assert len(latest) == 1
    assert latest[0].job_id == answer_job.job_id


@pytest.mark.anyio
async def test_board_app_enforces_checkpoint_approvers_with_http_403() -> None:
    factory = _build_approval_factory(approvers=("security", "alice"))
    store = MemoryStore()
    dispatcher = runtime_dispatcher(InProcessRuntime(), factory, store=store, background=False)
    app = board_app(
        lambda m: _build_approval_factory(m, approvers=("security", "alice")),
        store,
        dispatcher,
    )

    with TestClient(app) as client:
        started = client.post(
            "/api/runs",
            json={"goal": "Review release"},
            headers={"X-Factory-Name": "maintainer"},
        )
        assert started.status_code == 202
        run_id = started.json()["run_id"]

        # Detail includes approvers list
        detail = client.get(f"/api/runs/{run_id}").json()
        assert detail["wait"]["approvers"] == ["security", "alice"]
        rev = detail["revision"]

        # Unauthorized caller -> 403
        denied = client.post(
            f"/api/runs/{run_id}/answer",
            json={"kind": "approve", "revision": rev},
            headers={"X-Factory-Name": "maintainer", "X-Factory-Roles": "dev"},
        )
        assert denied.status_code == 403
        assert "security" in denied.json()["detail"]

        # Authorized by role -> 202
        ok = client.post(
            f"/api/runs/{run_id}/answer",
            json={"kind": "approve", "revision": rev},
            headers={"X-Factory-Name": "carol", "X-Factory-Roles": "security"},
        )
        assert ok.status_code == 202

        finished = client.get(f"/api/runs/{run_id}").json()
        assert finished["state"] == "passed"


@pytest.mark.anyio
async def test_board_app_who_ignores_unverified_roles_header() -> None:
    factory = _build_approval_factory(approvers=("security",))
    store = MemoryStore()
    dispatcher = InProcessRuntime().as_dispatcher(factory, store=store, background=False)
    app = board_app(
        lambda m: _build_approval_factory(m, approvers=("security",)),
        store,
        dispatcher,
        who=lambda req: req.headers.get("X-Forwarded-User"),
    )

    with TestClient(app) as client:
        started = client.post(
            "/api/runs",
            json={"goal": "Authenticated goal"},
            headers={"X-Forwarded-User": "maintainer"},
        )
        assert started.status_code == 202
        run_id = started.json()["run_id"]
        rev = client.get(f"/api/runs/{run_id}").json()["revision"]

        # Caller spoofs X-Factory-Roles: security, but `who=` must ignore it -> 403
        spoofed = client.post(
            f"/api/runs/{run_id}/answer",
            json={"kind": "approve", "revision": rev},
            headers={"X-Forwarded-User": "maintainer", "X-Factory-Roles": "security"},
        )
        assert spoofed.status_code == 403


@pytest.mark.anyio
async def test_board_app_custom_authorizer_blocks_start_with_http_403() -> None:
    factory = _build_approval_factory(approvers=())
    store = MemoryStore()
    dispatcher = InProcessRuntime().as_dispatcher(factory, store=store, background=False)
    auth = CheckpointAuthorizer(allowed_starters=("operator",))
    app = board_app(
        lambda m: _build_approval_factory(m, approvers=()),
        store,
        dispatcher,
        authorizer=auth,
    )

    with TestClient(app) as client:
        denied = client.post(
            "/api/runs",
            json={"goal": "Unauthorized start"},
            headers={"X-Factory-Name": "guest"},
        )
        assert denied.status_code == 403

        allowed = client.post(
            "/api/runs",
            json={"goal": "Authorized start"},
            headers={"X-Factory-Name": "ops", "X-Factory-Roles": "operator"},
        )
        assert allowed.status_code == 202


@pytest.mark.anyio
async def test_board_app_streams_sse_events_and_exposes_cost_budget_badges() -> None:
    budget = Budget(max_cost_usd=1.00)
    factory = _build_approval_factory(approvers=(), budget=budget)
    store = MemoryStore()
    dispatcher = InProcessRuntime().as_dispatcher(factory, store=store, background=False)

    # Run once and record non-zero cost so cost/budget badge is populated
    job = await dispatcher.start(Goal("Measure cost"), by="alice")
    run = await store.get_run(job.run_id)
    updated = run.model_copy(
        update={
            "revision": run.revision + 1,
            "usage": UsageSummary(requests=3, input_tokens=1200, output_tokens=400, cost_usd=0.25),
        }
    )
    await store.put_run(updated, replaces=run)

    app = board_app(
        lambda m: _build_approval_factory(m, approvers=(), budget=budget),
        store,
        dispatcher,
        sse_interval=0.05,
    )

    with TestClient(app) as client:
        # Check cost/budget badge on /api/board
        board_data: dict[str, Any] = client.get("/api/board").json()
        card = next(c for c in board_data["cards"] if c["run_id"] == job.run_id)
        assert card["cost"]["cost_usd"] == pytest.approx(0.25)
        assert card["cost"]["budget_usd"] == pytest.approx(1.0)
        assert card["cost"]["over_budget"] is False
        assert card["cost"]["requests"] == 3

        # Check live SSE stream at /api/board/events
        with client.stream("GET", "/api/board/events?max_events=1") as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            body = "".join(response.iter_text())
        assert "event: board" in body
        data_line = next(line for line in body.splitlines() if line.startswith("data: "))
        payload = json.loads(data_line.removeprefix("data: "))
        assert payload["shape"]["name"] == "editorial"
        assert any(c["run_id"] == job.run_id for c in payload["cards"])
