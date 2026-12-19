"""Typed external triggers converting webhooks, cron, GitHub, and Slack events into Signals.

Every trigger in this module produces a typed :class:`~pydantic_ai_factory.Signal` and
delivers it into :meth:`~pydantic_ai_factory.Factory.intake` (or a caller-supplied mapper),
optionally queueing a :class:`~pydantic_ai_factory.Job` on a
:class:`~pydantic_ai_factory.Dispatcher` or starting a run via a
:class:`~pydantic_ai_factory.FactoryRuntime`.
"""

from __future__ import annotations

from ..factory import InProcessSignalSink, SignalReceipt, SignalSink
from ._base import (
    EventToGoal,
    Trigger,
    TriggerError,
    TriggerResult,
    TriggerSignatureError,
    TriggerStatus,
    deliver_signal,
)
from ._cron import CronEvent, CronSchedule, CronTrigger
from ._fastapi import HTTPTrigger, trigger_router
from ._github import GitHubEvent, GitHubTrigger, github_goal
from ._slack import (
    SlackChallenge,
    SlackEvent,
    SlackTrigger,
    slack_goal,
    verify_slack_signature,
)
from ._webhook import WebhookEvent, WebhookTrigger, verify_hmac_sha256

__all__ = [
    "CronEvent",
    "CronSchedule",
    "CronTrigger",
    "EventToGoal",
    "GitHubEvent",
    "GitHubTrigger",
    "HTTPTrigger",
    "InProcessSignalSink",
    "SignalReceipt",
    "SignalSink",
    "SlackChallenge",
    "SlackEvent",
    "SlackTrigger",
    "Trigger",
    "TriggerError",
    "TriggerResult",
    "TriggerSignatureError",
    "TriggerStatus",
    "WebhookEvent",
    "WebhookTrigger",
    "deliver_signal",
    "github_goal",
    "slack_goal",
    "trigger_router",
    "verify_hmac_sha256",
    "verify_slack_signature",
]
