# 📅 Meeting scheduler with owner approval

People open your booking link, see only the times that are really free in your Apple Calendar,
choose **face to face or Zoom**, and send a request. **Nothing is booked until you approve it.**
Once you approve, the meeting goes into your calendar automatically and the guest gets a calendar
invitation for theirs.

## How it works

```
Guest picks a free time + face to face / Zoom  ──►  request is "pending" (the slot is held)
                                  │
                                  ▼
          You get a notification: email / Telegram / iPhone push (ntfy)
                                  │
              ┌───────────────────┴───────────────────┐
              ▼                                       ▼
          ✅ Approve                               ❌ Decline
  • Event saved to your Apple Calendar        • Guest is told (with your note, if any)
  • Guest gets a confirmation email with      • The slot becomes free again
    invite.ics (address or Zoom link inside)
```

- Availability = **your working hours** minus **events in your iCloud calendars** (events marked "Free" don't block).
- A request you don't answer within `HOLD_HOURS` (default 48) expires and the guest is told.
- If something lands in your calendar at the same time meanwhile, you'll see a warning before approving.
- Guests see times in their own time zone.
- `/admin` lists pending requests and upcoming meetings.

<img src="docs/booking.png" width="260"> <img src="docs/review.png" width="260">

## Run it locally (no iCloud, to try it out)

```bash
cd meeting_scheduler
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # CALENDAR_BACKEND=mock is the default
uvicorn --factory app.main:create_app --reload
```

Open http://localhost:8000. Without SMTP configured, emails (including the approve link) are printed to the server log.

Tests:

```bash
pip install -r requirements-dev.txt && pytest
```

## Your photo and details

```ini
OWNER_NAME=Ido
OWNER_PHOTO=/data/me.jpg          # or an https:// link to an image
```

Use a JPG or PNG (iPhone HEIC photos don't display in every browser). Without a photo, the page shows your initial in a circle. A square photo of at least 300×300 looks best.

## Face to face or Zoom

```ini
MEETING_TYPES=in_person,zoom      # or just one of them
IN_PERSON_LOCATION=Rothschild Blvd 1, Tel Aviv
ZOOM_LINK=https://zoom.us/j/1234567890
```

The address or the Zoom link goes into the event in your calendar and into the guest's invitation.

## Connecting Apple Calendar (iCloud)

1. Go to [account.apple.com](https://account.apple.com) → **Sign-In and Security** → **App-Specific Passwords** → create one (e.g. "Meetings").
2. In `.env`:

```ini
CALENDAR_BACKEND=icloud
ICLOUD_USERNAME=your-apple-id@icloud.com
ICLOUD_APP_PASSWORD=abcd-efgh-ijkl-mnop
BOOKING_CALENDAR=Work        # the calendar approved meetings go into
BUSY_CALENDARS=              # empty = every calendar blocks time
```

To see your calendar names, open `/admin/calendars` (with the admin password).

> The app-specific password gives access to iCloud calendars, contacts and reminders, but not to your Apple account itself. Keep it only in `.env` or the server's environment variables, never in git.

## Notifications to you

You need at least one channel. Email plus one push channel is recommended.

### Email (also used for guest emails)
With Gmail: turn on 2-step verification, create an [App Password](https://myaccount.google.com/apppasswords), and set:

```ini
OWNER_EMAIL=you@gmail.com
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=you@gmail.com
SMTP_PASSWORD=xxxx xxxx xxxx xxxx
```

### iPhone push with ntfy: one-tap approve from the notification
1. Install the [ntfy](https://apps.apple.com/app/ntfy/id1625396347) app.
2. Subscribe to a long random topic name (the name acts as the password), e.g. `meet-k3j9x2p7q`.
3. Set `NTFY_TOPIC=meet-k3j9x2p7q`.

The notification has **✅ Approve** / **❌ Decline** buttons that work right from the lock screen. If there's a calendar conflict, one-tap approve is blocked and you need to open the page.

### Telegram
1. Message [@BotFather](https://t.me/BotFather), send `/newbot`, copy the token.
2. Send any message to your new bot, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `chat.id`.
3. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.

## Going live

You need a server that's always on, with HTTPS and a persistent disk for the SQLite file. There's a ready `Dockerfile`; data is kept in `/data` (put your photo there too).

- **Railway / Fly.io / Render**: connect the repo, set the root directory to `meeting_scheduler`, add a volume mounted at `/data`, and enter the variables from `.env.example`.
- **A VPS**:

```bash
docker build -t meetings meeting_scheduler
docker run -d --restart=always -p 8000:8000 --env-file meeting_scheduler/.env -v meetings-data:/data meetings
```

Don't forget:
- `PUBLIC_BASE_URL` = the real https address; the links in notifications are built from it.
- `SECRET_KEY` = a long random string (`python -c "import secrets; print(secrets.token_urlsafe(32))"`); it signs the approve links.
- `ADMIN_PASSWORD` for the admin page.

## Security in brief
- Approve links are HMAC-signed; they can't be forged without `SECRET_KEY`.
- **Opening** a link never approves anything. Approval only happens on a button press (POST), so email link scanners can't approve meetings by accident.
- A honeypot field catches bots, and each email address can have at most 3 pending requests.
- The event in your calendar is saved without attendees, so iCloud doesn't send duplicate invitations; the guest's invitation comes from the server.

## Availability settings
All settings are in `.env.example`. The most important one is `AVAILABILITY`:

```ini
# Sun–Thu 9–13 and 14–18, Friday 9–12
AVAILABILITY=sun-thu=09:00-13:00,14:00-18:00; fri=09:00-12:00
MEETING_DURATIONS=30,60
BUFFER_MINUTES=10
MIN_NOTICE_HOURS=12
BOOKING_WINDOW_DAYS=21
CLOCK=24                     # or 12 for AM/PM
```

## Code layout

| File | Role |
|---|---|
| `app/main.py` | All routes: booking page, requests, approve/decline, admin |
| `app/availability.py` | Free-slot calculation (handles daylight saving changes) |
| `app/calendar_backend.py` | iCloud over CalDAV, plus a mock calendar for development |
| `app/notifier.py` | Email (SMTP), Telegram, ntfy |
| `app/ics.py` | The event for your calendar and the guest's invitation |
| `app/db.py` | SQLite |
