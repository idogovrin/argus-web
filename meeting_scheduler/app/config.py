"""Settings, read from environment variables (or a .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]  # matches date.weekday()
MEETING_TYPE_LABELS = {"in_person": "In person", "zoom": "Zoom"}


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines, without overriding real env vars."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_int(name: str, default: int) -> int:
    value = _env(name)
    return int(value) if value else default


def _env_bool(name: str, default: bool = False) -> bool:
    value = _env(name).lower()
    if not value:
        return default
    return value in {"1", "true", "yes", "on"}


def _parse_hhmm(text: str) -> time:
    hours, minutes = text.strip().split(":")
    return time(int(hours), int(minutes))


def parse_availability(spec: str) -> dict[int, list[tuple[time, time]]]:
    """Parse weekly working hours.

    Format: ``sun,mon,tue,wed,thu=09:00-13:00,14:00-18:00; fri=09:00-12:00``
    Day ranges such as ``sun-thu`` are also accepted.
    Returns {weekday (0=Mon): [(start, end), ...]}.
    """
    result: dict[int, list[tuple[time, time]]] = {}
    for chunk in filter(None, (c.strip() for c in spec.split(";"))):
        if "=" not in chunk:
            raise ValueError(f"Bad AVAILABILITY chunk (missing '='): {chunk!r}")
        days_part, hours_part = chunk.split("=", 1)
        days: list[int] = []
        for token in filter(None, (t.strip().lower() for t in days_part.split(","))):
            if "-" in token:  # a range such as "sun-thu" (wraps around the week)
                first, last = (p.strip()[:3] for p in token.split("-", 1))
                i, j = DAY_NAMES.index(first), DAY_NAMES.index(last)
                while True:
                    days.append(i)
                    if i == j:
                        break
                    i = (i + 1) % 7
            else:
                days.append(DAY_NAMES.index(token[:3]))
        windows = []
        for window in filter(None, (w.strip() for w in hours_part.split(","))):
            start, end = window.split("-")
            s, e = _parse_hhmm(start), _parse_hhmm(end)
            if e <= s:
                raise ValueError(f"Window end must be after start: {window!r}")
            windows.append((s, e))
        for d in days:
            result.setdefault(d, []).extend(windows)
    for d in result:
        result[d].sort()
    return result


@dataclass
class Settings:
    # General
    owner_name: str = "Me"
    owner_headline: str = ""
    owner_photo: str = ""  # an https:// URL, or a path to an image file on the server
    owner_email: str = ""
    public_base_url: str = "http://localhost:8000"
    secret_key: str = "change-me"
    admin_password: str = ""
    timezone: str = "Asia/Jerusalem"
    data_dir: Path = Path("data")

    # Booking rules
    availability: dict[int, list[tuple[time, time]]] = field(default_factory=dict)
    durations: list[int] = field(default_factory=lambda: [30, 60])
    slot_step_minutes: int = 30
    buffer_minutes: int = 0
    min_notice_hours: int = 12
    booking_window_days: int = 21
    hold_hours: int = 48
    meeting_title: str = "Meeting"
    meeting_types: list[str] = field(default_factory=lambda: ["in_person", "zoom"])
    in_person_location: str = ""
    zoom_link: str = ""
    clock_24h: bool = True

    # Calendar
    calendar_backend: str = "mock"  # "icloud" or "mock"
    icloud_username: str = ""
    icloud_app_password: str = ""
    caldav_url: str = "https://caldav.icloud.com/"
    booking_calendar: str = ""  # calendar name new events go into
    busy_calendars: list[str] = field(default_factory=list)  # empty = all calendars
    busy_cache_seconds: int = 60

    # Email (SMTP)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_ssl: bool = False

    # Telegram
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # ntfy
    ntfy_server: str = "https://ntfy.sh"
    ntfy_topic: str = ""
    ntfy_token: str = ""

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "scheduler.db"

    @classmethod
    def from_env(cls, dotenv: Path | None = Path(".env")) -> "Settings":
        if dotenv is not None:
            _load_dotenv(dotenv)
        durations = [int(x) for x in _env("MEETING_DURATIONS", "30,60").split(",") if x.strip()]
        busy = [c.strip() for c in _env("BUSY_CALENDARS").split(",") if c.strip()]
        s = cls(
            owner_name=_env("OWNER_NAME", "Me"),
            owner_headline=_env("OWNER_HEADLINE"),
            owner_photo=_env("OWNER_PHOTO"),
            owner_email=_env("OWNER_EMAIL"),
            public_base_url=_env("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/"),
            secret_key=_env("SECRET_KEY", "change-me"),
            admin_password=_env("ADMIN_PASSWORD"),
            timezone=_env("TIMEZONE", "Asia/Jerusalem"),
            data_dir=Path(_env("DATA_DIR", "data")),
            availability=parse_availability(
                _env("AVAILABILITY", "sun,mon,tue,wed,thu=09:00-17:00")
            ),
            durations=durations or [30],
            slot_step_minutes=_env_int("SLOT_STEP_MINUTES", 30),
            buffer_minutes=_env_int("BUFFER_MINUTES", 0),
            min_notice_hours=_env_int("MIN_NOTICE_HOURS", 12),
            booking_window_days=_env_int("BOOKING_WINDOW_DAYS", 21),
            hold_hours=_env_int("HOLD_HOURS", 48),
            meeting_title=_env("MEETING_TITLE", "Meeting"),
            meeting_types=[t.strip().lower() for t in _env("MEETING_TYPES", "in_person,zoom").split(",")
                           if t.strip()],
            in_person_location=_env("IN_PERSON_LOCATION"),
            zoom_link=_env("ZOOM_LINK"),
            clock_24h=_env("CLOCK", "24") != "12",
            calendar_backend=_env("CALENDAR_BACKEND", "mock").lower(),
            icloud_username=_env("ICLOUD_USERNAME"),
            icloud_app_password=_env("ICLOUD_APP_PASSWORD"),
            caldav_url=_env("CALDAV_URL", "https://caldav.icloud.com/"),
            booking_calendar=_env("BOOKING_CALENDAR"),
            busy_calendars=busy,
            busy_cache_seconds=_env_int("BUSY_CACHE_SECONDS", 60),
            smtp_host=_env("SMTP_HOST"),
            smtp_port=_env_int("SMTP_PORT", 587),
            smtp_username=_env("SMTP_USERNAME"),
            smtp_password=_env("SMTP_PASSWORD"),
            smtp_from=_env("SMTP_FROM") or _env("SMTP_USERNAME"),
            smtp_ssl=_env_bool("SMTP_SSL"),
            telegram_bot_token=_env("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=_env("TELEGRAM_CHAT_ID"),
            ntfy_server=_env("NTFY_SERVER", "https://ntfy.sh").rstrip("/"),
            ntfy_topic=_env("NTFY_TOPIC"),
            ntfy_token=_env("NTFY_TOKEN"),
        )
        s.validate()
        return s

    def location_for(self, meeting_type: str) -> str:
        return self.zoom_link if meeting_type == "zoom" else self.in_person_location

    def validate(self) -> None:
        ZoneInfo(self.timezone)  # raises if invalid
        if self.calendar_backend not in {"icloud", "mock"}:
            raise ValueError("CALENDAR_BACKEND must be 'icloud' or 'mock'")
        if self.calendar_backend == "icloud" and not (
            self.icloud_username and self.icloud_app_password
        ):
            raise ValueError("ICLOUD_USERNAME and ICLOUD_APP_PASSWORD are required for icloud")
        unknown = set(self.meeting_types) - set(MEETING_TYPE_LABELS)
        if unknown or not self.meeting_types:
            raise ValueError(f"MEETING_TYPES must be a list of: {', '.join(MEETING_TYPE_LABELS)}")
        if self.slot_step_minutes <= 0 or any(d <= 0 for d in self.durations):
            raise ValueError("Durations and SLOT_STEP_MINUTES must be positive")
