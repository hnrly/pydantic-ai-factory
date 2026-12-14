"""Slack Events API trigger with v0 signing-secret verification and challenge handling."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from pydantic import Field

from ..contracts import Name, Record, check_name
from ..factory import Accept, Dispatcher, Factory, FactoryRuntime, Goal, Signal, SignalSink, Store
from ._base import (
    EventToGoal,
    TriggerError,
    TriggerResult,
    TriggerSignatureError,
    deliver_signal,
)
from ._webhook import header_value


def verify_slack_signature(
    body: bytes,
    timestamp: str | None,
    signature: str | None,
    signing_secret: str,
    *,
    tolerance_seconds: int = 300,
    clock: Callable[[], float] = time.time,
) -> None:
    """Verify Slack's ``X-Slack-Signature`` (v0) and timestamp replay window."""
    if not timestamp or not signature:
        raise TriggerSignatureError("missing Slack signature or timestamp header")
    try:
        ts = int(timestamp.strip())
    except ValueError as error:
        raise TriggerSignatureError(f"invalid Slack timestamp {timestamp!r}") from error
    if tolerance_seconds > 0 and abs(clock() - ts) > tolerance_seconds:
        raise TriggerSignatureError("Slack request timestamp is outside the replay tolerance")
    basestring = f"v0:{ts}:".encode() + body
    expected = (
        "v0=" + hmac.new(signing_secret.encode("utf-8"), basestring, hashlib.sha256).hexdigest()
    )
    if not hmac.compare_digest(signature.strip(), expected):
        raise TriggerSignatureError("Slack signature verification failed")


class SlackEvent(Record):
    """Structured Slack Events API payload emitted by :class:`SlackTrigger`."""

    event_type: str
    channel: str | None = None
    user: str | None = None
    text: str | None = None
    ts: str | None = None
    thread_ts: str | None = None
    team_id: str | None = None
    bot_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class SlackChallenge(Record):
    """Handshake returned for Slack's ``url_verification`` request."""

    challenge: str


def slack_goal(signal: Signal[Any]) -> Goal:
    """Default mapper turning a ``Signal[SlackEvent]`` into a :class:`Goal`."""
    event = signal.payload
    if not isinstance(event, SlackEvent):
        raise TriggerError(f"slack_goal expects a SlackEvent, got {type(event).__name__}")
    text = (event.text or "").strip()
    if not text:
        raise TriggerError("Slack event has no text to form a goal")
    context = f"Slack {event.event_type}"
    if event.channel:
        context += f" in {event.channel}"
    if event.user:
        context += f" from {event.user}"
    return Goal(f"{context}: {text}")


