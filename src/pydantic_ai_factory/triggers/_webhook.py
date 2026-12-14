"""Generic HTTP webhook trigger with constant-time HMAC-SHA256 verification."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import Field

from ..contracts import Name, Record, check_name
from ..factory import Accept, Dispatcher, Factory, FactoryRuntime, Signal, SignalSink, Store
from ._base import (
    EventToGoal,
    TriggerError,
    TriggerResult,
    TriggerSignatureError,
    deliver_signal,
)


def header_value(headers: Mapping[str, str], name: str) -> str | None:
    """Case-insensitive header lookup."""
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def verify_hmac_sha256(
    body: bytes,
    signature: str | None,
    secret: str,
    *,
    prefix: str = "sha256=",
) -> None:
    """Verify an HMAC-SHA256 webhook signature in constant time.

    Raises :class:`TriggerSignatureError` when ``signature`` is missing or does not match.
    """
    if not signature:
        raise TriggerSignatureError("missing webhook signature header")
    expected = prefix + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature.strip(), expected):
        raise TriggerSignatureError("webhook signature verification failed")


class WebhookEvent(Record):
    """Typed payload emitted by :class:`WebhookTrigger`."""

    event_type: str | None = None
    delivery_id: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    payload: Any = None


@dataclass(frozen=True)
class WebhookTrigger:
    """Generic HTTP webhook trigger that verifies signatures and emits ``Signal[WebhookEvent]``.

    Set ``secret`` to enforce constant-time HMAC-SHA256 verification against
    ``signature_header`` (default ``X-Hub-Signature-256`` with ``sha256=`` prefix).
    Provide ``event_filter`` to ignore events that should not reach factory intake.
    """

    name: Name = "webhook"
    source: Name | None = None
    secret: str | None = None
    signature_header: str = "X-Hub-Signature-256"
    signature_prefix: str = "sha256="
    event_type_header: str = "X-Event-Type"
    delivery_id_header: str = "X-Delivery-Id"
    event_filter: Callable[[WebhookEvent], bool] | None = None
    to_goal: EventToGoal | None = None

    def __post_init__(self) -> None:
        if problem := check_name(self.name):
            raise TriggerError(f"trigger name {problem}")
        if self.source is None:
            object.__setattr__(self, "source", f"webhook:{self.name}")
        elif problem := check_name(self.source):
            raise TriggerError(f"trigger source {problem}")

    def parse(
        self,
        body: bytes | str,
        headers: Mapping[str, str] | None = None,
    ) -> WebhookEvent:
        """Verify the signature (when ``secret`` is set) and parse ``body`` as JSON."""
        raw = body.encode("utf-8") if isinstance(body, str) else body
        hdrs = dict(headers) if headers is not None else {}
        if self.secret is not None:
            verify_hmac_sha256(
                raw,
                header_value(hdrs, self.signature_header),
                self.secret,
                prefix=self.signature_prefix,
            )
        try:
            payload: Any = json.loads(raw.decode("utf-8")) if raw.strip() else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise TriggerError(f"webhook body is not valid JSON: {error}") from error
        return WebhookEvent(
            event_type=header_value(hdrs, self.event_type_header),
            delivery_id=header_value(hdrs, self.delivery_id_header),
            headers={k.lower(): v for k, v in hdrs.items()},
            payload=payload,
        )

    def to_signal(
        self,
        body: bytes | str,
        headers: Mapping[str, str] | None = None,
        *,
        received_at: datetime | None = None,
    ) -> Signal[WebhookEvent] | None:
        """Parse a webhook request into ``Signal[WebhookEvent]``, or ``None`` if filtered out."""
        event = self.parse(body, headers)
        if self.event_filter is not None and not self.event_filter(event):
            return None
        return Signal(event, source=self.source, received_at=received_at)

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
    ) -> TriggerResult:
        """Verify, filter, and deliver one webhook request into intake or a ``SignalSink``."""
        signal = self.to_signal(body, headers, received_at=received_at)
        if signal is None:
            return TriggerResult(trigger=self.name, status="ignored")
        key = idempotency_key or signal.payload.delivery_id
        if key is None:
            lowered = {k.lower(): v for k, v in (headers or {}).items()}
            key = lowered.get("x-delivery-id") or lowered.get("x-request-id")
        return await deliver_signal(
            self.name,
            signal,
            sink=sink,
            scope_key=scope_key,
            idempotency_key=key,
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
