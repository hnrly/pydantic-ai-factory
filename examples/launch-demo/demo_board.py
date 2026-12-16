"""Serve the Release Readiness Factory on the interactive Web Board.

Terminal 1 — start the web board (needs no model key):

    uv run uvicorn demo_board:app --app-dir examples/launch-demo --port 8000

Terminal 2 — start the worker (offline scripted mode, or live with Pydantic AI Gateway):

    uv run python examples/launch-demo/demo_board.py --offline
    # or live with Gateway + Logfire:
    PYDANTIC_AI_GATEWAY_API_KEY=... LOGFIRE_TOKEN=... \\
        uv run python examples/launch-demo/demo_board.py
"""

from __future__ import annotations

import argparse
import logging
import os
from collections.abc import Sequence

from release_factory import (
    DEFAULT_DEMO_MODEL,
    build_release_factory,
    configure_logfire,
    offline_demo_model,
)

from pydantic_ai_factory import SQLiteStore
from pydantic_ai_factory.serve import SQLiteDispatcher, board_app, work

DB = os.environ.get("LAUNCH_DEMO_DB", ".launch-demo-board.db")
store = SQLiteStore(DB)
dispatcher = SQLiteDispatcher(DB)

app = board_app(build_release_factory, store, dispatcher)


def main(argv: Sequence[str] | None = None) -> int:
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
    parser = argparse.ArgumentParser(
        prog="demo_board.py",
        description="Run the worker backing the Release Readiness launch-demo board.",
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
        "--until-idle",
        action="store_true",
        help="stop once no job is queued",
    )
    args = parser.parse_args(argv)

    logfire_on = configure_logfire()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    model = offline_demo_model() if args.offline else args.model
    label = "offline scripted FunctionModel" if args.offline else str(args.model)
    logfire_label = "on" if logfire_on else "off"
    print(
        f"Launch-demo worker started on {label} (store={DB}, logfire={logfire_label}).",
        flush=True,
    )
    work(build_release_factory, store, dispatcher, model=model, until_idle=args.until_idle)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
