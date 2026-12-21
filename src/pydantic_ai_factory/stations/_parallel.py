"""Parallel: structured fan-out / fan-in as a regular Station."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, TypeVar

import anyio
from pydantic import BaseModel

from ..contracts import check_name
from ..gates import Gate
from ._budget import Budget
from ._station import (
    Checkpoint,
    Station,
    StationContext,
    StationDefinitionError,
    StationResult,
)

InT = TypeVar("InT")


def Parallel(
    name: str,
    branches: Sequence[Station[InT, Any]],
    *,
    gate: Gate[dict[str, Any]] | None = None,
    approval: bool | Checkpoint = False,
    version: str = "0",
    budget: Budget | None = None,
) -> Station[InT, dict[str, Any]]:
    """Build a :class:`Station` that fans out ``input`` across ``branches`` concurrently.

    Every branch runs with the same input inside an ``anyio`` task group, records its
    :class:`StationResult` as evidence on the parallel station, and contributes its usage
    to the parallel station's :class:`UsageSummary`. The station returns a dictionary
    mapping each branch's name to its output payload, which an optional join ``gate`` can
    judge deterministically.
    """
    problems: list[str] = []
    if problem := check_name(name):
        problems.append(f"the name {problem}")
    branch_tuple = tuple(branches)
    if len(branch_tuple) < 2:
        problems.append("Parallel requires at least two branch stations")
    for branch in branch_tuple:
        if not isinstance(branch, Station):  # pyright: ignore[reportUnnecessaryIsInstance]
            problems.append(f"every branch must be a Station, not {branch!r}")
    if problems:
        raise StationDefinitionError(f"parallel station {name!r}", problems)

    branch_names = [branch.name for branch in branch_tuple]
    for duplicate in sorted({n for n in branch_names if branch_names.count(n) > 1}):
        problems.append(f"branch name {duplicate!r} is used more than once")

    input_types = {branch.input_type for branch in branch_tuple if branch.input_type is not Any}
    if len(input_types) > 1:
        names = ", ".join(sorted(getattr(t, "__name__", repr(t)) for t in input_types))
        problems.append(f"all branches must accept the same input type, found: {names}")
    if problems:
        raise StationDefinitionError(f"parallel station {name!r}", problems)

    common_input: Any = next(iter(input_types), Any)

    async def _run_parallel(ctx: StationContext[Any], item: Any) -> dict[str, Any]:
        session = ctx._session  # pyright: ignore[reportPrivateUsage]
        results: dict[str, StationResult] = {}

        async def _run_branch(branch: Station[Any, Any]) -> None:
            res = await branch.run(
                item,
                store=session.store,
                deps=ctx.deps,
                run_id=f"{ctx.run_id}:{name}:{branch.name}",
                attempt=ctx.attempt,
                feedback=ctx.feedback,
                goal_id=session.goal_id,
                budget=session.budget,
                prior_usage=session.prior_usage,
            )
            results[branch.name] = res

        async with anyio.create_task_group() as tg:
            for branch in branch_tuple:
                tg.start_soon(_run_branch, branch)

        outputs: dict[str, Any] = {}
        for branch in branch_tuple:
            res = results[branch.name]
            session.usage = session.usage + res.usage
            await ctx.record(res, type=f"BranchResult:{branch.name}")
            if res.outcome == "did_not_run":
                raise RuntimeError(
                    f"parallel branch {branch.name!r} did not run: {res.reason or 'unknown error'}"
                )
            if res.outcome == "waiting":
                raise RuntimeError(
                    f"parallel branch {branch.name!r} paused for human input; "
                    "put checkpoints after Parallel instead of inside a branch"
                )
            if res.output_ref is None:
                raise RuntimeError(f"parallel branch {branch.name!r} produced no output")
            stored = await session.store.get(res.output_ref, branch.output_type)
            payload = stored.payload
            outputs[branch.name] = (
                payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
            )
        return outputs

    return Station(
        name=name,
        function=_run_parallel,
        input_type=common_input,
        output_type=dict[str, Any],
        gate=gate,
        version=version,
        agents=(),
        approval=approval,
        budget=budget,
    )
