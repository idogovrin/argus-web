from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from icalendar import Calendar, Event

from app.availability import compute_slots
from app.calendar_backend import MockCalendar, busy_from_vevents
from app.config import Settings, parse_availability
from app.main import create_app
from app.notifier import Email, RecordingNotifier
from app.tokens import make_token

TZ = ZoneInfo("Asia/Jerusalem")
HTML = {"accept": "text/html"}


@pytest.fixture
def settings(tmp_path):
    return Settings(
        owner_name="Ido",
        owner_email="owner@example.com",
        public_base_url="https://meet.example.com",
        secret_key="test-secret",
        admin_password="pw",
        data_dir=tmp_path,
        availability=parse_availability("mon-sun=09:00-17:00"),
        durations=[30, 60],
        min_notice_hours=1,
        booking_window_days=7,
        in_person_location="Rothschild Blvd 1, Tel Aviv",
        zoom_link="https://zoom.us/j/123",
    )


@pytest.fixture
def ctx(settings):
    notifier = RecordingNotifier(s=settings)
    app = create_app(settings, notifier=notifier)
    return TestClient(app), app, notifier


def first_slot(client, duration=30):
    r = client.get(f"/api/slots?duration={duration}")
    assert r.status_code == 200
    return r.json()["slots"][0]


def book(client, start, duration=30, email="guest@example.com", **extra):
    data = {"start": start, "duration": duration, "name": "Dana", "email": email,
            "topic": "Project", "tz": "Europe/London", "meeting_type": "zoom", **extra}
    return client.post("/book", data=data)


def emails(notifier):
    return [m for m in notifier.sent if isinstance(m, Email)]


# ---------------------------------------------------------------- config
def test_parse_availability_ranges_and_lists():
    av = parse_availability("sun-thu=09:00-13:00,14:00-18:00; fri=09:00-12:00")
    assert sorted(av) == [0, 1, 2, 3, 4, 6]  # Mon..Fri + Sun, no Saturday
    assert av[6] == [(time(9), time(13)), (time(14), time(18))]
    assert av[4] == [(time(9), time(12))]  # Friday is only in the second chunk
    av2 = parse_availability("sun-tue,fri=10:00-11:00")
    assert sorted(av2) == [0, 1, 4, 6]


# ---------------------------------------------------------- availability
def test_slots_respect_hours_busy_notice_and_window(settings):
    now = datetime(2026, 12, 14, 7, 0, tzinfo=timezone.utc)  # 09:00 Israel, Monday
    busy = [(datetime(2026, 12, 14, 10, 0, tzinfo=TZ), datetime(2026, 12, 14, 11, 0, tzinfo=TZ))]
    slots = compute_slots(settings, 60, busy, now)
    local = [s.astimezone(TZ) for s in slots]
    today = [s for s in local if s.date() == date(2026, 12, 14)]
    # 1h notice -> earliest 10:00, busy 10-11 -> first slot 11:00
    assert today[0].time() == time(11, 0)
    assert all(time(9) <= s.time() and (s + timedelta(hours=1)).time() <= time(17) for s in local)
    assert max(local).date() <= date(2026, 12, 21)
    assert all(not (s.time() == time(10, 30) and s.date() == date(2026, 12, 14)) for s in local)


def test_buffer_is_applied(settings):
    settings.buffer_minutes = 15
    now = datetime(2026, 12, 14, 5, 0, tzinfo=timezone.utc)
    busy = [(datetime(2026, 12, 14, 12, 0, tzinfo=TZ), datetime(2026, 12, 14, 13, 0, tzinfo=TZ))]
    starts = {s.astimezone(TZ).time() for s in compute_slots(settings, 30, busy, now)
              if s.astimezone(TZ).date() == date(2026, 12, 14)}
    assert time(11, 30) not in starts and time(13, 0) not in starts
    assert time(11, 0) in starts and time(13, 30) in starts


def test_busy_from_vevents_handles_transparent_allday_and_naive():
    cal = Calendar()
    for summary, start, end, transp in [
        ("meeting", datetime(2026, 12, 15, 10, 0), datetime(2026, 12, 15, 11, 0), None),
        ("free", datetime(2026, 12, 15, 12, 0), datetime(2026, 12, 15, 13, 0), "TRANSPARENT"),
        ("vacation", date(2026, 12, 16), date(2026, 12, 17), None),
    ]:
        ev = Event()
        ev.add("summary", summary)
        ev.add("dtstart", start)
        ev.add("dtend", end)
        if transp:
            ev.add("transp", transp)
        cal.add_component(ev)
    busy = busy_from_vevents(cal.walk("VEVENT"), TZ)
    assert len(busy) == 2
    assert busy[0][0] == datetime(2026, 12, 15, 10, 0, tzinfo=TZ)
    assert busy[1] == (datetime(2026, 12, 16, tzinfo=TZ), datetime(2026, 12, 17, tzinfo=TZ))


