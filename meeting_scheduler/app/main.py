"""Meeting scheduler: guests request a slot, the owner approves, then it's booked for both."""
from __future__ import annotations

import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import ics
from .availability import compute_slots, window_bounds
from .calendar_backend import CalendarBackend, CalendarError, ICloudCalendar, make_backend
from .config import MEETING_TYPE_LABELS, Settings
from .db import APPROVED, DECLINED, EXPIRED, PENDING, Database, MeetingRequest, utcnow
from .notifier import Email, Notifier, OwnerAlert
from .tokens import make_token, parse_request_id, verify_token

log = logging.getLogger("scheduler")
HERE = Path(__file__).parent

STATUS_LABELS = {PENDING: "Pending approval", APPROVED: "Approved",
                 DECLINED: "Declined", EXPIRED: "Expired"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_PENDING_PER_EMAIL = 3


def _time(dt: datetime, clock_24h: bool) -> str:
    if clock_24h:
        return f"{dt:%H:%M}"
    return f"{dt:%I:%M %p}".lstrip("0")


def fmt_range(req: MeetingRequest, tz: ZoneInfo | str, clock_24h: bool = True) -> str:
    """e.g. 'Tuesday, December 15, 2026, 12:00–12:30'."""
    zone = ZoneInfo(tz) if isinstance(tz, str) else tz
    start, end = req.start.astimezone(zone), req.end.astimezone(zone)
    return (f"{start:%A, %B} {start.day}, {start.year}, "
            f"{_time(start, clock_24h)}–{_time(end, clock_24h)}")


def type_label(meeting_type: str) -> str:
    return MEETING_TYPE_LABELS.get(meeting_type, meeting_type or "Meeting")


def create_app(
    settings: Settings | None = None,
    notifier: Notifier | None = None,
    calendar: CalendarBackend | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    db = Database(settings.db_path)
    calendar = calendar or make_backend(settings, db)
    notifier = notifier or Notifier(settings)

    app = FastAPI(title="Meeting Scheduler", docs_url=None, redoc_url=None)
    app.state.settings, app.state.db = settings, db
    app.state.calendar, app.state.notifier = calendar, notifier
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")

    photo = settings.owner_photo
    photo_file = Path(photo) if photo and not photo.startswith(("http://", "https://")) else None
    if photo_file and not photo_file.is_file():
        log.warning("OWNER_PHOTO file not found: %s", photo_file)
        photo_file = None
    photo_url = "/owner-photo" if photo_file else (photo if photo.startswith("https://") else "")

    templates.env.globals.update(
        owner_name=settings.owner_name, owner_headline=settings.owner_headline,
        owner_photo_url=photo_url, status_labels=STATUS_LABELS, type_label=type_label,
    )
    security = HTTPBasic(auto_error=False)

    if settings.secret_key == "change-me":
        log.warning("SECRET_KEY is not set - approval links are NOT secure. Set it in .env!")

    # ---------------------------------------------------------------- helpers
    def when(req: MeetingRequest, tz: ZoneInfo | str | None = None) -> str:
        return fmt_range(req, tz or settings.tz, settings.clock_24h)

    def page(request: Request, name: str, status_code: int = 200, **ctx) -> HTMLResponse:
        return templates.TemplateResponse(request, name, ctx, status_code=status_code)

    def message(request: Request, title: str, body: str, kind: str = "info",
                status_code: int = 200) -> HTMLResponse:
        return page(request, "message.html", status_code, title=title, body=body, kind=kind)

    def token_for(req: MeetingRequest) -> str:
        return make_token(settings.secret_key, req.id, req.uid)

    def review_url(req: MeetingRequest) -> str:
        return f"{settings.public_base_url}/r/{token_for(req)}"

    def load_by_token(token: str) -> MeetingRequest:
        rid = parse_request_id(token)
        req = db.get_request(rid) if rid is not None else None
        if not req or not verify_token(settings.secret_key, token, req.id, req.uid):
            raise HTTPException(404, "Link is invalid")
        return req

    def expire_and_notify() -> None:
        for req in db.expire_stale(settings.hold_hours):
            notifier.send_email(Email(
                to=req.email,
                subject=f"Your meeting request with {settings.owner_name} has expired",
                text=(f"Hi {req.name},\n\nYour request for a meeting on {when(req, req.guest_tz)} "
                      f"wasn't confirmed in time, so it was cancelled.\n"
                      f"You're welcome to pick a new time here: {settings.public_base_url}/\n"),
            ))

    def blocked_intervals(start: datetime, end: datetime):
        return calendar.busy(start, end) + db.held_intervals(start, end)

    def available_slots(duration: int) -> list[datetime]:
        now = utcnow()
        start, end = window_bounds(settings, now)
        return compute_slots(settings, duration, blocked_intervals(start, end), now)

    def calendar_conflict(req: MeetingRequest) -> bool:
        busy = calendar.busy(req.start - timedelta(minutes=1), req.end + timedelta(minutes=1))
        return any(req.start < e and s < req.end for s, e in busy)

    def wants_html(request: Request) -> bool:
        return "text/html" in request.headers.get("accept", "")

    def where_line(req: MeetingRequest) -> str:
        loc = settings.location_for(req.meeting_type)
        label = type_label(req.meeting_type)
        return f"{label}: {loc}" if loc else label

    # ----------------------------------------------------------------- public
    @app.get("/", response_class=HTMLResponse)
    def booking_page(request: Request):
        types = [{"key": t, "label": type_label(t),
                  "detail": settings.in_person_location if t == "in_person" else "Video call"}
                 for t in settings.meeting_types]
        return page(request, "book.html", durations=settings.durations, meeting_types=types,
                    clock_24h=settings.clock_24h)

    @app.get("/owner-photo")
    def owner_photo():
        if not photo_file:
            raise HTTPException(404)
        return FileResponse(photo_file, headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/api/slots")
    def api_slots(duration: int = Query(...)):
        if duration not in settings.durations:
            raise HTTPException(400, "Unsupported duration")
        expire_and_notify()
        try:
            slots = available_slots(duration)
        except CalendarError as exc:
            log.error("%s", exc)
            return JSONResponse({"error": "calendar_unavailable"}, status_code=503)
        return {"duration": duration, "owner_timezone": settings.timezone,
                "slots": [s.isoformat() for s in slots]}

    @app.post("/book", response_class=HTMLResponse)
    def book(
        request: Request,
        start: str = Form(...),
        duration: int = Form(...),
        name: str = Form(...),
        email: str = Form(...),
        meeting_type: str = Form(""),
        phone: str = Form(""),
        topic: str = Form(""),
        tz: str = Form(""),
        website: str = Form(""),  # honeypot: humans never fill this in
    ):
        name, email, phone, topic = name.strip(), email.strip().lower(), phone.strip(), topic.strip()
        meeting_type = meeting_type.strip() or settings.meeting_types[0]
        if website:
            return message(request, "Thank you!", "Your request was received.")
        errors = []
        if not name or len(name) > 100:
            errors.append("Please enter your name (up to 100 characters).")
        if not EMAIL_RE.match(email) or len(email) > 200:
            errors.append("The email address doesn't look right.")
        if len(phone) > 40 or len(topic) > 2000:
            errors.append("One of the fields is too long.")
        if duration not in settings.durations:
            errors.append("That meeting length isn't available.")
        if meeting_type not in settings.meeting_types:
            errors.append("Please choose how you'd like to meet.")
        try:
            start_dt = datetime.fromisoformat(start).astimezone(timezone.utc)
        except ValueError:
            start_dt = None
            errors.append("The selected time isn't valid.")
        try:
            guest_tz = str(ZoneInfo(tz)) if tz else settings.timezone
        except (ZoneInfoNotFoundError, ValueError):
            guest_tz = settings.timezone
        if errors:
            return message(request, "We couldn't send your request", " ".join(errors), "error", 400)

        pending_same_email = [r for r in db.list_requests([PENDING]) if r.email == email]
        if len(pending_same_email) >= MAX_PENDING_PER_EMAIL:
            return message(request, "You already have pending requests",
                           "A few of your requests are still waiting for a reply. "
                           "Please wait for an answer before sending more.", "error", 429)

        with db.lock:  # re-check availability and insert atomically
            try:
                free = available_slots(duration)
            except CalendarError as exc:
                log.error("%s", exc)
                return message(request, "The calendar is unavailable right now",
                               "We couldn't check availability. Please try again in a few minutes.",
                               "error", 503)
            if start_dt not in free:
                return message(request, "That time is no longer available",
                               "Someone may have just taken it. Please pick another time.",
                               "error", 409)
            req = db.create_request(
                uid=f"{secrets.token_hex(12)}@meeting-scheduler",
                start=start_dt, end=start_dt + timedelta(minutes=duration),
                duration=duration, name=name, email=email, phone=phone,
                topic=topic, guest_tz=guest_tz, meeting_type=meeting_type,
            )

        owner_when = when(req)
        details = [f"Who: {req.name} ({req.email})", f"When: {owner_when}",
                   f"Length: {req.duration} min", f"How: {type_label(req.meeting_type)}"]
        if req.phone:
            details.append(f"Phone: {req.phone}")
        if req.topic:
            details.append(f"Topic: {req.topic}")
        url = review_url(req)
        notifier.alert_owner(
            OwnerAlert(
                title=f"New meeting request: {req.name}",
                text="\n".join(details),
                review_url=url,
                approve_url=f"{url}/approve",
                decline_url=f"{url}/decline",
            ),
            email_html=templates.get_template("email_owner.html").render(
                req=req, when=owner_when, url=url),
        )
        notifier.send_email(Email(
            to=req.email,
            subject=f"We received your meeting request with {settings.owner_name}",
            text=(f"Hi {req.name},\n\nThanks! Your request for a meeting on "
                  f"{when(req, req.guest_tz)} ({type_label(req.meeting_type)}) has been received "
                  f"and is waiting for {settings.owner_name} to confirm.\n"
                  f"Once it's approved you'll get a calendar invitation by email.\n"),
        ))
        return page(request, "booked.html", req=req, when=when(req, req.guest_tz))

    # ------------------------------------------------------- owner decisions
    @app.get("/r/{token}", response_class=HTMLResponse)
    def review(request: Request, token: str):
        req = load_by_token(token)
        expire_and_notify()
        req = db.get_request(req.id)
        conflict = False
        if req.status == PENDING:
            try:
                conflict = calendar_conflict(req)
            except CalendarError as exc:
                log.error("%s", exc)
        return page(request, "review.html", req=req, token=token, conflict=conflict,
                    when=when(req))

    def _result(request: Request, ok: bool, title: str, body: str, code: int = 200):
        if wants_html(request):
            return message(request, title, body, "success" if ok else "error", code)
        return PlainTextResponse(f"{title}. {body}", status_code=code)

    @app.post("/r/{token}/approve")
    def approve(request: Request, token: str, force: int = Query(0)):
        req = load_by_token(token)
        if req.status != PENDING:
            return _result(request, False, "Already handled",
                           f"Current status: {STATUS_LABELS.get(req.status, req.status)}", 409)
        if req.start <= utcnow():
            db.set_status(req.id, EXPIRED)
            return _result(request, False, "That time has passed",
                           "A meeting in the past can't be approved.", 409)
        try:
            if not force and calendar_conflict(req):
                return _result(request, False, "Calendar conflict",
                               "You already have an event at this time. "
                               "Open the request page to approve it anyway.", 409)
        except CalendarError as exc:
            return _result(request, False, "Calendar unavailable", str(exc), 503)

        if not db.set_status(req.id, APPROVED):  # someone else decided meanwhile
            return _result(request, False, "Already handled", "", 409)
        req = db.get_request(req.id)
        location = settings.location_for(req.meeting_type)
        summary = f"{settings.meeting_title} with {req.name} ({type_label(req.meeting_type)})"
        try:
            calendar.create_event(req.uid, req.start, req.end,
                                  ics.owner_event_ics(req, summary, location))
        except CalendarError as exc:
            log.error("%s", exc)
            db.revert_to_pending(req.id)
            return _result(request, False, "Saving to your calendar failed",
                           f"The request is still pending. Details: {exc}", 502)

        guest_summary = (f"{settings.meeting_title} with {settings.owner_name} "
                         f"({type_label(req.meeting_type)})")
        notifier.send_email(Email(
            to=req.email,
            subject=f"✅ Your meeting with {settings.owner_name} is confirmed",
            text=(f"Hi {req.name},\n\nYour meeting is confirmed!\n\n"
                  f"When: {when(req, req.guest_tz)} ({req.guest_tz})\n"
                  f"Where: {where_line(req)}\n\n"
                  f"A calendar invitation (invite.ics) is attached. Open it to add the meeting "
                  f"to your calendar.\n"),
            ics=ics.guest_invite_ics(req, guest_summary, location,
                                     settings.owner_name,
                                     settings.owner_email or settings.smtp_from),
        ))
        return _result(request, True, "Meeting approved",
                       f"{req.name} · {when(req)} · {type_label(req.meeting_type)}. "
                       f"It's in your calendar and an invitation was sent to {req.email}.")

    @app.post("/r/{token}/decline")
    def decline(request: Request, token: str, reason: str = Form("")):
        req = load_by_token(token)
        reason = reason.strip()[:500]
        if not db.set_status(req.id, DECLINED, note=reason):
            return _result(request, False, "Already handled",
                           f"Current status: {STATUS_LABELS.get(req.status, req.status)}", 409)
        extra = f"\nA note from {settings.owner_name}: {reason}\n" if reason else ""
        notifier.send_email(Email(
            to=req.email,
            subject=f"About your meeting request with {settings.owner_name}",
            text=(f"Hi {req.name},\n\nUnfortunately the time you asked for "
                  f"({when(req, req.guest_tz)}) doesn't work.\n{extra}\n"
                  f"You're welcome to pick another time here: {settings.public_base_url}/\n"),
        ))
        return _result(request, True, "Request declined", f"We let {req.email} know.")

    # ------------------------------------------------------------------ admin
    def require_admin(creds: HTTPBasicCredentials | None = Depends(security)) -> None:
        if not settings.admin_password:
            raise HTTPException(404)
        if not creds or not secrets.compare_digest(creds.password, settings.admin_password):
            raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})

    @app.get("/admin", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
    def admin(request: Request):
        expire_and_notify()
        pending = db.list_requests([PENDING])
        now = utcnow()
        upcoming = [r for r in db.list_requests([APPROVED]) if r.end >= now]
        history = [r for r in db.list_requests() if r.status in {DECLINED, EXPIRED}][:30]
        rows = lambda reqs: [  # noqa: E731
            {"req": r, "when": when(r), "token": token_for(r)} for r in reqs
        ]
        return page(request, "admin.html", pending=rows(pending), upcoming=rows(upcoming),
                    history=rows(history), calendar_name=calendar.describe())

    @app.get("/admin/calendars", dependencies=[Depends(require_admin)])
    def admin_calendars():
        if isinstance(calendar, ICloudCalendar):
            try:
                return {"calendars": calendar.calendar_names()}
            except CalendarError as exc:
                return JSONResponse({"error": str(exc)}, status_code=502)
        return {"calendars": [calendar.describe()]}

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    return app
