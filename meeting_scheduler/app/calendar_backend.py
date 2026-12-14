"""Calendar backends: Apple iCloud (CalDAV) and a local mock for development."""
from __future__ import annotations

import logging
import threading
import time as _time
from datetime import date, datetime, timedelta, timezone
from typing import Protocol
from zoneinfo import ZoneInfo

from .config import Settings
from .db import Database

log = logging.getLogger(__name__)

Interval = tuple[datetime, datetime]


class CalendarError(RuntimeError):
    pass


class CalendarBackend(Protocol):
    def busy(self, start: datetime, end: datetime) -> list[Interval]: ...

    def create_event(self, uid: str, start: datetime, end: datetime, ics: str) -> None: ...

    def describe(self) -> str: ...


# --------------------------------------------------------------------------
# Mock: events live in the local SQLite DB. Good for trying the app out.
# --------------------------------------------------------------------------
class MockCalendar:
    def __init__(self, db: Database):
        self.db = db

    def busy(self, start: datetime, end: datetime) -> list[Interval]:
        return [(e["start"], e["end"]) for e in self.db.mock_events(start, end)]

    def create_event(self, uid: str, start: datetime, end: datetime, ics: str) -> None:
        self.db.mock_add_event(uid, start, end, "booked", ics)

    def describe(self) -> str:
        return "mock (local)"


# --------------------------------------------------------------------------
# iCloud via CalDAV. Needs an Apple ID + app-specific password.
# --------------------------------------------------------------------------
def _to_aware(value, tz: ZoneInfo, is_end: bool = False) -> datetime:
    """Convert DTSTART/DTEND values (date, naive or aware datetime) to aware UTC."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=tz)
        return value.astimezone(timezone.utc)
    if isinstance(value, date):  # all-day event: midnight local time
        return datetime(value.year, value.month, value.day, tzinfo=tz).astimezone(timezone.utc)
    raise TypeError(f"Unsupported date value: {value!r}")


def busy_from_vevents(vevents, tz: ZoneInfo) -> list[Interval]:
    """Extract busy intervals from icalendar VEVENT components."""
    out: list[Interval] = []
    for comp in vevents:
        if str(comp.get("transp", "OPAQUE")).upper() == "TRANSPARENT":
            continue  # "Show as: Free"
        if str(comp.get("status", "")).upper() == "CANCELLED":
            continue
        dtstart = comp.get("dtstart")
        if dtstart is None:
            continue
        start_val = dtstart.dt
        if comp.get("dtend") is not None:
            end_val = comp.get("dtend").dt
        elif comp.get("duration") is not None:
            end_val = start_val + comp.get("duration").dt
        elif isinstance(start_val, datetime):
            end_val = start_val
        else:
            end_val = start_val + timedelta(days=1)
        start = _to_aware(start_val, tz)
        end = _to_aware(end_val, tz)
        if end > start:
            out.append((start, end))
    return out


class ICloudCalendar:
    def __init__(self, settings: Settings):
        self.s = settings
        self._lock = threading.Lock()
        self._client = None
        self._calendars = None
        self._cache: dict[tuple[str, str], tuple[float, list[Interval]]] = {}

    # Lazily connect so the app can start even if iCloud is briefly unreachable.
    def _all_calendars(self):
        if self._calendars is None:
            import caldav  # imported here so tests don't need network

            try:
                self._client = caldav.DAVClient(
                    url=self.s.caldav_url,
                    username=self.s.icloud_username,
                    password=self.s.icloud_app_password,
                )
                principal = self._client.principal()
                self._calendars = principal.calendars()
            except Exception as exc:  # noqa: BLE001
                self._calendars = None
                raise CalendarError(f"Could not connect to iCloud: {exc}") from exc
        return self._calendars

    @staticmethod
    def _name(cal) -> str:
        try:
            return cal.get_display_name() or ""
        except Exception:  # noqa: BLE001
            return getattr(cal, "name", "") or ""

    def calendar_names(self) -> list[str]:
        with self._lock:
            return [self._name(c) for c in self._all_calendars()]

    def _busy_calendars(self):
        cals = self._all_calendars()
        if not self.s.busy_calendars:
            return cals
        wanted = {n.lower() for n in self.s.busy_calendars}
        return [c for c in cals if self._name(c).lower() in wanted]

    def _booking_calendar(self):
        cals = self._all_calendars()
        if self.s.booking_calendar:
            for c in cals:
                if self._name(c).lower() == self.s.booking_calendar.lower():
                    return c
            raise CalendarError(
                f"Calendar {self.s.booking_calendar!r} not found. "
                f"Available: {', '.join(self._name(c) for c in cals)}"
            )
        # Default: the first calendar that accepts events.
        for c in cals:
            try:
                comps = c.get_supported_components()
            except Exception:  # noqa: BLE001
                comps = ["VEVENT"]
            if "VEVENT" in comps:
                return c
        raise CalendarError("No calendar that supports events was found")

    def busy(self, start: datetime, end: datetime) -> list[Interval]:
        key = (start.isoformat(), end.isoformat())
        now = _time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
            if hit and now - hit[0] < self.s.busy_cache_seconds:
                return hit[1]
            intervals: list[Interval] = []
            try:
                for cal in self._busy_calendars():
                    results = cal.search(start=start, end=end, event=True, expand=True)
                    for obj in results:
                        vevents = obj.icalendar_instance.walk("VEVENT")
                        intervals.extend(busy_from_vevents(vevents, self.s.tz))
            except CalendarError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._calendars = None  # reconnect next time
                raise CalendarError(f"Reading iCloud calendar failed: {exc}") from exc
            self._cache = {key: (now, intervals)}
            return intervals

    def create_event(self, uid: str, start: datetime, end: datetime, ics: str) -> None:
        with self._lock:
            try:
                self._booking_calendar().save_event(ics)
            except CalendarError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._calendars = None
                raise CalendarError(f"Saving the event to iCloud failed: {exc}") from exc
            self._cache.clear()

    def describe(self) -> str:
        return f"iCloud ({self.s.icloud_username})"


def make_backend(settings: Settings, db: Database) -> CalendarBackend:
    if settings.calendar_backend == "icloud":
        return ICloudCalendar(settings)
    return MockCalendar(db)
