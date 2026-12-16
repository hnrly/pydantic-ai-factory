"""Tests for structured control flow: Route, Parallel, and Factory.as_station()."""

from __future__ import annotations

from typing import Any

import pytest

from pydantic_ai_factory import (
    Artifact,
    Evidence,
    Factory,
    FactoryDefinitionError,
    MemoryStore,
    Parallel,
    Rework,
    Route,
    StationContext,
    StationDefinitionError,
    Verdict,
    failed,
    gate,
    passed,
    station,
)

pytestmark = pytest.mark.anyio


async def test_route_branches_deterministically_and_records_route_in_shape() -> None:
    @station
    async def triage(ctx: StationContext, task: str) -> str:
        return task

    @station
    async def design(ctx: StationContext, task: str) -> str:
        return f"designed:{task}"

    @station
    async def build(ctx: StationContext, spec: str) -> str:
        return f"built:{spec}"

    factory = Factory(
        "software",
        [triage, design, build],
        routes=[
            Route(
                from_=triage,
                choose=lambda out, ev: build if "typo" in out.payload else design,
                targets=(design, build),
            )
        ],
    )

    shape = factory.shape()
    assert len(shape.routes) == 1
    assert shape.routes[0].from_station == "triage"
    assert shape.routes[0].targets == ("design", "build")

    store = MemoryStore()
    fast = await factory.run("fix typo", store=store)
    assert fast.outcome == "passed"
    assert [step.station for step in fast.steps] == ["triage", "build"]
    assert fast.output == "built:fix typo"

    full = await factory.run("add billing", store=store)
    assert full.outcome == "passed"
    assert [step.station for step in full.steps] == ["triage", "design", "build"]
    assert full.output == "built:designed:add billing"


async def test_route_with_allow_end_can_finish_run_early() -> None:
    @station
    async def triage(ctx: StationContext, task: str) -> str:
        return task

    @station
    async def build(ctx: StationContext, task: str) -> str:
        return f"built:{task}"

    factory = Factory(
        "software",
        [triage, build],
        routes=[
            Route(
                from_=triage,
                choose=lambda out, ev: None if "noop" in out.payload else build,
                targets=(build,),
                allow_end=True,
            )
        ],
    )

    done = await factory.run("noop", store=MemoryStore())
    assert done.outcome == "passed"
    assert done.finished is True
    assert [step.station for step in done.steps] == ["triage"]
    assert done.output == "noop"


async def test_route_returning_undeclared_target_errors_the_run() -> None:
    @station
    async def a(ctx: StationContext, text: str) -> str:
        return text

    @station
    async def b(ctx: StationContext, text: str) -> str:
        return text

    @station
    async def c(ctx: StationContext, text: str) -> str:
        return text

    factory = Factory(
        "software",
        [a, b, c],
        routes=[Route(from_=a, choose=lambda out, ev: c, targets=(b,))],
    )

    run = await factory.run("hi", store=MemoryStore())
    assert run.outcome == "errored"
    assert run.stopped_at == "a"


def test_route_validation_rejects_backward_edges_and_type_mismatches() -> None:
    @station
    async def a(ctx: StationContext, text: str) -> str:
        return text

    @station
    async def b(ctx: StationContext, count: int) -> int:
        return count

    with pytest.raises(FactoryDefinitionError) as caught:
        Factory(
            "bad",
            [a, b],
            routes=[
                Route(from_=a, choose=lambda out, ev: b, targets=(b,)),
                Route(from_=b, choose=lambda out, ev: a, targets=(a,)),
            ],
        )

    messages = "\n".join(caught.value.findings)
    assert "hands on str but 'b' takes int" in messages
    assert "must come later in the factory" in messages


async def test_parallel_fans_out_concurrently_and_joins_with_deterministic_gate() -> None:
    @station
    async def unit_tests(ctx: StationContext, diff: str) -> str:
        return f"tests-ok:{diff}"

    @station
    async def security_scan(ctx: StationContext, diff: str) -> str:
        return f"sec-ok:{diff}"

    @gate(version="1")
    def all_green(output: Artifact[dict[str, Any]], evidence: Evidence) -> Verdict:
        if all("ok" in str(v) for v in output.payload.values()):
            return passed("all branches passed")
        return failed("a branch failed")

    checks = Parallel("quality_checks", (unit_tests, security_scan), gate=all_green)
    factory = Factory("quality", [checks])

    run = await factory.run("patch-1", store=MemoryStore())

    assert run.outcome == "passed"
    assert run.output == {
        "unit_tests": "tests-ok:patch-1",
        "security_scan": "sec-ok:patch-1",
    }
    assert len(run.steps[0].evidence) == 2


async def test_parallel_forwards_rework_feedback_to_branches() -> None:
    seen_feedback: list[tuple[int, tuple[str, ...] | None]] = []

    @station
    async def branch_a(ctx: StationContext, text: str) -> str:
        seen_feedback.append((ctx.attempt, ctx.feedback.reasons if ctx.feedback else None))
        return "fixed" if ctx.feedback is not None else "broken"

    @station
    async def branch_b(ctx: StationContext, text: str) -> str:
        return f"ok:{text}"

    @gate(version="1")
    def require_fixed(output: Artifact[dict[str, Any]], evidence: Evidence) -> Verdict:
        del evidence
        if output.payload.get("branch_a") == "fixed":
            return passed("branch_a fixed")
        return failed("branch_a must fix issue")

    parallel = Parallel("checks", (branch_a, branch_b), gate=require_fixed)
    factory = Factory("rework-parallel", [parallel], rework=[Rework(station=parallel, limit=1)])

    run = await factory.run("item", store=MemoryStore())

    assert run.outcome == "passed"
    assert seen_feedback == [(1, None), (2, ("branch_a must fix issue",))]


def test_parallel_rejects_fewer_than_two_branches_or_mismatched_inputs() -> None:
    @station
    async def one(ctx: StationContext, text: str) -> str:
        return text

    @station
    async def two(ctx: StationContext, number: int) -> int:
        return number

    with pytest.raises(StationDefinitionError, match="at least two"):
        Parallel("solo", (one,))

    with pytest.raises(StationDefinitionError, match="same input type"):
        branches: list[Any] = [one, two]
        Parallel("mismatch", branches)


async def test_factory_as_station_runs_nested_inner_rework_loop_inside_outer_factory() -> None:
    attempts = 0

    @gate(version="1")
    def must_contain_fixed(output: Artifact[str], evidence: Evidence) -> Verdict:
        return passed("fixed") if "fixed" in output.payload else failed("missing fix")

    @station(gate=must_contain_fixed)
    async def code(ctx: StationContext, spec: str) -> str:
        nonlocal attempts
        attempts += 1
        return f"{spec}:fixed" if attempts >= 2 else f"{spec}:draft"

    inner_build_loop = Factory("build_loop", [code], rework=[Rework(code, limit=3)])

    @station
    async def design(ctx: StationContext, task: str) -> str:
        return f"design({task})"

    @station
    async def release(ctx: StationContext, built: str) -> str:
        return f"released:{built}"

    outer = Factory("software", [design, inner_build_loop.as_station(), release])
    run = await outer.run("login", store=MemoryStore())

    assert attempts == 2
    assert run.outcome == "passed"
    assert [step.station for step in run.steps] == ["design", "build_loop", "release"]
    assert run.output == "released:design(login):fixed"
    assert len(run.steps[1].evidence) == 1
