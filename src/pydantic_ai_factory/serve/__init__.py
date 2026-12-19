"""Serve a factory: a queue of jobs in SQLite, a worker that does them, and a board.

This module is optional. ``SQLiteDispatcher`` and ``work`` import only the standard
library and the core, so a factory can be served without writing a queue.
``SQLiteDispatcher`` is one :class:`~pydantic_ai_factory.Dispatcher`; a deployment's own
queue, or a durable engine, may fill the same seam.

``board_app`` serves the factory as a board, a web page of cards moving across its
stations. It needs the ``[web]`` extra: ``pip install "pydantic-ai-factory[web]"``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from pydantic_ai.models import Model

from .._redaction import DEFAULT_REDACTOR, SecretRedactor
from ..contracts import FactoryError
from ..factory import (
    Actor,
    AuthAction,
    Authorizer,
    CheckpointAuthorizer,
    Dispatcher,
    Factory,
    RuntimeDispatcher,
    Store,
    UnauthorizedAnswerError,
    runtime_dispatcher,
)
from ._sqlite import MINIMUM_SQLITE, STARTED_AGAIN, SQLiteDispatcher, SQLiteTooOld, utc_now
from ._worker import work

if TYPE_CHECKING:
    from fastapi import FastAPI, Request

WEB_EXTRA = 'pip install "pydantic-ai-factory[web]"'
"""The command that installs what the board needs, quoted in errors when it is missing."""


class BoardUnsupported(FactoryError):
    """The board cannot serve this factory, because its first station takes no goal.

    The board starts runs from a goal a person types, so the factory's first station
    must take a ``Goal`` or a ``str``.
    """


def board_app(
    build_factory: Callable[[Model | str], Factory],
    store: Store,
    dispatcher: Dispatcher,
    *,
    who: Callable[[Request], str | None] | None = None,
    actor_of: Callable[[Request], Actor | None] | None = None,
    authorizer: Authorizer | None = None,
    sse_interval: float = 1.0,
    redactor: SecretRedactor | None = DEFAULT_REDACTOR,
) -> FastAPI:
    """Serve a factory as a board: a FastAPI app with the API under ``/api`` and the page at ``/``.

    The web process never runs the factory, so it needs no model key. It builds the
    factory with ``build_factory(TestModel())`` only to read its shape and digest and to
    call its renderers. It reads runs from ``store``, and queues starts and answers on
    ``dispatcher`` for a worker, such as :func:`work`, to do.

    ``actor_of`` reads the :class:`Actor` (id and roles) making a request. When omitted,
    ``who`` (or ``X-Factory-Name`` + optional ``X-Factory-Roles``) is used instead.
    ``authorizer`` enforces RBAC and ``Checkpoint(approvers=...)`` (defaulting to
    :class:`CheckpointAuthorizer`), returning HTTP 403 on unauthorized actions.
    ``GET /api/board/events`` streams live board updates over Server-Sent Events.

    Raises :class:`BoardUnsupported` when the factory's first station takes neither a
    ``Goal`` nor a ``str``, and ``ImportError`` without the ``[web]`` extra.
    """
    try:
        from ._board import app as board
    except ModuleNotFoundError as error:
        if error.name not in ("fastapi", "starlette") and not str(error.name).startswith(
            ("fastapi.", "starlette.")
        ):
            raise
        raise ImportError(
            f"board_app needs FastAPI, which comes with the [web] extra: {WEB_EXTRA}"
        ) from error
    return board.board_app(
        build_factory,
        store,
        dispatcher,
        who=who,
        actor_of=actor_of,
        authorizer=authorizer,
        sse_interval=sse_interval,
        redactor=redactor,
    )


__all__ = [
    "MINIMUM_SQLITE",
    "STARTED_AGAIN",
    "WEB_EXTRA",
    "Actor",
    "AuthAction",
    "Authorizer",
    "BoardUnsupported",
    "CheckpointAuthorizer",
    "RuntimeDispatcher",
    "SQLiteDispatcher",
    "SQLiteTooOld",
    "UnauthorizedAnswerError",
    "board_app",
    "runtime_dispatcher",
    "utc_now",
    "work",
]
