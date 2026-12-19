"""Scheduled cron trigger using a pure-Python 5-field cron expression parser."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime

from ..contracts import Name, Record, check_name
from ..factory import Accept, Dispatcher, Factory, FactoryRuntime, Signal, SignalSink, Store
from ._base import EventToGoal, TriggerError, TriggerResult, deliver_signal


def _parse_cron_field(expr: str, minimum: int, maximum: int, field_name: str) -> frozenset[int]:
    values: set[int] = set()
    for part in expr.split(","):
        part = part.strip()
        if not part:
            raise TriggerError(f"empty segment in cron {field_name} field {expr!r}")
        step = 1
        if "/" in part:
            base, raw_step = part.split("/", 1)
            try:
                step = int(raw_step)
            except ValueError as error:
                raise TriggerError(
                    f"invalid step {raw_step!r} in cron {field_name} field {expr!r}"
                ) from error
            if step <= 0:
                raise TriggerError(f"step must be positive in cron {field_name} field {expr!r}")
        else:
            base = part

        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            raw_start, raw_end = base.split("-", 1)
            try:
                start, end = int(raw_start), int(raw_end)
            except ValueError as error:
                raise TriggerError(
                    f"invalid range {base!r} in cron {field_name} field {expr!r}"
                ) from error
            if start > end:
                raise TriggerError(
                    f"range start {start} > end {end} in cron {field_name} field {expr!r}"
                )
        else:
            try:
                val = int(base)
            except ValueError as error:
                raise TriggerError(
                    f"invalid value {base!r} in cron {field_name} field {expr!r}"
                ) from error
            start = val
            end = maximum if "/" in part else val

        if start < minimum or end > maximum:
            raise TriggerError(
                f"cron {field_name} value out of range [{minimum}, {maximum}] in {expr!r}"
            )
        values.update(range(start, end + 1, step))

    if not values:
        raise TriggerError(f"cron {field_name} field {expr!r} matched no values")
    return frozenset(values)


@dataclass(frozen=True)
class CronSchedule:
    """Standard 5-field cron schedule (``minute hour day-of-month month day-of-week``).

    Day-of-week accepts ``0`` or ``7`` for Sunday, ``1`` for Monday through ``6`` for Saturday.
    """

    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days_of_month: frozenset[int]
    months: frozenset[int]
    days_of_week: frozenset[int]
    dom_wildcard: bool
    dow_wildcard: bool

    @classmethod
    def parse(cls, expression: str) -> CronSchedule:
        """Parse a 5-field cron expression. Raises :class:`TriggerError` on invalid syntax."""
        fields = expression.strip().split()
        if len(fields) != 5:
            raise TriggerError(
                "cron expression must have 5 fields (minute hour dom month dow), "
                f"got {expression!r}"
            )
        minute_s, hour_s, dom_s, month_s, dow_s = fields
        minutes = _parse_cron_field(minute_s, 0, 59, "minute")
        hours = _parse_cron_field(hour_s, 0, 23, "hour")
        doms = _parse_cron_field(dom_s, 1, 31, "day-of-month")
        months = _parse_cron_field(month_s, 1, 12, "month")
        raw_dows = _parse_cron_field(dow_s, 0, 7, "day-of-week")
        # Normalize 7 (Sunday) to 0.
        dows = frozenset(0 if d == 7 else d for d in raw_dows)
        return cls(
            expression=expression.strip(),
            minutes=minutes,
            hours=hours,
            days_of_month=doms,
            months=months,
            days_of_week=dows,
            dom_wildcard=dom_s.strip() == "*" or dom_s.strip().startswith("*/"),
            dow_wildcard=dow_s.strip() == "*" or dow_s.strip().startswith("*/"),
        )

    def matches(self, at: datetime) -> bool:
        """Return whether ``at`` (truncated to the minute) satisfies this cron schedule."""
        if (
            at.minute not in self.minutes
            or at.hour not in self.hours
            or at.month not in self.months
        ):
            return False
        # Convert Python weekday (Mon=0..Sun=6) to cron weekday (Sun=0, Mon=1..Sat=6).
        cron_dow = (at.weekday() + 1) % 7
        dom_ok = at.day in self.days_of_month
        dow_ok = cron_dow in self.days_of_week
        if not self.dom_wildcard and not self.dow_wildcard:
            return dom_ok or dow_ok
        return dom_ok and dow_ok

    def next_run(self, after: datetime) -> datetime:
        """Return the next datetime strictly after ``after`` matching this schedule.

        When ``after`` is timezone-aware, candidate instants are stepped in UTC and
        converted back to ``after.tzinfo`` so spring-forward nonexistent local times
        are skipped and autumn repeated hours advance monotonically.
        """
        if after.tzinfo is not None:
            return self._next_run_aware(after, after.tzinfo)
        candidate = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
        # Search up to 4 years (covers leap years like Feb 29).
        limit = candidate + timedelta(days=366 * 4)
        while candidate <= limit:
            if candidate.month not in self.months:
                next_month = candidate.month + 1
                next_year = candidate.year + (1 if next_month > 12 else 0)
                next_month = 1 if next_month > 12 else next_month
                candidate = candidate.replace(
                    year=next_year, month=next_month, day=1, hour=0, minute=0
                )
                continue
            if not self._day_matches(candidate):
                candidate = (candidate + timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if candidate.hour not in self.hours:
                candidate = (candidate + timedelta(hours=1)).replace(minute=0)
                continue
            if candidate.minute in self.minutes:
                return candidate
            candidate += timedelta(minutes=1)
        raise TriggerError(
            f"cron schedule {self.expression!r} has no upcoming match within 4 years"
        )

    def _day_matches(self, at: datetime) -> bool:
        cron_dow = (at.weekday() + 1) % 7
        dom_ok = at.day in self.days_of_month
        dow_ok = cron_dow in self.days_of_week
        if not self.dom_wildcard and not self.dow_wildcard:
            return dom_ok or dow_ok
        return dom_ok and dow_ok

    def _next_run_aware(self, after: datetime, tz: tzinfo) -> datetime:
        cursor = after.astimezone(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
        limit = cursor + timedelta(days=366 * 4)
        while cursor <= limit:
            local = cursor.astimezone(tz)
            if local.month not in self.months:
                next_month = local.month + 1
                next_year = local.year + (1 if next_month > 12 else 0)
                next_month = 1 if next_month > 12 else next_month
                target = datetime(next_year, next_month, 1, 0, 0, tzinfo=tz).astimezone(UTC)
                # Back off 2 hours to avoid overshooting a DST transition at month start.
                candidate = target - timedelta(hours=2)
                if candidate > cursor:
                    cursor = candidate
                else:
                    cursor += timedelta(minutes=60 - local.minute)
                continue
            if not self._day_matches(local):
                step_hours = 22 - local.hour if local.hour < 22 else 1
                cursor += timedelta(hours=step_hours, minutes=-local.minute)
                continue
            if local.hour not in self.hours:
                cursor += timedelta(minutes=60 - local.minute)
                continue
            if local.minute in self.minutes:
                return local
            cursor += timedelta(minutes=1)
        raise TriggerError(
            f"cron schedule {self.expression!r} has no upcoming match within 4 years"
        )


class CronEvent(Record):
    """Typed payload emitted when a :class:`CronTrigger` fires."""

    trigger: Name
    schedule: str
    scheduled_for: AwareDatetime
    timezone: str = "UTC"


@dataclass(frozen=True)
class CronTrigger:
    """Scheduled trigger that emits ``Signal[CronEvent]`` on a 5-field cron expression."""

    schedule: str
    name: Name = "cron"
    source: Name | None = None
    timezone: str = "UTC"
    to_goal: EventToGoal | None = None

    def __post_init__(self) -> None:
        if problem := check_name(self.name):
            raise TriggerError(f"trigger name {problem}")
        if self.source is None:
            object.__setattr__(self, "source", f"cron:{self.name}")
        elif problem := check_name(self.source):
            raise TriggerError(f"trigger source {problem}")
        # Validate schedule and timezone eagerly at declaration time.
        CronSchedule.parse(self.schedule)
        try:
            ZoneInfo(self.timezone)
        except Exception as error:
            raise TriggerError(f"unknown timezone {self.timezone!r}: {error}") from error

    @property
    def parsed(self) -> CronSchedule:
        """Return the parsed :class:`CronSchedule`."""
        return CronSchedule.parse(self.schedule)

    def matches(self, at: datetime) -> bool:
        """Return whether ``at`` (converted to ``self.timezone``) matches the schedule."""
        tz = ZoneInfo(self.timezone)
        local = (
            at.astimezone(tz) if at.tzinfo is not None else at.replace(tzinfo=UTC).astimezone(tz)
        )
        return self.parsed.matches(local)

    def next_run(self, after: datetime | None = None) -> datetime:
        """Return the next scheduled run time strictly after ``after`` (default: now)."""
        tz = ZoneInfo(self.timezone)
        base = datetime.now(tz) if after is None else after.astimezone(tz)
        return self.parsed.next_run(base)

    def to_signal(self, scheduled_for: datetime | None = None) -> Signal[CronEvent]:
        """Build a typed ``Signal[CronEvent]`` for ``scheduled_for`` (default: now)."""
        tz = ZoneInfo(self.timezone)
        when = datetime.now(tz) if scheduled_for is None else scheduled_for.astimezone(tz)
        event = CronEvent(
            trigger=self.name,
            schedule=self.schedule,
            scheduled_for=when,
            timezone=self.timezone,
        )
        return Signal(event, source=self.source, received_at=when.astimezone(UTC))

    async def fire(
        self,
        *,
        scheduled_for: datetime | None = None,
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
    ) -> TriggerResult:
        """Fire this cron trigger once and deliver its ``Signal[CronEvent]`` into intake."""
        signal = self.to_signal(scheduled_for=scheduled_for)
        key = idempotency_key or f"{self.name}:{signal.payload.scheduled_for.isoformat()}"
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

    async def run_loop(
        self,
        *,
        sink: SignalSink | None = None,
        scope_key: str | None = None,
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
        max_ticks: int | None = None,
        max_results: int | None = 100,
        stop_event: asyncio.Event | None = None,
    ) -> list[TriggerResult]:
        """Sleep until each scheduled tick and fire, stopping at ``max_ticks`` or ``stop_event``.

        When ``max_ticks`` is ``None`` (unbounded loop), at most ``max_results`` recent
        :class:`TriggerResult` entries are retained in memory (set ``max_results=0`` to
        retain none).
        """
        retained: deque[TriggerResult] = deque(maxlen=max_results if max_ticks is None else None)
        tz = ZoneInfo(self.timezone)
        ticks = 0
        while max_ticks is None or ticks < max_ticks:
            if stop_event is not None and stop_event.is_set():
                break
            now = datetime.now(tz)
            target = self.next_run(now)
            delay = max(0.0, (target.astimezone(UTC) - now.astimezone(UTC)).total_seconds())
            if stop_event is not None:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=delay)
                    break
                except TimeoutError:
                    pass
            else:
                await asyncio.sleep(delay)
            result = await self.fire(
                scheduled_for=target,
                sink=sink,
                scope_key=scope_key,
                factory=factory,
                store=store,
                dispatcher=dispatcher,
                runtime=runtime,
                accept=accept,
                to_goal=to_goal,
                by=by,
                start_run=start_run,
                deps=deps,
                tenant=tenant,
                tags=tags,
            )
            retained.append(result)
            ticks += 1
        return list(retained)
