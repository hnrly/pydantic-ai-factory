"""Narrated terminal runner for the Pydantic AI Factory launch demo.

Run offline (no API key needed, reproduces the full gate-fail -> rework -> checkpoint arc):

    uv run python examples/launch-demo/demo.py --offline

Run live through Pydantic AI Gateway + Logfire:

    PYDANTIC_AI_GATEWAY_API_KEY=... LOGFIRE_TOKEN=... \\
        uv run python examples/launch-demo/demo.py
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from release_factory import (
    DEFAULT_DEMO_GOAL,
    DEFAULT_DEMO_MODEL,
    ReleasePlan,
    ReleaseVerdict,
    build_release_factory,
    configure_logfire,
    offline_demo_model,
)

from pydantic_ai_factory import Answer, Run, SQLiteStore

BOLD = "\033[1m"
DIM = "\033[2m"
GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
CYAN = "\033[36m"
RESET = "\033[0m"


def _fmt(code: str, text: str, *, colour: bool) -> str:
    return f"{code}{text}{RESET}" if colour else text


def _print_banner(
    say: Callable[[str], None],
    *,
    model_label: str,
    store_path: Path,
    logfire_on: bool,
    colour: bool,
) -> None:
    say(
        _fmt(
            BOLD + CYAN,
            "=== Pydantic AI Factory — Release Readiness Launch Demo ===",
            colour=colour,
        )
    )
    say(f"  Model:   {model_label}")
    say(f"  Store:   {store_path} (durable SQLite)")
    logfire_status = (
        "enabled (OTel spans streaming)"
        if logfire_on
        else "off (set LOGFIRE_TOKEN to stream spans)"
    )
    say(f"  Logfire: {logfire_status}")
    say("")
    say(_fmt(BOLD, "Factory shape:", colour=colour))
    say("  triage -> parallel_audit (security_scan || perf_audit + Python Gate + Rework)")
    say("         -> release_plan (Human Checkpoint)")
    say("         -> publish (ReleaseVerdict)")
    say("")


def _print_steps(
    run: Run, say: Callable[[str], None], *, colour: bool, start_index: int = 0
) -> None:
    for step in run.steps[start_index:]:
        if step.outcome in ("passed", "not_judged"):
            badge = _fmt(GREEN, "PASS", colour=colour)
        elif step.outcome == "failed":
            badge = _fmt(RED, "GATE FAIL -> REWORK", colour=colour)
        elif step.outcome == "waiting":
            badge = _fmt(YELLOW, "WAITING (HUMAN CHECKPOINT)", colour=colour)
        else:
            badge = _fmt(DIM, step.outcome.upper(), colour=colour)
        say(f"  [{badge}] {step.station} (attempt {step.attempt})")
        if step.decision is not None and step.decision.reasons:
            say(f"           verdict: {'; '.join(step.decision.reasons)}")
        elif step.reason:
            say(f"           reason:  {step.reason}")


def _print_plan(plan: ReleasePlan, say: Callable[[str], None], *, colour: bool) -> None:
    say("")
    say(
        _fmt(BOLD + YELLOW, f"--- Human Checkpoint: Release Plan {plan.version} ---", colour=colour)
    )
    for idx, item in enumerate(plan.rollout_steps, start=1):
        say(f"  {idx}. {item}")
    say(f"  Rollback: {plan.rollback_command}")
    say(f"  Notes:    {plan.release_notes}")
    say("")


def _prompt_decision(
    run: Run,
    ask: Callable[[str], str],
    *,
    auto: bool,
) -> Answer:
    if auto:
        return run.approve(by="release-manager", note="Approved automatically in --auto mode.")
    while True:
        choice = ask("Decision [a=Approve / c=Request changes / r=Reject]: ").strip().lower()
        if choice in ("a", "approve", ""):
            return run.approve(by="release-manager", note="Approved live during launch demo.")
        if choice in ("c", "changes"):
            note = (
                ask("What should the planner change? ").strip()
                or "Hold canary at 10% for 15 minutes."
            )
            return run.request_changes(by="release-manager", note=note)
        if choice in ("r", "reject"):
            note = ask("Reason for rejecting: ").strip() or "Blocked by release manager."
            return run.reject(by="release-manager", note=note)


async def run_demo(
    *,
    goal: str,
    model_name: str,
    offline: bool,
    store_path: Path,
    auto: bool,
    ask: Callable[[str], str] = input,
    say: Callable[[str], None] = print,
    colour: bool = True,
) -> Run:
    """Execute the full Release Readiness Factory demo and return the final ``Run``."""
    logfire_on = configure_logfire()
    model = offline_demo_model() if offline else model_name
    model_label = "offline scripted FunctionModel" if offline else model_name

    _print_banner(
        say,
        model_label=model_label,
        store_path=store_path,
        logfire_on=logfire_on,
        colour=colour,
    )

    factory = build_release_factory(model)
    store = SQLiteStore(store_path)

    say(_fmt(BOLD, "1. Starting run...", colour=colour))
    say(f"   Goal: {goal}")
    say("")

    run = await factory.run(goal, store=store)
    seen = 0
    _print_steps(run, say, colour=colour, start_index=seen)
    seen = len(run.steps)

    while run.outcome == "waiting" and run.waiting is not None:
        say("")
        say(f"   Run {run.run_id} durably paused in {store_path}.")
        last_step = run.steps[-1]
        if last_step.station == "release_plan" and last_step.output_ref is not None:
            artifact = await store.get(last_step.output_ref, ReleasePlan)
            _print_plan(artifact.payload, say, colour=colour)

        answer = _prompt_decision(run, ask, auto=auto)
        say(
            _fmt(
                BOLD, f"2. Resuming run {run.run_id} with {type(answer).__name__}...", colour=colour
            )
        )
        run = await factory.resume(answer, store=store)
        _print_steps(run, say, colour=colour, start_index=seen)
        seen = len(run.steps)

    say("")
    if run.outcome == "passed" and isinstance(run.output, ReleaseVerdict):
        say(
            _fmt(
                BOLD + GREEN,
                f"=== Release {run.output.version} APPROVED FOR PRODUCTION ===",
                colour=colour,
            )
        )
        say(f"  Summary: {run.output.summary}")
        for highlight in run.output.audit_highlights:
            say(f"  - {highlight}")
    else:
        say(_fmt(BOLD + RED, f"=== Run finished with outcome: {run.outcome} ===", colour=colour))

    say("")
    say(f"  Run ID (filter in Logfire by factory.run.id): {run.run_id}")
    if logfire_on:
        import logfire

        logfire.force_flush()
        say("  Logfire spans flushed.")
    return run


def main(argv: Sequence[str] | None = None) -> int:
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
    parser = argparse.ArgumentParser(
        prog="demo.py",
        description="Run the Pydantic AI Factory Release Readiness launch demo.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="use the scripted FunctionModel (no API key needed)",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("FACTORY_MODEL", DEFAULT_DEMO_MODEL),
        help="model string when running live (default: gateway/anthropic:claude-opus-5-5)",
    )
    parser.add_argument(
        "--goal",
        default=DEFAULT_DEMO_GOAL,
        help="release goal to evaluate",
    )
    parser.add_argument(
        "--store",
        type=Path,
        default=Path(".launch-demo.db"),
        help="SQLite file for durable runs and artifacts (default: .launch-demo.db)",
    )
    parser.add_argument(
        "--auto",
        action="store_true",
        help="approve the human checkpoint automatically (for CI or non-interactive playback)",
    )
    parser.add_argument(
        "--no-colour",
        action="store_true",
        help="disable ANSI colours",
    )
    args = parser.parse_args(argv)
    run = asyncio.run(
        run_demo(
            goal=args.goal,
            model_name=args.model,
            offline=args.offline,
            store_path=args.store,
            auto=args.auto,
            colour=not args.no_colour and sys.stdout.isatty(),
        )
    )
    return 0 if run.outcome == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
