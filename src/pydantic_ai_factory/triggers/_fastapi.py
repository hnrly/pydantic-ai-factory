"""Optional FastAPI router mounting HTTP triggers under ``/triggers/{name}``."""

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ..factory import Accept, Dispatcher, Factory, FactoryRuntime, SignalSink, Store
from ._base import EventToGoal, TriggerError, TriggerSignatureError
from ._github import GitHubTrigger
from ._slack import SlackTrigger
from ._webhook import WebhookTrigger

if TYPE_CHECKING:
    from fastapi import APIRouter

HTTPTrigger = WebhookTrigger | GitHubTrigger | SlackTrigger
"""Any trigger that handles inbound HTTP webhook requests."""

WEB_EXTRA = 'pip install "pydantic-ai-factory[web]"'


def trigger_router(
    triggers: Sequence[HTTPTrigger],
    *,
    sink: SignalSink | None = None,
    scope_key: str | None = None,
    factory: Factory | None = None,
    store: Store | None = None,
    dispatcher: Dispatcher | None = None,
    runtime: FactoryRuntime | None = None,
    accept: Accept | None = None,
    to_goal: EventToGoal | None = None,
    start_run: bool = False,
    prefix: str = "/triggers",
    max_body_bytes: int = 1_048_576,
) -> "APIRouter":
    """Build a FastAPI ``APIRouter`` exposing ``POST {prefix}/{trigger.name}`` for each trigger.

    Returns ``200`` with ``{"challenge": ...}`` for Slack ``url_verification`` handshakes,
    ``202`` for accepted/declined/ignored events, ``401`` on signature failure, ``413``
    when the request body exceeds ``max_body_bytes``, and ``400`` on malformed payloads.
    Requires the ``[web]`` extra.
    """
    try:
        from fastapi import APIRouter, HTTPException, Request
        from fastapi.responses import JSONResponse
    except ModuleNotFoundError as error:
        if error.name not in ("fastapi", "starlette") and not str(error.name).startswith(
            ("fastapi.", "starlette.")
        ):
            raise
        raise ImportError(
            f"trigger_router needs FastAPI, which comes with the [web] extra: {WEB_EXTRA}"
        ) from error

    by_name: dict[str, HTTPTrigger] = {}
    for trigger in triggers:
        if trigger.name in by_name:
            raise TriggerError(f"duplicate trigger name {trigger.name!r}")
        by_name[trigger.name] = trigger

    router = APIRouter(prefix=prefix)

    @router.post("/{trigger_name}", status_code=202)
    async def receive(trigger_name: str, request: Request) -> JSONResponse:
        trigger = by_name.get(trigger_name)
        if trigger is None:
            raise HTTPException(404, f"Unknown trigger {trigger_name!r}.")
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > max_body_bytes:
                raise HTTPException(413, f"Webhook body exceeds max_body_bytes ({max_body_bytes}).")
            chunks.append(chunk)
        body = b"".join(chunks)
        headers = dict(request.headers)
        try:
            result = await trigger.handle(
                body,
                headers,
                sink=sink,
                scope_key=scope_key,
                factory=factory,
                store=store,
                dispatcher=dispatcher,
                runtime=runtime,
                accept=accept,
                to_goal=to_goal,
                start_run=start_run,
            )
        except TriggerSignatureError as error:
            raise HTTPException(401, str(error)) from error
        except TriggerError as error:
            raise HTTPException(400, str(error)) from error

        if result.status == "challenge":
            return JSONResponse(status_code=200, content={"challenge": result.challenge})
        payload: dict[str, Any] = {
            "trigger": result.trigger,
            "status": result.status,
        }
        if result.job is not None:
            payload["job_id"] = result.job.job_id
            payload["run_id"] = result.job.run_id
        elif result.run is not None:
            payload["run_id"] = result.run.run_id
        if result.receipt is not None:
            payload["signal_id"] = result.receipt.signal_id
            payload["transport"] = result.receipt.transport
            payload["target_id"] = result.receipt.target_id
            if result.receipt.run_id is not None:
                payload["run_id"] = result.receipt.run_id
        return JSONResponse(status_code=202, content=payload)

    return router
