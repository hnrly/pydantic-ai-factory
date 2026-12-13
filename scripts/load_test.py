"""Concurrent-run load test harness for pydantic-ai-factory.

Exercises N concurrent runs (default 100) across multiple tenants with approval
checkpoints, concurrent resumes, per-run budget isolation, and optimistic CAS lock
contention across ``MemoryStore``, ``LocalStore``, or ``SQLiteStore``.

Usage:
    uv run python scripts/load_test.py --runs 100 --concurrency 25 --store sqlite
"""

from __future__ import annotations

import argparse
import asyncio
import math
import statistics
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic_ai_factory import (
    ApprovalRefused,
    Budget,
    Factory,
    InProcessRuntime,
    LocalStore,
    MemoryStore,
    RunConflict,
    SQLiteStore,
    StationContext,
    station,
)
from pydantic_ai_factory.factory import Store

StoreKind = Literal["memory", "sqlite", "local"]


@dataclass(frozen=True)
class LoadTestReport:
    """Summary of one concurrent-run load test execution."""

    store_kind: StoreKind
    total_runs: int
    concurrency: int
    passed_runs: int
    budget_isolated_runs: int
    cas_winners: int
    cas_rejections: int
    elapsed_seconds: float
    throughput_runs_per_sec: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    stored_runs: int


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    rank = max(0, min(len(sorted_values) - 1, math.ceil(pct / 100.0 * len(sorted_values)) - 1))
    return sorted_values[rank]


def _build_factory() -> Factory:
    @station(approval=True)
    async def draft(ctx: StationContext, brief: str) -> str:
        await asyncio.sleep(0.01 if brief.startswith("tight-") else 0)
        return f"draft:{brief}"

    @station
    async def verify(ctx: StationContext, draft_text: str) -> str:
        await asyncio.sleep(0)
        return f"verified:{draft_text}"

    return Factory("load-test", [draft, verify], version="1")


def _make_store(kind: StoreKind, root: Path) -> Store:
    if kind == "memory":
        return MemoryStore()
    if kind == "local":
        return LocalStore(root / "local")
    return SQLiteStore(root / "load.db")


