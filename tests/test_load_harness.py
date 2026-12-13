"""Concurrent-run load test suite verifying store/runtime stability and budget/lock isolation."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.load_test import run_load_test


@pytest.mark.anyio
async def test_100_concurrent_runs_sqlite_stability_budget_and_cas_isolation(
    tmp_path: Path,
) -> None:
    report = await run_load_test(
        runs=100,
        concurrency=25,
        store_kind="sqlite",
        work_dir=tmp_path,
    )
    assert report.passed_runs == 100
    assert report.budget_isolated_runs == 5
    assert report.cas_winners == 1
    assert report.cas_rejections == 7
    assert report.stored_runs == 106
    assert report.throughput_runs_per_sec > 0


@pytest.mark.anyio
async def test_100_concurrent_runs_memory_store_stability() -> None:
    report = await run_load_test(
        runs=100,
        concurrency=25,
        store_kind="memory",
    )
    assert report.passed_runs == 100
    assert report.budget_isolated_runs == 5
    assert report.cas_winners == 1
    assert report.cas_rejections == 7
    assert report.stored_runs == 106
