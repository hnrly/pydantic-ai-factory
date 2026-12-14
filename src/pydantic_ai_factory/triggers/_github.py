"""GitHub webhook trigger with HMAC-SHA256 verification and event/action/label filtering."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from pydantic import Field

from ..contracts import Name, Record, check_name
from ..factory import Accept, Dispatcher, Factory, FactoryRuntime, Goal, Signal, SignalSink, Store
from ._base import EventToGoal, TriggerError, TriggerResult, deliver_signal
from ._webhook import header_value, verify_hmac_sha256


class GitHubEvent(Record):
    """Structured GitHub webhook event emitted by :class:`GitHubTrigger`."""

    event: str
    action: str | None = None
    delivery_id: str | None = None
    repository: str | None = None
    sender: str | None = None
    number: int | None = None
    title: str | None = None
    body: str | None = None
    labels: tuple[str, ...] = ()
    url: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


def github_goal(signal: Signal[Any]) -> Goal:
    """Default mapper turning a ``Signal[GitHubEvent]`` into a :class:`Goal`."""
    event = signal.payload
    if not isinstance(event, GitHubEvent):
        raise TriggerError(f"github_goal expects a GitHubEvent, got {type(event).__name__}")
    parts: list[str] = []
    header = f"GitHub {event.event}"
    if event.action:
        header += f" ({event.action})"
    if event.repository:
        header += f" in {event.repository}"
    if event.number is not None:
        header += f" #{event.number}"
    if event.title:
        header += f": {event.title}"
    parts.append(header)
    if event.body:
        parts.append(event.body.strip())
    if event.url:
        parts.append(f"Reference: {event.url}")
    return Goal("\n\n".join(parts))


def _as_dict(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return cast(dict[str, Any], value)
    return None


def _opt_str(mapping: dict[str, Any] | None, key: str) -> str | None:
    if mapping is None:
        return None
    val = mapping.get(key)
    return val if isinstance(val, str) else None


def _extract_github_event(
    event_name: str, delivery_id: str | None, payload: dict[str, Any]
) -> GitHubEvent:
    repository = _opt_str(_as_dict(payload.get("repository")), "full_name")
    sender = _opt_str(_as_dict(payload.get("sender")), "login")
    action = _opt_str(payload, "action")

    subject: dict[str, Any] | None = None
    for key in ("issue", "pull_request", "discussion", "release"):
        candidate = _as_dict(payload.get(key))
        if candidate is not None:
            subject = candidate
            break

    comment = _as_dict(payload.get("comment"))
    number: int | None = None
    title: str | None = None
    body: str | None = None
    url: str | None = None
    labels: list[str] = []

    if subject is not None:
        raw_num = subject.get("number")
        if isinstance(raw_num, int):
            number = raw_num
        title = _opt_str(subject, "title") or _opt_str(subject, "name")
        body = _opt_str(subject, "body")
        url = _opt_str(subject, "html_url")
        raw_labels = subject.get("labels")
        if isinstance(raw_labels, list):
            for item in cast(list[Any], raw_labels):
                item_dict = _as_dict(item)
                if item_dict is not None:
                    label_name = _opt_str(item_dict, "name")
                    if label_name is not None:
                        labels.append(label_name)
                elif isinstance(item, str):
                    labels.append(item)

    if comment is not None:
        comment_body = _opt_str(comment, "body")
        if comment_body is not None:
            body = comment_body
        comment_url = _opt_str(comment, "html_url")
        if comment_url is not None:
            url = comment_url

    return GitHubEvent(
        event=event_name,
        action=action,
        delivery_id=delivery_id,
        repository=repository,
        sender=sender,
        number=number,
        title=title,
        body=body,
        labels=tuple(labels),
        url=url,
        payload=payload,
    )


@dataclass(frozen=True)
class GitHubTrigger:
    """GitHub webhook trigger with HMAC-SHA256 verification and declarative filtering.

    Verifies ``X-Hub-Signature-256`` when ``secret`` is provided, parses ``X-GitHub-Event``
    and ``X-GitHub-Delivery``, filters by ``events``, ``actions``, ``labels``, and
    ``repositories``, and emits ``Signal[GitHubEvent]``.
    """

    name: Name = "github"
    source: Name | None = None
    secret: str | None = None
    events: tuple[str, ...] = ()
    actions: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    repositories: tuple[str, ...] = ()
    to_goal: EventToGoal | None = None

    def __post_init__(self) -> None:
        if problem := check_name(self.name):
            raise TriggerError(f"trigger name {problem}")
        if self.source is None:
            object.__setattr__(self, "source", f"github:{self.name}")
        elif problem := check_name(self.source):
            raise TriggerError(f"trigger source {problem}")
        object.__setattr__(self, "events", tuple(self.events))
        object.__setattr__(self, "actions", tuple(self.actions))
        object.__setattr__(self, "labels", tuple(self.labels))
        object.__setattr__(self, "repositories", tuple(self.repositories))

    def parse(
        self,
        body: bytes | str,
        headers: Mapping[str, str],
    ) -> GitHubEvent:
        """Verify the GitHub webhook signature (if configured) and parse the payload."""
        raw = body.encode("utf-8") if isinstance(body, str) else body
        if self.secret is not None:
            verify_hmac_sha256(
                raw,
                header_value(headers, "X-Hub-Signature-256"),
                self.secret,
                prefix="sha256=",
            )
        event_name = header_value(headers, "X-GitHub-Event")
        if not event_name:
            raise TriggerError("missing X-GitHub-Event header")
        delivery_id = header_value(headers, "X-GitHub-Delivery")
        try:
            loaded: Any = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise TriggerError(f"GitHub webhook body is not valid JSON: {error}") from error
        payload = _as_dict(loaded)
        if payload is None:
            raise TriggerError("GitHub webhook payload must be a JSON object")
        return _extract_github_event(event_name, delivery_id, payload)

    def matches(self, event: GitHubEvent) -> bool:
        """Return whether ``event`` passes this trigger's event/action/label/repo filters."""
        if self.events and event.event not in self.events:
            return False
        if self.actions and event.action not in self.actions:
            return False
        if self.repositories and event.repository not in self.repositories:
            return False
        return not (self.labels and not (set(self.labels) & set(event.labels)))

    def to_signal(
        self,
        body: bytes | str,
        headers: Mapping[str, str],
        *,
        received_at: datetime | None = None,
    ) -> Signal[GitHubEvent] | None:
        """Parse and filter a GitHub webhook request into ``Signal[GitHubEvent]``."""
        event = self.parse(body, headers)
        if not self.matches(event):
            return None
        return Signal(event, source=self.source, received_at=received_at)

    async def handle(
        self,
        body: bytes | str,
        headers: Mapping[str, str],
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
        """Verify, filter, and deliver one GitHub webhook event into intake or a ``SignalSink``."""
        signal = self.to_signal(body, headers, received_at=received_at)
        if signal is None:
            return TriggerResult(trigger=self.name, status="ignored")
        event = signal.payload
        return await deliver_signal(
            self.name,
            signal,
            sink=sink,
            scope_key=scope_key or event.repository or "default",
            idempotency_key=idempotency_key or event.delivery_id,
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