async def run_load_test(
    *,
    runs: int = 100,
    concurrency: int = 25,
    store_kind: StoreKind = "sqlite",
    work_dir: Path | None = None,
) -> LoadTestReport:
    """Execute ``runs`` concurrent runs and verify store, budget, and CAS lock invariants."""
    if runs < 1:
        raise ValueError("runs must be >= 1")
    if concurrency < 1:
        raise ValueError("concurrency must be >= 1")

    factory = _build_factory()
    runtime = InProcessRuntime()

    with tempfile.TemporaryDirectory(prefix="paf-load-") as tmp:
        root = work_dir if work_dir is not None else Path(tmp)
        store = _make_store(store_kind, root)
        sem = asyncio.Semaphore(concurrency)
        latencies_ms: list[float] = []

        async def _execute_one(index: int) -> bool:
            async with sem:
                t0 = time.perf_counter()
                tenant = f"tenant-{index % 4}"
                waiting = await factory.run(
                    f"item-{index}",
                    store=store,
                    runtime=runtime,
                    tenant=tenant,
                    tags=("load", tenant),
                    budget=Budget(max_wall_seconds=30.0, on_exceed="halt"),
                )
                if waiting.outcome != "waiting":
                    raise RuntimeError(f"run {index} expected waiting, got {waiting.outcome}")
                done = await factory.resume(
                    waiting.approve(by="operator"),
                    store=store,
                    runtime=runtime,
                    budget=Budget(max_wall_seconds=30.0, on_exceed="halt"),
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                latencies_ms.append(elapsed_ms)
                expected = f"verified:draft:item-{index}"
                if done.outcome != "passed" or done.output != expected:
                    raise RuntimeError(
                        f"run {index} failed: outcome={done.outcome!r}, output={done.output!r}"
                    )
                return True

        # Budget isolation: tight max_wall_seconds runs must fail cleanly while sibling runs pass.
        tight_count = min(5, max(1, runs // 20))

        async def _execute_tight_budget(index: int) -> bool:
            async with sem:
                res = await factory.run(
                    f"tight-{index}",
                    store=store,
                    runtime=runtime,
                    tenant="tenant-tight",
                    tags=("load", "tight"),
                    budget=Budget(max_wall_seconds=0.001, on_exceed="halt"),
                )
                if res.outcome == "errored" and any(
                    step.error_type == "BudgetExceeded" for step in res.steps
                ):
                    return True
                if res.outcome != "waiting":
                    return False
                done = await factory.resume(
                    res.approve(by="operator"),
                    store=store,
                    runtime=runtime,
                    budget=Budget(max_wall_seconds=0.001, on_exceed="halt"),
                )
                return done.outcome == "errored" and any(
                    step.error_type == "BudgetExceeded" for step in done.steps
                )

        t_start = time.perf_counter()
        results, tight_results = await asyncio.gather(
            asyncio.gather(*(_execute_one(i) for i in range(runs))),
            asyncio.gather(*(_execute_tight_budget(i) for i in range(tight_count))),
        )
        elapsed = time.perf_counter() - t_start

        # CAS / lock isolation: 8 concurrent resumes on a single waiting run -> exactly 1 winner.
        contested = await factory.run("contested-item", store=store, runtime=runtime)
        answer = contested.approve(by="operator")

        async def _try_resume() -> bool:
            try:
                resumed = await factory.resume(answer, store=store, runtime=runtime)
                return resumed.outcome == "passed"
            except (ApprovalRefused, RunConflict):
                return False

        cas_outcomes = await asyncio.gather(*(_try_resume() for _ in range(8)))
        cas_winners = sum(1 for ok in cas_outcomes if ok)
        cas_rejections = len(cas_outcomes) - cas_winners

        stored_runs = 0
        page_size = 1000
        updated_before = None
        before_run_id = None
        while True:
            page = await store.list_runs(
                factory="load-test",
                limit=page_size,
                updated_before=updated_before,
                before_run_id=before_run_id,
            )
            stored_runs += len(page)
            if len(page) < page_size:
                break
            last = page[-1]
            updated_before = last.updated_at
            before_run_id = last.run_id
        sorted_lat = sorted(latencies_ms)
        p50 = statistics.median(sorted_lat) if sorted_lat else 0.0
        p95 = _percentile(sorted_lat, 95.0)
        p99 = _percentile(sorted_lat, 99.0)

        report = LoadTestReport(
            store_kind=store_kind,
            total_runs=runs,
            concurrency=concurrency,
            passed_runs=sum(1 for ok in results if ok),
            budget_isolated_runs=sum(1 for ok in tight_results if ok),
            cas_winners=cas_winners,
            cas_rejections=cas_rejections,
            elapsed_seconds=elapsed,
            throughput_runs_per_sec=(runs / elapsed) if elapsed > 0 else 0.0,
            p50_ms=p50,
            p95_ms=p95,
            p99_ms=p99,
            stored_runs=stored_runs,
        )

        if report.passed_runs != runs:
            raise RuntimeError(f"expected {runs} passed runs, got {report.passed_runs}")
        if report.budget_isolated_runs != tight_count:
            raise RuntimeError(
                f"expected {tight_count} budget-isolated runs, got {report.budget_isolated_runs}"
            )
        if report.cas_winners != 1 or report.cas_rejections != 7:
            raise RuntimeError(
                f"CAS lock isolation violated: winners={report.cas_winners}, "
                f"rejections={report.cas_rejections}"
            )
        expected_total = runs + tight_count + 1
        if report.stored_runs != expected_total:
            raise RuntimeError(f"expected {expected_total} stored runs, found {report.stored_runs}")
        return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run concurrent load test for pydantic-ai-factory")
    parser.add_argument("--runs", type=int, default=100, help="Number of concurrent runs")
    parser.add_argument("--concurrency", type=int, default=25, help="Max in-flight runs")
    parser.add_argument(
        "--store",
        choices=("memory", "sqlite", "local"),
        default="sqlite",
        help="Store backend to benchmark",
    )
    args = parser.parse_args(argv)
    report = asyncio.run(
        run_load_test(runs=args.runs, concurrency=args.concurrency, store_kind=args.store)
    )
    print(
        f"load-test [{report.store_kind}]: {report.passed_runs}/{report.total_runs} passed, "
        f"{report.budget_isolated_runs} budget-isolated, CAS {report.cas_winners} winner / "
        f"{report.cas_rejections} rejected, {report.stored_runs} stored | "
        f"{report.throughput_runs_per_sec:.1f} runs/s "
        f"(p50={report.p50_ms:.1f}ms p95={report.p95_ms:.1f}ms p99={report.p99_ms:.1f}ms)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
