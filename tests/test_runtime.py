"""Tests for FactoryRuntime protocol and InProcessRuntime."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from pydantic_ai_factory import (
    Answer,
    Budget,
    Factory,
    FactoryRuntime,
    InProcessRuntime,
    MemoryStore,
    Run,
    StationContext,
    station,
)
from pydantic_ai_factory.factory import OnStep, Store

pytestmark = pytest.mark.anyio


async def test_in_process_runtime_implements_protocol_and_runs_resumes_and_reads_status() -> None:
    runtime = InProcessRuntime()
    assert isinstance(runtime, FactoryRuntime)

    @station(approval=True)
    async def draft(ctx: StationContext, topic: str) -> str:
        return f"draft:{topic}"

    @station
    async def publish(ctx: StationContext, body: str) -> str:
        return f"published:{body}"

    factory = Factory("editorial", [draft, publish])
    store = MemoryStore()

    waiting = await factory.run("release", store=store, runtime=runtime)
    assert waiting.outcome == "waiting"

    fetched = await runtime.status(waiting.run_id, store=store)
    assert fetched.run_id == waiting.run_id
    assert fetched.outcome == "waiting"

    done = await factory.resume(waiting.approve(by="luke"), store=store, runtime=runtime)
    assert done.outcome == "passed"
    assert done.output == "published:draft:release"


async def test_custom_factory_runtime_receives_start_and_resume_calls() -> None:
    events: list[str] = []

    class RecordingRuntime:
        def __init__(self) -> None:
            self._inner = InProcessRuntime()

        async def start(
            self,
            factory: Factory,
            input: Any,
            *,
            store: Store,
            deps: Any = None,
            run_id: str | None = None,
            on_step: OnStep | None = None,
            budget: Budget | None = None,
            tenant: str | None = None,
            tags: Sequence[str] = (),
        ) -> Run:
            events.append(f"start:{factory.name}")
            return await self._inner.start(
                factory,
                input,
                store=store,
                deps=deps,
                run_id=run_id,
                on_step=on_step,
                budget=budget,
                tenant=tenant,
                tags=tags,
            )

        async def resume(
            self,
            factory: Factory,
            answer: Answer,
            *,
            store: Store,
            deps: Any = None,
            on_step: OnStep | None = None,
            budget: Budget | None = None,
        ) -> Run:
            events.append(f"resume:{factory.name}")
            return await self._inner.resume(
                factory,
                answer,
                store=store,
                deps=deps,
                on_step=on_step,
                budget=budget,
            )

        async def status(self, run_id: str, *, store: Store) -> Run:
            events.append(f"status:{run_id}")
            return await self._inner.status(run_id, store=store)

        async def cancel(
            self,
            factory: Factory,
            run_id: str,
            *,
            store: Store,
            reason: str,
            by: str,
        ) -> Run:
            events.append(f"cancel:{run_id}")
            return await self._inner.cancel(factory, run_id, store=store, reason=reason, by=by)

    custom = RecordingRuntime()
    assert isinstance(custom, FactoryRuntime)

    @station(approval=True)
    async def step(ctx: StationContext, text: str) -> str:
        return text.upper()

    factory = Factory("demo", [step])
    store = MemoryStore()

    waiting = await factory.run("hi", store=store, runtime=custom)
    done = await factory.resume(waiting.approve(by="luke"), store=store, runtime=custom)

    assert done.outcome == "passed"
    assert done.output == "HI"
    assert events == ["start:demo", "resume:demo"]
