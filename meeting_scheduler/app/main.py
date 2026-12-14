"""Meeting scheduler: guests request a slot, the owner approves, then it's booked for both."""
from __future__ import annotations

import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import ics
from .availability import compute_slots, window_bounds
from .calendar_backend import CalendarBackend, CalendarError, ICloudCalendar, make_backend
from .config import Settings
from .db import APPROVED, DECLINED, EXPIRED, PENDING, Database, MeetingRequest, utcnow
from .notifier import Email, Notifier, OwnerAlert
from .tokens import make_token, parse_request_id, verify_token

log = logging.getLogger("scheduler")
HERE = Path(__file__).parent

HE_DAYS = ["שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת", "ראשון"]
HE_MONTHS = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי",
             "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר"]
STATUS_HE = {PENDING: "ממתינה לאישור", APPROVED: "מאושרת",
             DECLINED: "נדחתה", EXPIRED: "פג תוקף"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_PENDING_PER_EMAIL = 3


def _he_date(local: datetime) -> str:
    return f"יום {HE_DAYS[local.weekday()]}, {local.day} ב{HE_MONTHS[local.month - 1]} {local.year}"


def fmt_range(req: MeetingRequest, tz: ZoneInfo | str) -> str:
    """e.g. 'יום שלישי, 15 בדצמבר 2026, 12:00–12:30' (times isolated as LTR for RTL text)."""
    zone = ZoneInfo(tz) if isinstance(tz, str) else tz
    start, end = req.start.astimezone(zone), req.end.astimezone(zone)
    return f"{_he_date(start)}, \u2066{start:%H:%M}\u2060–\u2060{end:%H:%M}\u2069"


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
    templates.env.globals.update(owner_name=settings.owner_name, status_he=STATUS_HE)
    security = HTTPBasic(auto_error=False)

    if settings.secret_key == "change-me":
        log.warning("SECRET_KEY is not set - approval links are NOT secure. Set it in .env!")

    # ---------------------------------------------------------------- helpers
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
                subject=f"הבקשה לפגישה עם {settings.owner_name} לא אושרה בזמן",
                text=(f"שלום {req.name},\n\nהבקשה שלך לפגישה ב{fmt_range(req, req.guest_tz)} "
                      f"לא אושרה בזמן ולכן בוטלה.\nאפשר לבחור מועד חדש כאן: "
                      f"{settings.public_base_url}/\n"),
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

    # ----------------------------------------------------------------- public
    @app.get("/", response_class=HTMLResponse)
    def booking_page(request: Request):
        return page(request, "book.html", durations=settings.durations,
                    owner_tz=settings.timezone, location=settings.meeting_location)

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
        phone: str = Form(""),
        topic: str = Form(""),
        tz: str = Form(""),
        website: str = Form(""),  # honeypot: humans never fill this in
    ):
        name, email, phone, topic = name.strip(), email.strip().lower(), phone.strip(), topic.strip()
        if website:
            return message(request, "תודה!", "הבקשה התקבלה.")
        errors = []
        if not name or len(name) > 100:
            errors.append("נא למלא שם (עד 100 תווים).")
        if not EMAIL_RE.match(email) or len(email) > 200:
            errors.append("כתובת האימייל לא תקינה.")
        if len(phone) > 40 or len(topic) > 2000:
            errors.append("אחד השדות ארוך מדי.")
        if duration not in settings.durations:
            errors.append("משך הפגישה לא נתמך.")
        try:
            start_dt = datetime.fromisoformat(start).astimezone(timezone.utc)
        except ValueError:
            start_dt = None
            errors.append("המועד שנבחר לא תקין.")
        try:
            guest_tz = str(ZoneInfo(tz)) if tz else settings.timezone
        except (ZoneInfoNotFoundError, ValueError):
            guest_tz = settings.timezone
        if errors:
            return message(request, "לא ניתן לשלוח את הבקשה", " ".join(errors), "error", 400)

        pending_same_email = [r for r in db.list_requests([PENDING]) if r.email == email]
        if len(pending_same_email) >= MAX_PENDING_PER_EMAIL:
            return message(request, "יש כבר בקשות ממתינות",
                           "יש לך כבר כמה בקשות שממתינות לאישור. נא להמתין לתשובה.", "error", 429)

        with db.lock:  # re-check availability and insert atomically
            try:
                free = available_slots(duration)
            except CalendarError as exc:
                log.error("%s", exc)
                return message(request, "היומן לא זמין כרגע",
                               "לא הצלחנו לבדוק זמינות. נסו שוב בעוד כמה דקות.", "error", 503)
            if start_dt not in free:
                return message(request, "המועד כבר לא פנוי",
                               "מישהו הספיק לפניך, או שהמועד כבר לא זמין. נא לבחור מועד אחר.",
                               "error", 409)
            req = db.create_request(
                uid=f"{secrets.token_hex(12)}@meeting-scheduler",
                start=start_dt, end=start_dt + timedelta(minutes=duration),
                duration=duration, name=name, email=email, phone=phone,
                topic=topic, guest_tz=guest_tz,
            )

        owner_when = fmt_range(req, settings.tz)
        details = [f"מי: {req.name} ({req.email})", f"מתי: {owner_when}",
                   f"משך: {req.duration} דקות"]
        if req.phone:
            details.append(f"טלפון: {req.phone}")
        if req.topic:
            details.append(f"נושא: {req.topic}")
        url = review_url(req)
        notifier.alert_owner(
            OwnerAlert(
                title=f"בקשה לפגישה חדשה: {req.name}",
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
            subject=f"קיבלנו את בקשתך לפגישה עם {settings.owner_name}",
            text=(f"שלום {req.name},\n\nהבקשה שלך לפגישה ב{fmt_range(req, req.guest_tz)} "
                  f"התקבלה ומחכה לאישור של {settings.owner_name}.\n"
                  f"ברגע שהפגישה תאושר תקבל/י הזמנה ליומן במייל.\n"),
        ))
        return page(request, "booked.html", req=req, when=fmt_range(req, req.guest_tz))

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
                    when=fmt_range(req, settings.tz))

    def _result(request: Request, ok: bool, title: str, body: str, code: int = 200):
        if wants_html(request):
            return message(request, title, body, "success" if ok else "error", code)
        return PlainTextResponse(f"{title}. {body}", status_code=code)

    @app.post("/r/{token}/approve")
    def approve(request: Request, token: str, force: int = Query(0)):
        req = load_by_token(token)
        if req.status != PENDING:
            return _result(request, False, "הבקשה כבר טופלה",
                           f"סטטוס נוכחי: {STATUS_HE.get(req.status, req.status)}", 409)
        if req.start <= utcnow():
            db.set_status(req.id, EXPIRED)
            return _result(request, False, "המועד כבר עבר", "לא ניתן לאשר פגישה בעבר.", 409)
        try:
            if not force and calendar_conflict(req):
                return _result(request, False, "יש התנגשות ביומן",
                               "כבר קיים אירוע ביומן בזמן הזה. פתח/י את דף הבקשה כדי לאשר בכל זאת.",
                               409)
        except CalendarError as exc:
            return _result(request, False, "היומן לא זמין", str(exc), 503)

        if not db.set_status(req.id, APPROVED):  # someone else decided meanwhile
            return _result(request, False, "הבקשה כבר טופלה", "", 409)
        req = db.get_request(req.id)
        summary = f"{settings.meeting_title} עם {req.name}"
        try:
            calendar.create_event(req.uid, req.start, req.end,
                                  ics.owner_event_ics(req, summary, settings.meeting_location))
        except CalendarError as exc:
            log.error("%s", exc)
            db.revert_to_pending(req.id)
            return _result(request, False, "שמירה ביומן נכשלה",
                           f"הבקשה נשארה ממתינה. פרטים: {exc}", 502)

        guest_summary = f"{settings.meeting_title} עם {settings.owner_name}"
        loc = f"\nמיקום / קישור: {settings.meeting_location}" if settings.meeting_location else ""
        notifier.send_email(Email(
            to=req.email,
            subject=f"✅ הפגישה עם {settings.owner_name} אושרה",
            text=(f"שלום {req.name},\n\nהפגישה אושרה!\n"
                  f"מתי: {fmt_range(req, req.guest_tz)} ({req.guest_tz}){loc}\n\n"
                  f"מצורפת הזמנה ליומן (invite.ics) - פתח/י אותה כדי להוסיף את הפגישה ליומן שלך.\n"),
            ics=ics.guest_invite_ics(req, guest_summary, settings.meeting_location,
                                     settings.owner_name,
                                     settings.owner_email or settings.smtp_from),
        ))
        return _result(request, True, "הפגישה אושרה",
                       f"{req.name} · {fmt_range(req, settings.tz)}. "
                       f"האירוע נוסף ליומן שלך והזמנה נשלחה ל-{req.email}.")

    @app.post("/r/{token}/decline")
    def decline(request: Request, token: str, reason: str = Form("")):
        req = load_by_token(token)
        reason = reason.strip()[:500]
        if not db.set_status(req.id, DECLINED, note=reason):
            return _result(request, False, "הבקשה כבר טופלה",
                           f"סטטוס נוכחי: {STATUS_HE.get(req.status, req.status)}", 409)
        extra = f"\nהודעה מ{settings.owner_name}: {reason}\n" if reason else ""
        notifier.send_email(Email(
            to=req.email,
            subject=f"לגבי בקשתך לפגישה עם {settings.owner_name}",
            text=(f"שלום {req.name},\n\nלצערנו המועד שביקשת ({fmt_range(req, req.guest_tz)}) "
                  f"לא מתאים.{extra}\nאפשר לבחור מועד אחר כאן: {settings.public_base_url}/\n"),
        ))
        return _result(request, True, "הבקשה נדחתה", f"הודעה נשלחה ל-{req.email}.")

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
            {"req": r, "when": fmt_range(r, settings.tz), "token": token_for(r)} for r in reqs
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
