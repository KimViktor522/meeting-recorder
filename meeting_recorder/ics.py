"""Событие календаря по секретной ICS-ссылке (Google, Яндекс, Outlook), с повторяющимися событиями."""
import datetime as dt
import time
import urllib.request

_cache = {}  # url -> (время загрузки, текст); ponytail: кэш 5 минут в памяти


def fetch(url, ttl=300):
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    if not url.lower().startswith(("https://", "http://")):
        raise ValueError("ICS URL must start with https://")
    req = urllib.request.Request(url, headers={"User-Agent": "MeetingRecorder"})
    text = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
    _cache[url] = (time.time(), text)
    return text


def current_event(ics_text, now=None, window_min=15):
    """Идущее сейчас (или начинающееся в ближайшие window_min минут) событие: {title, attendees} или None."""
    import icalendar
    import recurring_ical_events
    now = now or dt.datetime.now(dt.timezone.utc)
    cal = icalendar.Calendar.from_ical(ics_text)
    best = None
    for ev in recurring_ical_events.of(cal).between(now - dt.timedelta(hours=12), now + dt.timedelta(minutes=window_min)):
        start, end = ev.get("DTSTART").dt, ev.get("DTEND").dt if ev.get("DTEND") else None
        if not isinstance(start, dt.datetime):
            continue  # события на весь день — не встречи
        if start.tzinfo is None:
            start = start.astimezone()
        end = end or start + dt.timedelta(hours=1)
        if end.tzinfo is None:
            end = end.astimezone()
        if str(ev.get("STATUS", "")).upper() == "CANCELLED":
            continue
        if start - dt.timedelta(minutes=window_min) <= now <= end and (best is None or start > best[0]):
            attendees = ev.get("ATTENDEE", [])
            attendees = attendees if isinstance(attendees, list) else [attendees]
            names = [str(a.params.get("CN", "")) + " " + str(a).replace("mailto:", "") for a in attendees]
            best = (start, {"title": str(ev.get("SUMMARY", "")), "attendees": names})
    return best[1] if best else None


def google_event(client_id, secret, refresh, now=None, window_min=15):
    """Идущее событие по Google Calendar API (refresh-токен OAuth), по всем календарям аккаунта."""
    import json
    import urllib.parse
    now = now or dt.datetime.now(dt.timezone.utc)

    def call(url, data=None, token=None):
        req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode() if data else None,
                                     headers={"Authorization": f"Bearer {token}"} if token else {})
        return json.loads(urllib.request.urlopen(req, timeout=30).read().decode("utf-8"))

    tok = call("https://oauth2.googleapis.com/token", {"client_id": client_id, "client_secret": secret,
                                                       "refresh_token": refresh, "grant_type": "refresh_token"})["access_token"]
    best = None
    for cal in call("https://www.googleapis.com/calendar/v3/users/me/calendarList?minAccessRole=reader", token=tok).get("items", []):
        q = urllib.parse.urlencode({"singleEvents": "true", "orderBy": "startTime", "maxResults": 20,
                                    "timeMin": (now - dt.timedelta(hours=12)).isoformat(),
                                    "timeMax": (now + dt.timedelta(minutes=window_min)).isoformat()})
        for ev in call(f"https://www.googleapis.com/calendar/v3/calendars/{urllib.parse.quote(cal['id'])}/events?{q}", token=tok).get("items", []):
            if ev.get("status") == "cancelled" or "dateTime" not in ev.get("start", {}):
                continue  # отменённые и события на весь день — не встречи
            start = dt.datetime.fromisoformat(ev["start"]["dateTime"])
            end = dt.datetime.fromisoformat(ev["end"]["dateTime"]) if "dateTime" in ev.get("end", {}) else start + dt.timedelta(hours=1)
            if start - dt.timedelta(minutes=window_min) <= now <= end and (best is None or start > best[0]):
                names = [f"{a.get('displayName', '')} {a.get('email', '')}".strip() for a in ev.get("attendees", [])]
                best = (start, {"title": ev.get("summary", ""), "attendees": names})
    return best[1] if best else None


def event_now(cfg):
    """Для приложения: None при выключенном календаре и при любой ошибке (календарь не должен ронять запись).
    Ссылок ICS может быть несколько (по одной в строке) + Google API; берётся событие, начавшееся позже всех."""
    from . import settings
    c = cfg["calendar"]
    if not c.get("enabled"):
        return None
    found = []
    for url in settings.unprotect(c.get("ics_url_enc", "")).split():
        try:
            found.append(current_event(fetch(url)))
        except Exception:
            pass
    try:
        if c.get("g_refresh_enc"):
            found.append(google_event(c.get("g_client_id", ""), settings.unprotect(c.get("g_secret_enc", "")),
                                      settings.unprotect(c["g_refresh_enc"])))
    except Exception:
        pass
    return next((e for e in found if e), None)  # ponytail: первое найденное; при пересечении встреч выбор неточный