# ------------------------------------------------------------------- flow
def test_full_approve_flow(ctx):
    client, app, notifier = ctx
    start = first_slot(client)

    r = book(client, start)
    assert r.status_code == 200 and "Request sent" in r.text

    # owner alerted on all channels, guest got "received"
    kinds = [m[0] for m in notifier.sent if isinstance(m, tuple)]
    assert kinds == ["telegram", "ntfy"]
    sent = emails(notifier)
    assert [m.to for m in sent] == ["owner@example.com", "guest@example.com"]
    alert = notifier.sent[1][1]
    assert alert.review_url.startswith("https://meet.example.com/r/1.")

    # slot is held while pending, nothing in calendar yet
    assert start not in client.get("/api/slots?duration=30").json()["slots"]
    cal = app.state.calendar
    assert isinstance(cal, MockCalendar) and cal.busy(*_wide()) == []

    token = alert.review_url.rsplit("/", 1)[1]
    # GET (e.g. an e-mail link scanner) must never approve
    page = client.get(f"/r/{token}")
    assert page.status_code == 200 and "Pending approval" in page.text
    assert app.state.db.get_request(1).status == "pending"

    r = client.post(f"/r/{token}/approve", headers=HTML)
    assert r.status_code == 200 and "Meeting approved" in r.text
    assert app.state.db.get_request(1).status == "approved"
    assert len(cal.busy(*_wide())) == 1  # event created in the owner's calendar

    confirmation = emails(notifier)[-1]
    assert confirmation.to == "guest@example.com" and "confirmed" in confirmation.subject
    invite = confirmation.ics.replace("\r\n ", "")  # unfold 75-char lines
    assert "METHOD:REQUEST" in invite and "mailto:guest@example.com" in invite
    assert "Europe/London" in confirmation.text
    assert "Zoom: https://zoom.us/j/123" in confirmation.text
    assert "LOCATION:https://zoom.us/j/123" in invite
    owner_ics = app.state.db.mock_events(*_wide())[0]["ics"].replace("\r\n ", "")
    assert "How: Zoom" in owner_ics and "LOCATION:https://zoom.us/j/123" in owner_ics

    # second decision is refused
    assert client.post(f"/r/{token}/decline").status_code == 409
    # slot stays unavailable
    assert start not in client.get("/api/slots?duration=30").json()["slots"]


def test_decline_releases_slot_and_tells_guest(ctx):
    client, app, notifier = ctx
    start = first_slot(client)
    book(client, start)
    token = make_token("test-secret", 1, app.state.db.get_request(1).uid)
    r = client.post(f"/r/{token}/decline", data={"reason": "Next week?"}, headers=HTML)
    assert r.status_code == 200
    assert app.state.db.get_request(1).status == "declined"
    last = emails(notifier)[-1]
    assert last.to == "guest@example.com" and "Next week?" in last.text
    assert start in client.get("/api/slots?duration=30").json()["slots"]
    assert app.state.calendar.busy(*_wide()) == []


def test_one_tap_approve_from_ntfy_returns_plain_text(ctx):
    client, app, notifier = ctx
    book(client, first_slot(client))
    alert = notifier.sent[1][1]
    r = client.post(alert.approve_url.replace("https://meet.example.com", ""))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert app.state.db.get_request(1).status == "approved"


def test_conflict_blocks_one_tap_but_force_works(ctx):
    client, app, notifier = ctx
    start = first_slot(client)
    book(client, start)
    req = app.state.db.get_request(1)
    # owner adds something to their calendar meanwhile
    app.state.db.mock_add_event("other", req.start, req.end, "dentist")
    token = make_token("test-secret", 1, req.uid)
    assert "already have an event" in client.get(f"/r/{token}").text
    assert client.post(f"/r/{token}/approve").status_code == 409
    assert client.post(f"/r/{token}/approve?force=1").status_code == 200


def test_bad_token_and_double_booking(ctx):
    client, app, _ = ctx
    start = first_slot(client)
    book(client, start)
    assert client.get("/r/1.forged").status_code == 404
    assert client.post("/r/1.forged/approve").status_code == 404
    r = book(client, start, email="other@example.com")
    assert r.status_code == 409