@dataclass(frozen=True)
class SlackTrigger:
    """Slack Events API trigger with v0 signing-secret verification and event filtering.

    Handles ``url_verification`` challenges cleanly without starting a run, ignores bot
    messages by default (``ignore_bots=True``), filters by ``event_types`` and ``channels``,
    and emits ``Signal[SlackEvent]``.
    """

    name: Name = "slack"
    source: Name | None = None
    signing_secret: str | None = None
    tolerance_seconds: int = 300
    event_types: tuple[str, ...] = ()
    channels: tuple[str, ...] = ()
    ignore_bots: bool = True
    to_goal: EventToGoal | None = None

    def __post_init__(self) -> None:
        if problem := check_name(self.name):
            raise TriggerError(f"trigger name {problem}")
        if self.source is None:
            object.__setattr__(self, "source", f"slack:{self.name}")
        elif problem := check_name(self.source):
            raise TriggerError(f"trigger source {problem}")
        object.__setattr__(self, "event_types", tuple(self.event_types))
        object.__setattr__(self, "channels", tuple(self.channels))

    def parse(
        self,
        body: bytes | str,
        headers: Mapping[str, str] | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> SlackEvent | SlackChallenge:
        """Verify the Slack signature (if configured) and parse the event or challenge."""
        raw = body.encode("utf-8") if isinstance(body, str) else body
        hdrs = headers or {}
        if self.signing_secret is not None:
            verify_slack_signature(
                raw,
                header_value(hdrs, "X-Slack-Request-Timestamp"),
                header_value(hdrs, "X-Slack-Signature"),
                self.signing_secret,
                tolerance_seconds=self.tolerance_seconds,
                clock=clock,
            )
        try:
            loaded: Any = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise TriggerError(f"Slack webhook body is not valid JSON: {error}") from error
        if not isinstance(loaded, dict):
            raise TriggerError("Slack webhook payload must be a JSON object")
        payload = cast(dict[str, Any], loaded)
        if payload.get("type") == "url_verification":
            challenge = payload.get("challenge")
            if not isinstance(challenge, str) or not challenge:
                raise TriggerError("Slack url_verification payload is missing challenge")
            return SlackChallenge(challenge=challenge)
        raw_inner = payload.get("event")
        if not isinstance(raw_inner, dict):
            raise TriggerError("Slack event_callback payload is missing 'event' object")
        inner = cast(dict[str, Any], raw_inner)
        event_type = inner.get("type")
        if not isinstance(event_type, str) or not event_type:
            raise TriggerError("Slack event is missing 'type'")

        def _s(mapping: dict[str, Any], key: str) -> str | None:
            val = mapping.get(key)
            return val if isinstance(val, str) else None

        return SlackEvent(
            event_type=event_type,
            channel=_s(inner, "channel"),
            user=_s(inner, "user"),
            text=_s(inner, "text"),
            ts=_s(inner, "ts"),
            thread_ts=_s(inner, "thread_ts"),
            team_id=_s(payload, "team_id"),
            bot_id=_s(inner, "bot_id"),
            payload=payload,
        )

    def matches(self, event: SlackEvent) -> bool:
        """Return whether ``event`` passes bot, event-type, and channel filters."""
        if self.ignore_bots and (
            event.bot_id is not None
            or event.payload.get("event", {}).get("subtype") == "bot_message"
        ):
            return False
        if self.event_types and event.event_type not in self.event_types:
            return False
        return not (self.channels and event.channel not in self.channels)

    def to_signal(
        self,
        body: bytes | str,
        headers: Mapping[str, str] | None = None,
        *,
        received_at: datetime | None = None,
        clock: Callable[[], float] = time.time,
    ) -> Signal[SlackEvent] | SlackChallenge | None:
        """Parse and filter a Slack Events API request."""
        parsed = self.parse(body, headers, clock=clock)
        if isinstance(parsed, SlackChallenge):
            return parsed
        if not self.matches(parsed):
            return None
        return Signal(parsed, source=self.source, received_at=received_at)

    async def handle(
        self,
        body: bytes | str,
        headers: Mapping[str, str] | None = None,
        *,
        sink: SignalSink | None = None,
        scope_key: str | None = None,
        idempotency_key: str | None = None,
        factory: Factory | None = None,
        store: Store | None = None,
        dispatcher: Dispatcher | None = None,
        runtime: FactoryRuntime | None = None,
        accept: Accept | None = None,
        to_goal: EventToGoal | None = None,
        by: str | None = None,
        start_run: bool = False,
        deps: Any = None,
        tenant: str | None = None,
        tags: Sequence[str] = (),
        received_at: datetime | None = None,
        clock: Callable[[], float] = time.time,
    ) -> TriggerResult:
        """Verify, filter, and deliver one Slack Events API request into intake or a sink."""
        parsed = self.to_signal(body, headers, received_at=received_at, clock=clock)
        if isinstance(parsed, SlackChallenge):
            return TriggerResult(
                trigger=self.name,
                status="challenge",
                challenge=parsed.challenge,
            )
        if parsed is None:
            return TriggerResult(trigger=self.name, status="ignored")
        event = parsed.payload
        raw_event_id = event.payload.get("event_id")
        default_key = raw_event_id if isinstance(raw_event_id, str) else event.ts
        return await deliver_signal(
            self.name,
            parsed,
            sink=sink,
            scope_key=scope_key or event.channel or "default",
            idempotency_key=idempotency_key or default_key,
            factory=factory,
            store=store,
            dispatcher=dispatcher,
            runtime=runtime,
            accept=accept,
            to_goal=to_goal or self.to_goal,
            by=by,
            start_run=start_run,
            deps=deps,
            tenant=tenant,
            tags=tags,
        )
