"""SQLite storage for meeting requests."""
from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    uid           TEXT NOT NULL UNIQUE,
    created_at    TEXT NOT NULL,
    start_utc     TEXT NOT NULL,
    end_utc       TEXT NOT NULL,
    duration      INTEGER NOT NULL,
    name          TEXT NOT NULL,
    email         TEXT NOT NULL,
    phone         TEXT NOT NULL DEFAULT '',
    topic         TEXT NOT NULL DEFAULT '',
    guest_tz      TEXT NOT NULL,
    meeting_type  TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'pending',
    decided_at    TEXT,
    note          TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_requests_status ON requests(status);

CREATE TABLE IF NOT EXISTS mock_events (
    uid        TEXT PRIMARY KEY,
    start_utc  TEXT NOT NULL,
    end_utc    TEXT NOT NULL,
    summary    TEXT NOT NULL,
    ics        TEXT NOT NULL DEFAULT ''
);
"""

PENDING, APPROVED, DECLINED, EXPIRED = "pending", "approved", "declined", "expired"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def from_iso(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(timezone.utc)


@dataclass
class MeetingRequest:
    id: int
    uid: str
    created_at: datetime
    start: datetime
    end: datetime
    duration: int
    name: str
    email: str
    phone: str
    topic: str
    guest_tz: str
    meeting_type: str
    status: str
    decided_at: datetime | None
    note: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "MeetingRequest":
        return cls(
            id=row["id"],
            uid=row["uid"],
            created_at=from_iso(row["created_at"]),
            start=from_iso(row["start_utc"]),
            end=from_iso(row["end_utc"]),
            duration=row["duration"],
            name=row["name"],
            email=row["email"],
            phone=row["phone"],
            topic=row["topic"],
            guest_tz=row["guest_tz"],
            meeting_type=row["meeting_type"],
            status=row["status"],
            decided_at=from_iso(row["decided_at"]) if row["decided_at"] else None,
            note=row["note"],
        )


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(requests)")}
        if "meeting_type" not in cols:  # databases created before meeting types existed
            self._conn.execute("ALTER TABLE requests ADD COLUMN meeting_type TEXT NOT NULL DEFAULT ''")
        self._conn.commit()
        # One lock guards writes *and* the check-then-insert done when booking.
        self.lock = threading.RLock()

    # ---- requests -------------------------------------------------------
    def create_request(self, **fields) -> MeetingRequest:
        with self.lock:
            cur = self._conn.execute(
                """INSERT INTO requests
                   (uid, created_at, start_utc, end_utc, duration, name, email,
                    phone, topic, guest_tz, meeting_type, status)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    fields["uid"],
                    to_iso(utcnow()),
                    to_iso(fields["start"]),
                    to_iso(fields["end"]),
                    fields["duration"],
                    fields["name"],
                    fields["email"],
                    fields.get("phone", ""),
                    fields.get("topic", ""),
                    fields["guest_tz"],
                    fields.get("meeting_type", ""),
                    PENDING,
                ),
            )
            self._conn.commit()
            return self.get_request(cur.lastrowid)  # type: ignore[arg-type]

    def get_request(self, request_id: int) -> MeetingRequest | None:
        row = self._conn.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
        return MeetingRequest.from_row(row) if row else None

    def list_requests(self, statuses: list[str] | None = None) -> list[MeetingRequest]:
        if statuses:
            marks = ",".join("?" * len(statuses))
            rows = self._conn.execute(
                f"SELECT * FROM requests WHERE status IN ({marks}) ORDER BY start_utc", statuses
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM requests ORDER BY start_utc DESC").fetchall()
        return [MeetingRequest.from_row(r) for r in rows]

    def set_status(self, request_id: int, status: str, note: str = "") -> bool:
        """Move a *pending* request to a new status. Returns False if it wasn't pending."""
        with self.lock:
            cur = self._conn.execute(
                "UPDATE requests SET status=?, decided_at=?, note=? WHERE id=? AND status=?",
                (status, to_iso(utcnow()), note, request_id, PENDING),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def revert_to_pending(self, request_id: int) -> None:
        with self.lock:
            self._conn.execute(
                "UPDATE requests SET status=?, decided_at=NULL WHERE id=?", (PENDING, request_id)
            )
            self._conn.commit()

    def expire_stale(self, hold_hours: int) -> list[MeetingRequest]:
        """Expire pending requests older than hold_hours or whose start has passed."""
        now = utcnow()
        cutoff = to_iso(now - timedelta(hours=hold_hours))
        with self.lock:
            rows = self._conn.execute(
                "SELECT * FROM requests WHERE status=? AND (created_at < ? OR start_utc < ?)",
                (PENDING, cutoff, to_iso(now)),
            ).fetchall()
            for row in rows:
                self._conn.execute(
                    "UPDATE requests SET status=?, decided_at=? WHERE id=?",
                    (EXPIRED, to_iso(now), row["id"]),
                )
            self._conn.commit()
        return [MeetingRequest.from_row(r) for r in rows]

    def held_intervals(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        """Pending and approved requests overlapping [start, end) block slots."""
        rows = self._conn.execute(
            "SELECT start_utc, end_utc FROM requests "
            "WHERE status IN (?, ?) AND start_utc < ? AND end_utc > ?",
            (PENDING, APPROVED, to_iso(end), to_iso(start)),
        ).fetchall()
        return [(from_iso(r["start_utc"]), from_iso(r["end_utc"])) for r in rows]

    # ---- mock calendar --------------------------------------------------
    def mock_add_event(self, uid: str, start: datetime, end: datetime, summary: str, ics: str = ""):
        with self.lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO mock_events (uid, start_utc, end_utc, summary, ics) "
                "VALUES (?,?,?,?,?)",
                (uid, to_iso(start), to_iso(end), summary, ics),
            )
            self._conn.commit()

    def mock_events(self, start: datetime, end: datetime) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM mock_events WHERE start_utc < ? AND end_utc > ? ORDER BY start_utc",
            (to_iso(end), to_iso(start)),
        ).fetchall()
        return [
            {
                "uid": r["uid"],
                "start": from_iso(r["start_utc"]),
                "end": from_iso(r["end_utc"]),
                "summary": r["summary"],
                "ics": r["ics"],
            }
            for r in rows
        ]
