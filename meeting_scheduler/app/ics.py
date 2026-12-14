"""iCalendar (.ics) builders: the owner's calendar event and the guest's invitation."""
from __future__ import annotations

from datetime import timezone

from icalendar import Calendar, Event, vCalAddress, vText

from .config import MEETING_TYPE_LABELS
from .db import MeetingRequest, utcnow

PRODID = "-//Meeting Scheduler//EN"


def _base_event(req: MeetingRequest, summary: str, description: str, location: str) -> Event:
    ev = Event()
    ev.add("uid", req.uid)
    ev.add("dtstamp", utcnow())
    ev.add("dtstart", req.start.astimezone(timezone.utc))
    ev.add("dtend", req.end.astimezone(timezone.utc))
    ev.add("summary", summary)
    if description:
        ev.add("description", description)
    if location:
        ev.add("location", location)
    return ev


def owner_event_ics(req: MeetingRequest, summary: str, location: str) -> str:
    """Event saved into the owner's Apple Calendar (no attendees, so iCloud sends nothing)."""
    lines = [f"With: {req.name} <{req.email}>",
             f"How: {MEETING_TYPE_LABELS.get(req.meeting_type, req.meeting_type)}"]
    if req.phone:
        lines.append(f"Phone: {req.phone}")
    if req.topic:
        lines.append(f"Topic: {req.topic}")
    cal = Calendar()
    cal.add("prodid", PRODID)
    cal.add("version", "2.0")
    ev = _base_event(req, summary, "\n".join(lines), location)
    ev.add("transp", "OPAQUE")
    cal.add_component(ev)
    return cal.to_ical().decode()


def guest_invite_ics(
    req: MeetingRequest,
    summary: str,
    location: str,
    organizer_name: str,
    organizer_email: str,
    method: str = "REQUEST",
) -> str:
    """Invitation e-mailed to the guest so the meeting lands in *their* calendar too."""
    cal = Calendar()
    cal.add("prodid", PRODID)
    cal.add("version", "2.0")
    cal.add("method", method)
    description = "\n".join(x for x in (location, req.topic) if x)
    ev = _base_event(req, summary, description, location)
    if organizer_email:
        org = vCalAddress(f"mailto:{organizer_email}")
        org.params["cn"] = vText(organizer_name)
        ev["organizer"] = org
    att = vCalAddress(f"mailto:{req.email}")
    att.params["cn"] = vText(req.name)
    att.params["role"] = vText("REQ-PARTICIPANT")
    att.params["partstat"] = vText("ACCEPTED")
    ev.add("attendee", att, encode=0)
    ev.add("status", "CANCELLED" if method == "CANCEL" else "CONFIRMED")
    ev.add("sequence", 1 if method == "CANCEL" else 0)
    cal.add_component(ev)
    return cal.to_ical().decode()
