"""Notifications: the owner's approval request, and the guest's e-mails."""
from __future__ import annotations

import logging
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

import httpx

from .config import Settings

log = logging.getLogger(__name__)


@dataclass
class Email:
    to: str
    subject: str
    text: str
    html: str = ""
    ics: str = ""  # optional calendar invitation
    ics_method: str = "REQUEST"


@dataclass
class OwnerAlert:
    title: str
    text: str
    review_url: str  # page with Approve / Decline buttons
    approve_url: str  # POST endpoint (used by ntfy one-tap action)
    decline_url: str


class Notifier:
    """Sends through every channel that is configured. Failures are logged, not raised."""

    def __init__(self, settings: Settings):
        self.s = settings
        self.sent: list = []  # kept for tests / debugging

    # ---- channels -------------------------------------------------------
    def send_email(self, mail: Email) -> bool:
        self.sent.append(mail)
        s = self.s
        if not s.smtp_host:
            log.warning("SMTP not configured - e-mail to %s not sent:\n%s\n%s",
                        mail.to, mail.subject, mail.text)
            return False
        msg = EmailMessage()
        msg["Subject"] = mail.subject
        msg["From"] = formataddr((s.owner_name, s.smtp_from))
        msg["To"] = mail.to
        msg["Message-ID"] = make_msgid()
        if s.owner_email and mail.to != s.owner_email:
            msg["Reply-To"] = s.owner_email
        msg.set_content(mail.text)
        if mail.html:
            msg.add_alternative(mail.html, subtype="html")
        if mail.ics:
            # text/calendar part makes Gmail / Apple Mail / Outlook show "Add to calendar".
            msg.add_attachment(
                mail.ics.encode(),
                maintype="text",
                subtype="calendar",
                filename="invite.ics",
                params={"method": mail.ics_method, "charset": "UTF-8"},
            )
        try:
            if s.smtp_ssl:
                with smtplib.SMTP_SSL(s.smtp_host, s.smtp_port,
                                      context=ssl.create_default_context(), timeout=20) as smtp:
                    self._login_send(smtp, msg)
            else:
                with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
                    smtp.starttls(context=ssl.create_default_context())
                    self._login_send(smtp, msg)
            return True
        except Exception:  # noqa: BLE001
            log.exception("Sending e-mail to %s failed", mail.to)
            return False

    def _login_send(self, smtp: smtplib.SMTP, msg: EmailMessage) -> None:
        if self.s.smtp_username:
            smtp.login(self.s.smtp_username, self.s.smtp_password)
        smtp.send_message(msg)

    def send_telegram(self, alert: OwnerAlert) -> bool:
        s = self.s
        if not (s.telegram_bot_token and s.telegram_chat_id):
            return False
        self.sent.append(("telegram", alert))
        payload = {
            "chat_id": s.telegram_chat_id,
            "text": f"{alert.title}\n\n{alert.text}",
            "reply_markup": {
                "inline_keyboard": [[
                    {"text": "Review: approve / decline", "url": alert.review_url},
                ]]
            },
            "disable_web_page_preview": True,
        }
        try:
            r = httpx.post(
                f"https://api.telegram.org/bot{s.telegram_bot_token}/sendMessage",
                json=payload, timeout=15,
            )
            r.raise_for_status()
            return True
        except Exception:  # noqa: BLE001
            log.exception("Telegram notification failed")
            return False

    def send_ntfy(self, alert: OwnerAlert) -> bool:
        s = self.s
        if not s.ntfy_topic:
            return False
        self.sent.append(("ntfy", alert))
        payload = {
            "topic": s.ntfy_topic,
            "title": alert.title,
            "message": alert.text,
            "priority": 4,
            "tags": ["calendar"],
            "click": alert.review_url,
            "actions": [
                {"action": "http", "label": "✅ Approve", "url": alert.approve_url,
                 "method": "POST", "clear": True},
                {"action": "http", "label": "❌ Decline", "url": alert.decline_url,
                 "method": "POST", "clear": True},
                {"action": "view", "label": "Details", "url": alert.review_url},
            ],
        }
        headers = {"Authorization": f"Bearer {s.ntfy_token}"} if s.ntfy_token else {}
        try:
            r = httpx.post(s.ntfy_server, json=payload, headers=headers, timeout=15)
            r.raise_for_status()
            return True
        except Exception:  # noqa: BLE001
            log.exception("ntfy notification failed")
            return False

    # ---- high level -----------------------------------------------------
    def alert_owner(self, alert: OwnerAlert, email_html: str = "") -> None:
        if self.s.owner_email:
            self.send_email(Email(
                to=self.s.owner_email,
                subject=alert.title,
                text=f"{alert.text}\n\nApprove or decline:\n{alert.review_url}\n",
                html=email_html,
            ))
        self.send_telegram(alert)
        self.send_ntfy(alert)


@dataclass
class RecordingNotifier(Notifier):
    """Notifier that never touches the network (used by tests)."""
    s: Settings = None  # type: ignore[assignment]
    sent: list = field(default_factory=list)

    def send_email(self, mail: Email) -> bool:
        self.sent.append(mail)
        return True

    def send_telegram(self, alert: OwnerAlert) -> bool:
        self.sent.append(("telegram", alert))
        return True

    def send_ntfy(self, alert: OwnerAlert) -> bool:
        self.sent.append(("ntfy", alert))
        return True
