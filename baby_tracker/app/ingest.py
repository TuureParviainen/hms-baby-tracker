"""Event ingestion: formatting + sleep-toggle, ported from the n8n flows.

`create_event` is the single funnel used by the REST API and the MQTT
subscriber. It mirrors the n8n "Format Event" node (icons + title/message) and
the `script.baby_sleep_toggle` behaviour.
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from .timefmt import clock

ICONS = {
    "feed": "🍼",
    "diaper": "🧷",
    "sleep": "😴",
    "bath": "🛁",
    "medicine": "💊",
    "tummy_time": "🤸",
    "weight": "⚖️",
    "pump": "🤱",
    "note": "📝",
    "contraction": "⏱️",
    "supply": "🧴",
    "temperature": "🌡️",
    "symptom": "🤒",
    "length": "📏",
    "head_circumference": "🧢",
}


def _fmt_value(value: float | None, unit: str | None) -> str:
    if value is None:
        return ""
    num = str(int(value)) if float(value) == int(value) else str(value)
    return f"{num}{(' ' + unit) if unit else ''}"


def format_event(event_type: str, event_subtype: str | None, note: str | None,
                 when: dt.datetime, timezone: str,
                 value: float | None = None, value_unit: str | None = None,
                 time_format: str = "12h") -> tuple[str, str]:
    """Return (title, message) exactly like the n8n Format Event node.

    A numeric `value` (temperature/weight/length/head_circumference) is appended
    to both the title `(4.2 kg)` and, on its own line, the message.
    `time_format` styles the clock in the message (SDD-006)."""
    icon = ICONS.get(event_type, "📝")
    display = event_type.replace("_", " ")
    title = f"{icon} {display[:1].upper()}{display[1:]}"
    if event_subtype:
        title += f" ({event_subtype})"
    val_str = _fmt_value(value, value_unit)
    if val_str:
        title += f" {val_str}"
    ny = when.astimezone(ZoneInfo(timezone))
    message = f"{title} at {clock(ny, time_format)}"
    if note:
        message += f"\n{note}"
    return title, message


async def resolve_sleep_subtype(db, event_subtype: str | None) -> str:
    """Toggle start<->end based on the latest sleep row (mirrors the HA script)."""
    if event_subtype in ("start", "end"):
        return event_subtype
    latest = await db.latest_of_type("sleep")
    return "end" if (latest and latest.get("event_subtype") == "start") else "start"


# Logging one of these while a sleep is open means the baby is awake: close the
# sleep a few minutes before it (SDD-010). Pump is the parent's, so it isn't here.
AUTO_END_SLEEP_TYPES = ("feed", "diaper", "bath")


async def auto_end_sleep(db, cfg, event_type: str, when: dt.datetime) -> dict | None:
    """Insert a sleep 'end' before a feed/diaper/bath logged during an open sleep.

    Only when the NEWEST sleep row is a start that began before `when`, so a
    backfilled event from before the current sleep (or any event while awake)
    changes nothing. The end goes `auto_end_sleep_min` before the event, or at
    the event itself when the sleep is shorter than that. Returns the new row.
    """
    minutes = int(getattr(cfg, "auto_end_sleep_min", 5) or 0)
    if event_type not in AUTO_END_SLEEP_TYPES or minutes <= 0:
        return None
    latest = await db.latest_of_type("sleep")
    if not latest or latest.get("event_subtype") != "start":
        return None
    start = _parse(latest["logged_at"])
    if when <= start:
        return None
    end = when - dt.timedelta(minutes=minutes)
    if end <= start:
        end = when
    note = f"auto: ended by {event_type}"
    logged_at = end.astimezone(dt.timezone.utc).isoformat()
    row_id = await db.insert_event("sleep", "end", note, logged_at)
    title, message = format_event("sleep", "end", note, end, cfg.timezone, None, None,
                                  getattr(cfg, "time_format", "12h"))
    return {"id": row_id, "event_type": "sleep", "event_subtype": "end", "note": note,
            "logged_at": logged_at, "title": title, "message": message}


_SIDES = {"l": "L", "left": "L", "r": "R", "right": "R"}
_PUMP_SUBTYPE = {"L": "left", "R": "right"}
MAX_DURATION_MIN = 600


def norm_side(side) -> str | None:
    """'L'/'R' from any of l/left/r/right (case-insensitive); None otherwise."""
    if side is None:
        return None
    return _SIDES.get(str(side).strip().lower())


def norm_duration(minutes) -> float | None:
    """Clamp a duration to 0..MAX_DURATION_MIN minutes; None stays None (open)."""
    if minutes is None or minutes == "":
        return None
    try:
        m = float(minutes)
    except (TypeError, ValueError):
        return None
    return round(min(max(m, 0.0), MAX_DURATION_MIN), 1)


def norm_pause(minutes) -> float | None:
    """Total pause minutes, clamped like a duration; 0 or nothing is None. Kept
    to 0.01 min, so the clock doesn't jump when a pause ends."""
    try:
        m = float(minutes)
    except (TypeError, ValueError):
        return None
    return round(min(max(m, 0.0), MAX_DURATION_MIN), 2) or None