def test_validation_and_honeypot(ctx):
    client, app, notifier = ctx
    start = first_slot(client)
    assert book(client, start, email="nope").status_code == 400
    assert book(client, start, duration=45).status_code == 400
    assert book(client, "not-a-date").status_code == 400
    r = book(client, start, website="http://spam")
    assert r.status_code == 200 and app.state.db.list_requests() == []
    assert notifier.sent == []


def test_pending_limit_per_email(ctx):
    client, _, _ = ctx
    slots = client.get("/api/slots?duration=30").json()["slots"]
    for s in slots[:3]:
        assert book(client, s).status_code == 200
    assert book(client, slots[5]).status_code == 429


def test_admin_requires_password(ctx):
    client, _, _ = ctx
    assert client.get("/admin").status_code == 401
    assert client.get("/admin", auth=("x", "wrong")).status_code == 401
    book(client, first_slot(client))
    r = client.get("/admin", auth=("admin", "pw"))
    assert r.status_code == 200 and "Dana" in r.text


def test_stale_pending_requests_expire(ctx, settings):
    client, app, notifier = ctx
    start = first_slot(client)
    book(client, start)
    db = app.state.db
    db._conn.execute("UPDATE requests SET created_at='2000-01-01T00:00:00+00:00'")
    db._conn.commit()
    assert start in client.get("/api/slots?duration=30").json()["slots"]
    assert db.get_request(1).status == "expired"
    assert "expired" in emails(notifier)[-1].subject


def _wide():
    now = datetime.now(timezone.utc)
    return now - timedelta(days=1), now + timedelta(days=60)


# ------------------------------------------------- iCloud adapter (faked)
class _FakeObj:
    def __init__(self, cal):
        self.icalendar_instance = cal


class _FakeCal:
    def __init__(self, name, vevents=()):
        self.name, self.saved = name, []
        self._cal = Calendar()
        for ev in vevents:
            self._cal.add_component(ev)

    def get_display_name(self):
        return self.name

    def get_supported_components(self):
        return ["VEVENT"]

    def search(self, start, end, event, expand):
        assert event and expand
        return [_FakeObj(self._cal)]

    def save_event(self, ics_text):
        self.saved.append(ics_text)


def test_icloud_adapter_filters_calendars_and_saves_to_booking_calendar(settings):
    from app.calendar_backend import ICloudCalendar

    def ev(h):
        e = Event()
        e.add("dtstart", datetime(2026, 12, 15, h, 0, tzinfo=TZ))
        e.add("dtend", datetime(2026, 12, 15, h + 1, 0, tzinfo=TZ))
        return e

    settings.busy_calendars = ["Work"]
    settings.booking_calendar = "work"
    cal = ICloudCalendar(settings)
    work, home = _FakeCal("Work", [ev(10)]), _FakeCal("Home", [ev(14)])
    cal._calendars = [home, work]
    busy = cal.busy(*_wide())
    assert busy == [(datetime(2026, 12, 15, 10, 0, tzinfo=TZ), datetime(2026, 12, 15, 11, 0, tzinfo=TZ))]
    cal.create_event("uid", busy[0][0], busy[0][1], "BEGIN:VCALENDAR...")
    assert work.saved and not home.saved
    assert cal.calendar_names() == ["Home", "Work"]


def test_meeting_types(ctx):
    client, app, notifier = ctx
    page = client.get("/").text
    assert "Face to face" in page and "Rothschild Blvd 1, Tel Aviv" in page and "Zoom" in page
    slots = client.get("/api/slots?duration=30").json()["slots"]
    assert book(client, slots[0], meeting_type="phone").status_code == 400
    assert book(client, slots[0], meeting_type="in_person").status_code == 200
    req = app.state.db.get_request(1)
    assert req.meeting_type == "in_person"
    token = make_token("test-secret", 1, req.uid)
    client.post(f"/r/{token}/approve")
    assert "Where: In person: Rothschild Blvd 1, Tel Aviv" in emails(notifier)[-1].text


def test_owner_photo(tmp_path, settings):
    img = tmp_path / "me.jpg"
    img.write_bytes(b"\xff\xd8\xff fake jpeg")
    settings.owner_photo = str(img)
    client = TestClient(create_app(settings, notifier=RecordingNotifier(s=settings)))
    assert '<img class="avatar" src="/owner-photo"' in client.get("/").text
    assert client.get("/owner-photo").content == img.read_bytes()


def test_no_photo_shows_initial(ctx):
    client, _, _ = ctx
    page = client.get("/").text
    assert 'class="avatar" aria-hidden="true">I<' in page
    assert client.get("/owner-photo").status_code == 404
