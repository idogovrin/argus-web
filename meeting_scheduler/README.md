<div dir="rtl">

# 📅 פלטפורמה לקביעת פגישות, עם אישור שלך לפני שהפגישה נקבעת

אנשים נכנסים לקישור שלך, רואים רק זמנים שבאמת פנויים ב-Apple Calendar שלך, ושולחים בקשה.
**הפגישה לא נקבעת עד שאתה מאשר.** אחרי האישור היא נכנסת אוטומטית ליומן שלך, והצד השני מקבל הזמנה ליומן שלו.

## איך זה עובד

```
אורח בוחר מועד פנוי  ──►  בקשה "ממתינה" (המועד שמור ולא מוצע לאחרים)
                              │
                              ▼
               התראה אליך: מייל / טלגרם / Push לאייפון (ntfy)
                              │
             ┌────────────────┴────────────────┐
             ▼                                 ▼
          ✅ אישור                            ❌ דחייה
  • האירוע נשמר ב-Apple Calendar שלך     • האורח מקבל הודעה (עם הסבר אם כתבת)
  • האורח מקבל מייל אישור + invite.ics    • המועד חוזר להיות פנוי
    שמוסיף את הפגישה ליומן שלו
```

- הזמינות מחושבת לפי **שעות העבודה שהגדרת** פחות **האירועים ביומני iCloud שלך** (אירועים שמסומנים "פנוי" לא חוסמים).
- בקשה שלא אישרת תוך `HOLD_HOURS` שעות (ברירת מחדל: 48) פגה, והאורח מקבל הודעה.
- אם בינתיים נכנס ליומן שלך אירוע באותו זמן, תראה אזהרה לפני האישור.
- השעות מוצגות לאורח לפי אזור הזמן שלו.
- דף ניהול ב-`/admin` עם כל הבקשות הממתינות והפגישות הקרובות.

<img src="docs/booking.png" width="260"> <img src="docs/review.png" width="260">

## הרצה מקומית (בלי iCloud, לניסיון)

</div>

```bash
cd meeting_scheduler
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # CALENDAR_BACKEND=mock is the default
uvicorn --factory app.main:create_app --reload
```

<div dir="rtl">

פותחים http://localhost:8000. בלי הגדרת SMTP, המיילים (כולל קישור האישור) מודפסים ללוג של השרת.

בדיקות:

</div>

```bash
pip install -r requirements-dev.txt && pytest
```

<div dir="rtl">

## חיבור ל-Apple Calendar (iCloud)

