"""Compute bookable slots: working hours minus calendar busy time and held requests."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .config import Settings

Interval = tuple[datetime, datetime]


def window_bounds(settings: Settings, now: datetime) -> tuple[datetime, datetime]:
    """The time range guests may book in: [now + notice, end of booking window]."""
    earliest = now + timedelta(hours=settings.min_notice_hours)
    local_today = now.astimezone(settings.tz).date()
    last_day = local_today + timedelta(days=settings.booking_window_days)
    latest = datetime.combine(last_day, datetime.max.time(), settings.tz).astimezone(timezone.utc)
    return earliest, latest


def _overlaps(a_start: datetime, a_end: datetime, blocks: list[Interval]) -> bool:
    return any(a_start < b_end and b_start < a_end for b_start, b_end in blocks)


def compute_slots(
    settings: Settings,
    duration_minutes: int,
    busy: list[Interval],
    now: datetime | None = None,
) -> list[datetime]:
    """Return UTC start times of free slots of the given length."""
    now = now or datetime.now(timezone.utc)
    earliest, latest = window_bounds(settings, now)
    tz = settings.tz
    duration = timedelta(minutes=duration_minutes)
    step = timedelta(minutes=settings.slot_step_minutes)
    buffer = timedelta(minutes=settings.buffer_minutes)
    padded = [(s - buffer, e + buffer) for s, e in busy]

    slots: list[datetime] = []
    day = now.astimezone(tz).date()
    last_day = latest.astimezone(tz).date()
    while day <= last_day:
        for w_start, w_end in settings.availability.get(day.weekday(), []):
            # Build local times through the zone so DST changes are handled.
            cursor = datetime.combine(day, w_start, tz)
            window_end = datetime.combine(day, w_end, tz)
            while cursor + duration <= window_end:
                start_utc = cursor.astimezone(timezone.utc)
                end_utc = start_utc + duration
                if (
                    start_utc >= earliest
                    and end_utc <= latest
                    and not _overlaps(start_utc, end_utc, padded)
                ):
                    slots.append(start_utc)
                cursor = (cursor.astimezone(timezone.utc) + step).astimezone(tz)
        day += timedelta(days=1)
    return slots