def norm_utc(iso) -> str | None:
    """An ISO time as UTC text; None when empty. ValueError when malformed."""
    return _parse(str(iso)).astimezone(dt.timezone.utc).isoformat() if iso else None


def _parse(iso: str) -> dt.datetime:
    d = dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d


async def create_event(db, cfg, event_type: str, event_subtype: str | None = None,
                        note: str | None = None, logged_at: str | None = None,
                        value: float | None = None, value_unit: str | None = None,
                        reminder_id: int | None = None,
                        side: str | None = None,
                        duration_min: float | None = None,
                        running: bool = False,
                        pause_min: float | None = None,
                        paused_at: str | None = None) -> dict:
    """Persist an event; return the stored row + formatted title/message.

    `logged_at` (ISO8601) backfills a missed event at a past time; omit it for
    `now()`. For a backfilled sleep event pass an explicit start/end subtype —
    the start<->end auto-toggle only makes sense for live presses. `value` /
    `value_unit` carry a numeric reading (temperature, weight, length, …).
    `reminder_id` marks the row as the dose a reminder series asked for, which
    re-anchors that series' countdown (SDD-008).
    """
    if event_type == "sleep":
        event_subtype = await resolve_sleep_subtype(db, event_subtype)
    side = norm_side(side)
    duration_min = norm_duration(duration_min)
    # Only a feed with no length yet can be "running": a breast feed with a
    # side, or a bottle (which has no side).
    running = bool(running and event_type == "feed" and duration_min is None
                   and ((event_subtype == "breast" and side) or event_subtype == "bottle"))
    # Pauses (SDD-012) belong to a feed; "paused right now" only to a running one.
    pause_min = norm_pause(pause_min) if event_type == "feed" else None
    paused_at = norm_utc(paused_at) if running else None
    if event_type == "pump":
        # Pump side lives in event_subtype (left/right) for every existing
        # consumer (sensors, reminders, remote); `side` mirrors it.
        side = side or norm_side(event_subtype)
        if side:
            event_subtype = _PUMP_SUBTYPE[side]

    # Always store UTC: logged_at is TEXT and ORDER BY compares it as a string,
    # so a row with a +02:00 offset would sort out of place among UTC rows.
    when = _parse(logged_at).astimezone(dt.timezone.utc) if logged_at else dt.datetime.now(dt.timezone.utc)
    logged_at = when.isoformat()
    sleep_ended = await auto_end_sleep(db, cfg, event_type, when)
    title, message = format_event(event_type, event_subtype, note, when, cfg.timezone,
                                  value, value_unit,
                                  getattr(cfg, "time_format", "12h"))

    row_id = await db.insert_event(event_type, event_subtype, note, logged_at,
                                   value, value_unit, reminder_id, side, duration_min,
                                   running, pause_min, paused_at)
    return {
        "id": row_id,
        "event_type": event_type,
        "event_subtype": event_subtype,
        "note": note,
        "logged_at": logged_at,
        "value": value,
        "value_unit": value_unit,
        "reminder_id": reminder_id,
        "side": side,
        "duration_min": duration_min,
        "running": 1 if running else None,
        "pause_min": pause_min,
        "paused_at": paused_at,
        "title": title,
        "message": message,
        "sleep_ended": sleep_ended,
    }