1. נכנסים ל-[account.apple.com](https://account.apple.com) ← **כניסה ואבטחה** ← **סיסמאות ספציפיות ליישומים** ← יוצרים סיסמה חדשה (למשל "Meetings").
2. ב-`.env`:

</div>

```ini
CALENDAR_BACKEND=icloud
ICLOUD_USERNAME=your-apple-id@icloud.com
ICLOUD_APP_PASSWORD=abcd-efgh-ijkl-mnop
BOOKING_CALENDAR=Work        # the calendar approved meetings go into
BUSY_CALENDARS=              # empty = every calendar blocks time
```

<div dir="rtl">

כדי לראות את שמות היומנים שלך: נכנסים ל-`/admin/calendars` (עם סיסמת הניהול).

> הסיסמה הספציפית נותנת גישה ליומנים, לאנשי הקשר ולתזכורות ב-iCloud, אבל לא לחשבון Apple עצמו. שומרים אותה רק בקובץ `.env` או במשתני הסביבה של השרת, לעולם לא ב-git.

## התראות אליך

צריך לפחות ערוץ אחד. מומלץ מייל + אחד מערוצי ה-Push.

### מייל (וגם המיילים לאורחים)
עם Gmail: מפעילים אימות דו-שלבי, יוצרים [App Password](https://myaccount.google.com/apppasswords), וממלאים:

</div>

```ini
OWNER_EMAIL=you@gmail.com
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=you@gmail.com
SMTP_PASSWORD=xxxx xxxx xxxx xxxx
```

<div dir="rtl">

### Push לאייפון עם ntfy: אישור בלחיצה אחת מההתראה
1. מתקינים את האפליקציה [ntfy](https://apps.apple.com/app/ntfy/id1625396347).
2. נרשמים ל-topic עם שם ארוך ואקראי (השם הוא בעצם הסיסמה), למשל `meet-k3j9x2p7q`.
3. ממלאים `NTFY_TOPIC=meet-k3j9x2p7q`.

ההתראה כוללת כפתורי **✅ אשר** / **❌ דחה** שעובדים ישר מההתראה. אם יש התנגשות ביומן, האישור המהיר ייחסם וצריך לפתוח את הדף.

### טלגרם
1. ב-[@BotFather](https://t.me/BotFather) שולחים `/newbot` ומעתיקים את ה-token.
2. שולחים הודעה כלשהי לבוט החדש, ואז פותחים `https://api.telegram.org/bot<TOKEN>/getUpdates` ומעתיקים את `chat.id`.
3. ממלאים `TELEGRAM_BOT_TOKEN` ו-`TELEGRAM_CHAT_ID`.

## העלאה לאוויר

צריך שרת שרץ כל הזמן, עם HTTPS ודיסק קבוע לקובץ ה-SQLite. יש `Dockerfile` מוכן, והנתונים נשמרים ב-`/data`.

- **Railway / Fly.io / Render**: מחברים את הריפו, מגדירים את תיקיית השורש כ-`meeting_scheduler`, מוסיפים Volume שמחובר ל-`/data`, ומזינים את המשתנים מ-`.env.example` במסך ה-Variables.
- **שרת VPS**: מריצים את זה:

</div>

```bash
docker build -t meetings meeting_scheduler
docker run -d --restart=always -p 8000:8000 --env-file meeting_scheduler/.env -v meetings-data:/data meetings
```

<div dir="rtl">

וחשוב לא לשכוח:
- `PUBLIC_BASE_URL` = הכתובת האמיתית (https), כי ממנה בנויים הקישורים בהתראות.
- `SECRET_KEY` = מחרוזת אקראית ארוכה (`python -c "import secrets; print(secrets.token_urlsafe(32))"`). היא חותמת את קישורי האישור.
- `ADMIN_PASSWORD` לדף הניהול.

## אבטחה בקצרה
- קישורי האישור חתומים ב-HMAC. בלי `SECRET_KEY` אי אפשר לזייף אותם.
- **פתיחת** קישור אף פעם לא מאשרת. האישור נעשה רק בלחיצה על כפתור (POST), כך שסורקי קישורים במייל לא יאשרו פגישות בטעות.
- יש שדה מלכודת לבוטים, ומגבלה של 3 בקשות ממתינות לכל כתובת מייל.
- האירוע ביומן שלך נשמר בלי משתתפים, כך ש-iCloud לא שולח הזמנות כפולות. ההזמנה לאורח נשלחת מהשרת.

## הגדרות זמינות
כל ההגדרות נמצאות ב-`.env.example`. הכי חשובה היא `AVAILABILITY`:

</div>

```ini
# Sun–Thu 9–13 and 14–18, Friday 9–12
AVAILABILITY=sun-thu=09:00-13:00,14:00-18:00; fri=09:00-12:00
MEETING_DURATIONS=30,60
BUFFER_MINUTES=10
MIN_NOTICE_HOURS=12
BOOKING_WINDOW_DAYS=21
```

<div dir="rtl">

## מבנה הקוד

| קובץ | תפקיד |
|---|---|
| `app/main.py` | כל הנתיבים: דף ההזמנה, שליחת בקשה, אישור/דחייה, ניהול |
| `app/availability.py` | חישוב חלונות פנויים (כולל מעבר שעון קיץ/חורף) |
| `app/calendar_backend.py` | חיבור ל-iCloud ב-CalDAV, ויומן mock לפיתוח |
| `app/notifier.py` | מייל (SMTP), טלגרם, ntfy |
| `app/ics.py` | בניית האירוע ליומן שלך וההזמנה לאורח |
| `app/db.py` | SQLite |

</div>
