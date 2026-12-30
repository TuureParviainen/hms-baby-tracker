"""Feeding / sleep / pumping patterns for the Stats tab (day, week, month).

Everything is computed in Python from the raw rows: ~20k events a year is a few
milliseconds, and logged_at is TEXT with mixed UTC offsets, so SQL string range
filters would be subtly wrong. Day buckets start at a configurable local hour
(default 06:00, so a night's sleep stays in one row) and are built per date from
local wall-clock time, so DST days are 23 h / 25 h long instead of drifting.
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

VIEWS = {"day": 1, "week": 7, "month": 30}
TYPES = ("feed", "pump", "sleep", "diaper")
# A feed started from the sheet's "Start now" with no duration yet counts as
# running for at most this long; older open rows are treated as untagged taps.
OPEN_FEED_MAX = dt.timedelta(hours=3)
RUNNING_FEED_SUBTYPES = ("breast", "bottle")
# Sleep without an end older than this is a forgotten "sleep end"; cap it.
OPEN_SLEEP_MAX = dt.timedelta(hours=14)


def _parse(iso: str) -> dt.datetime:
    d = dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc)


def _ms(d: dt.datetime) -> int:
    return int(d.timestamp() * 1000)


def day_bounds(date: dt.date, tz: ZoneInfo, start_hour: int) -> tuple[dt.datetime, dt.datetime]:
    """[start, end) in UTC of the local 'day' that begins at start_hour on `date`."""
    a = dt.datetime(date.year, date.month, date.day, start_hour, tzinfo=tz)
    n = date + dt.timedelta(days=1)
    b = dt.datetime(n.year, n.month, n.day, start_hour, tzinfo=tz)
    return a.astimezone(dt.timezone.utc), b.astimezone(dt.timezone.utc)


def pair_sleeps(rows: list[dict], now: dt.datetime) -> list[dict]:
    """Sleep intervals from start/end rows (sorted by time).

    A start while already asleep closes the previous sleep at that start (a
    missed 'end'); an end with no open start is dropped; a sleep still open at
    the end of the data runs to `now` (capped at OPEN_SLEEP_MAX)."""
    out, open_at = [], None
    for r in rows:
        t = r["_t"]
        if r.get("event_subtype") == "start":
            if open_at is not None:
                out.append({"start": open_at, "end": t, "open": False, "guessed_end": True})
            open_at = t
        elif r.get("event_subtype") == "end" and open_at is not None:
            out.append({"start": open_at, "end": t, "open": False, "guessed_end": False})
            open_at = None
    if open_at is not None:
        end = min(now, open_at + OPEN_SLEEP_MAX)
        out.append({"start": open_at, "end": end, "open": end == now, "guessed_end": end != now})
    return out


def is_running(r: dict, now: dt.datetime) -> bool:
    """A "Start now" feed that is still open (a pause doesn't end it)."""
    return bool(r.get("event_type") == "feed" and r.get("event_subtype") in RUNNING_FEED_SUBTYPES
                and r.get("running") and r.get("duration_min") is None
                and now - _parse(r["logged_at"]) <= OPEN_FEED_MAX)


def feed_span(r: dict, t: dt.datetime, now: dt.datetime) -> tuple[dt.datetime | None, bool, float]:
    """(end, still open, active minutes) of a row starting at `t` (SDD-012).

    `duration_min` is active time only, so the end is start + active + pauses. A
    paused feed ends, for now, where the pause began: also once it is too old to
    be running, because the time fed before the pause is known. End is None when
    the length is unknown (a one-tap log, or a forgotten running feed)."""
    pause = float(r.get("pause_min") or 0)
    dur = r.get("duration_min")
    if dur is not None:
        return t + dt.timedelta(minutes=float(dur) + pause), False, float(dur)
    if not r.get("running") or r.get("event_type") != "feed":
        return None, False, 0.0
    is_open = now - t <= OPEN_FEED_MAX
    if r.get("paused_at"):
        end = max(t, min(now, _parse(r["paused_at"])))
    elif is_open:
        end = max(t, now)
    else:
        return None, False, 0.0
    return end, is_open, max(0.0, (end - t).total_seconds() / 60 - pause)


def _active_share(it: dict) -> float:
    """Active part of a drawn interval (1 without pauses), to scale the piece of
    it that falls in a day."""
    span = (it["end"] - it["start"]).total_seconds() / 60
    return min(1.0, it.get("active_min", span) / span) if span > 0 else 1.0


def _overlap_min(s: dt.datetime, e: dt.datetime, a: dt.datetime, b: dt.datetime) -> float:
    lo, hi = max(s, a), min(e, b)
    return max(0.0, (hi - lo).total_seconds() / 60)


MAX_DAYS = 92


def build(rows: list[dict], tz_name: str, view: str, date: dt.date,
          start_hour: int = 6, now: dt.datetime | None = None,
          n_days: int | None = None) -> dict:
    """The /api/stats payload: per-day buckets, drawable intervals and points.

    `date` is the LAST day shown; `n_days` (custom range) overrides the view's
    length and is capped at MAX_DAYS."""
    tz = ZoneInfo(tz_name)
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    n_days = max(1, min(MAX_DAYS, int(n_days))) if n_days else VIEWS.get(view, 1)
    start_hour = max(0, min(23, int(start_hour)))
    dates = [date - dt.timedelta(days=n_days - 1 - i) for i in range(n_days)]
    bounds = [day_bounds(d, tz, start_hour) for d in dates]
    win_a, win_b = bounds[0][0], bounds[-1][1]

    evs = []
    for r in rows:
        try:
            r = {**r, "_t": _parse(r["logged_at"])}
        except (KeyError, TypeError, ValueError):
            continue
        evs.append(r)
    evs.sort(key=lambda r: r["_t"])

    # --- intervals (things with a length) and points (instants) ------------
    intervals, points = [], []
    for s in pair_sleeps([r for r in evs if r["event_type"] == "sleep"], now):
        if s["end"] > win_a and s["start"] < win_b:
            intervals.append({"type": "sleep", "side": None, "start": s["start"], "end": s["end"],
                              "open": s["open"], "guessed_end": s["guessed_end"]})
    for r in evs:
        t, et, sub = r["_t"], r["event_type"], r.get("event_subtype")
        if not (win_a - OPEN_SLEEP_MAX <= t < win_b):
            continue
        dur = r.get("duration_min")
        ml = r.get("value") if (r.get("value_unit") or "").lower() == "ml" else None
        # A bottle is drawn once it has a length, or while it runs ("Start now").
        timed_bottle = et == "feed" and sub == "bottle" and (dur is not None or r.get("running"))
        if (et == "feed" and sub == "breast") or et == "pump" or timed_bottle:
            end, is_open, active = feed_span(r, t, now)   # end None = untagged one-tap log
            side = r.get("side")
            if et == "pump" and not side:
                side = {"left": "L", "right": "R"}.get(sub or "")
            item = {"id": r["id"], "type": "feed" if et == "feed" else "pump",
                    "sub": sub, "side": side, "ml": ml, "start": t,
                    "end": end, "open": is_open, "active_min": round(active, 1),
                    "pause_min": r.get("pause_min"), "paused": bool(is_open and r.get("paused_at")),
                    "untagged": sub == "breast" and (side is None or end is None)}
            if end is not None and end > t:
                if end > win_a and t < win_b:
                    intervals.append(item)
            elif win_a <= t < win_b:
                points.append(item)
        elif win_a <= t < win_b and et in ("feed", "diaper"):
            points.append({"id": r["id"], "type": et, "sub": sub, "side": None, "ml": ml,
                           "start": t, "end": None, "open": False, "untagged": False})

    # --- per-day KPIs -------------------------------------------------------
    days = []
    for d, (a, b) in zip(dates, bounds):
        k = {"feeds": 0, "breast_feeds": 0, "feed_min": 0.0, "L_min": 0.0, "R_min": 0.0,
             "untagged_feeds": 0, "bottle_feeds": 0, "bottle_ml": 0.0, "solid_feeds": 0,
             "pumps": 0, "pump_min": 0.0, "pump_ml": 0.0, "sleep_min": 0.0,
             "longest_sleep_min": 0.0, "sleeps": 0, "diapers": 0, "longest_feed_gap_min": None}
        feed_starts = []
        has_data = False
        for it in intervals + points:
            st = it["start"]
            starts_here = a <= st < b
            if it["type"] == "sleep":
                m = _overlap_min(st, it["end"], a, b)
                if m > 0:
                    has_data = True
                    k["sleep_min"] += m
                if starts_here:
                    # Longest stretch = the whole sleep (not clipped at the day
                    # edge), counted on the day it started.
                    k["sleeps"] += 1
                    full_len = (it["end"] - st).total_seconds() / 60
                    k["longest_sleep_min"] = max(k["longest_sleep_min"], full_len)
                continue
            if starts_here:
                has_data = True
            if it["type"] == "feed":
                if it["end"] is not None:
                    m = _overlap_min(st, it["end"], a, b) * _active_share(it)
                    k["feed_min"] += m
                    if it["side"] in ("L", "R"):
                        k[it["side"] + "_min"] += m
                if not starts_here:
                    continue
                k["feeds"] += 1
                feed_starts.append(st)
                if it["sub"] == "breast":
                    k["breast_feeds"] += 1
                    k["untagged_feeds"] += 1 if it["untagged"] else 0
                elif it["sub"] == "bottle":
                    k["bottle_feeds"] += 1
                    k["bottle_ml"] += it["ml"] or 0
                elif it["sub"] == "solid":
                    k["solid_feeds"] += 1
            elif it["type"] == "pump":
                if it["end"] is not None:
                    k["pump_min"] += _overlap_min(st, it["end"], a, b)
                if starts_here:
                    k["pumps"] += 1
                    k["pump_ml"] += it["ml"] or 0
            elif it["type"] == "diaper" and starts_here:
                k["diapers"] += 1
        feed_starts.sort()
        gaps = [(y - x).total_seconds() / 60 for x, y in zip(feed_starts, feed_starts[1:])]
        k["longest_feed_gap_min"] = round(max(gaps)) if gaps else None
        for key, v in k.items():
            if isinstance(v, float):
                k[key] = round(v, 1)
        days.append({"date": d.isoformat(), "start_ms": _ms(a), "end_ms": _ms(b),
                     "partial": b > now, "future": a > now, "has_data": has_data, "kpi": k})

    # --- range averages over complete days that have data -------------------
    full = [x for x in days if x["has_data"] and not x["partial"]]
    avg = {}
    if full:
        for key in ("feeds", "feed_min", "L_min", "R_min", "sleep_min", "longest_sleep_min",
                    "pumps", "pump_ml", "diapers", "bottle_ml"):
            avg[key] = round(sum(x["kpi"][key] for x in full) / len(full), 1)

    def ser(it):
        return {**{k: v for k, v in it.items() if k not in ("start", "end")},
                "start_ms": _ms(it["start"]),
                "end_ms": _ms(it["end"]) if it["end"] is not None else None}

    return {"view": view if (view in VIEWS or view == "custom") else "day",
            "date": date.isoformat(), "start": dates[0].isoformat(), "n_days": n_days,
            "tz": tz_name, "start_hour": start_hour, "now_ms": _ms(now),
            "days": days, "avg": avg, "avg_days": len(full),
            "intervals": [ser(i) for i in sorted(intervals, key=lambda i: i["start"])],
            "points": [ser(p) for p in sorted(points, key=lambda p: p["start"])]}


def last_feeds(rows: list[dict], now: dt.datetime | None = None) -> dict:
    """What the feed sheet needs: last breast side, last pump, running feeds."""
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    evs = sorted((r for r in rows if r.get("logged_at")), key=lambda r: _parse(r["logged_at"]),
                 reverse=True)
    last_breast = next((r for r in evs if r["event_type"] == "feed"
                        and r.get("event_subtype") == "breast" and r.get("side")), None)
    last_pump = next((r for r in evs if r["event_type"] == "pump"), None)
    last_bottle = next((r for r in evs if r["event_type"] == "feed"
                        and r.get("event_subtype") == "bottle"), None)
    # "Start now" feeds still open: breast (with a side) or bottle (no side).
    running = [r for r in evs if is_running(r, now)]

    def slim(r):
        if not r:
            return None
        side = r.get("side") or {"left": "L", "right": "R"}.get(r.get("event_subtype") or "")
        return {"id": r["id"], "kind": r.get("event_subtype"), "side": side,
                "logged_at": r["logged_at"],
                "duration_min": r.get("duration_min"),
                "pause_min": r.get("pause_min"), "paused_at": r.get("paused_at"),
                "ml": r.get("value") if (r.get("value_unit") or "").lower() == "ml" else None}

    return {"breast": slim(last_breast), "pump": slim(last_pump), "bottle": slim(last_bottle),
            "running": [slim(r) for r in running], "now_ms": _ms(now)}


# --- AI summary digest helpers (SDD-011) --------------------------------------
# Feeds this close together are ONE feeding: "L then R" is two rows but a single
# feed, and a bottle top-up right after the breast belongs to it as well.
FEED_SESSION_GAP_MIN = 30
NIGHT_START_HOUR = 22          # night = 22:00 -> the 06:00 day start
DIGEST_TYPES = ("feed", "pump", "sleep", "diaper", "bath", "tummy_time", "medicine")


def _with_t(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        try:
            out.append({**r, "_t": _parse(r["logged_at"])})
        except (KeyError, TypeError, ValueError):
            continue
    out.sort(key=lambda r: r["_t"])
    return out


def _ml(r: dict) -> float:
    return float(r.get("value") or 0) if (r.get("value_unit") or "").lower() == "ml" else 0.0


def feed_sessions(rows: list[dict], now: dt.datetime,
                  gap_min: float = FEED_SESSION_GAP_MIN) -> list[dict]:
    """Group feed rows (breast/bottle/solid) into feeding sessions.

    A row's end comes from feed_span() (pauses included, SDD-012), else it is
    its start. A row starting at most `gap_min` after
    the current session's end joins it. Returns sessions oldest first with
    start, end, rows, minutes (sum of active row lengths), L/R minutes, ml and kinds."""
    gap = dt.timedelta(minutes=gap_min)
    out: list[dict] = []
    for r in _with_t([r for r in rows if r.get("event_type") == "feed"]):
        t = r["_t"]
        end, _, minutes = feed_span(r, t, now)
        end = end or t
        cur = out[-1] if out else None
        if cur is None or t > cur["end"] + gap:
            cur = {"start": t, "end": end, "rows": 0, "minutes": 0.0, "L_min": 0.0,
                   "R_min": 0.0, "ml": 0.0, "kinds": []}
            out.append(cur)
        cur["end"] = max(cur["end"], end)
        cur["rows"] += 1
        cur["minutes"] += minutes
        if r.get("side") in ("L", "R"):
            cur[r["side"] + "_min"] += minutes
        cur["ml"] += _ml(r)
        sub = r.get("event_subtype") or "?"
        if sub not in cur["kinds"]:
            cur["kinds"].append(sub)
    return out


def _night_bounds(a: dt.datetime, b: dt.datetime, tz: ZoneInfo) -> tuple[dt.datetime, dt.datetime]:
    """22:00 of the day that starts at `a` (local) -> the day's end `b`."""
    la = a.astimezone(tz)
    n = dt.datetime(la.year, la.month, la.day, NIGHT_START_HOUR, tzinfo=tz).astimezone(dt.timezone.utc)
    return n, b


def window_kpis(rows: list[dict], a: dt.datetime, b: dt.datetime, now: dt.datetime,
                tz_name: str) -> dict:
    """Aggregate numbers for one [a, b) window (b is clipped to now): feed
    sessions, sleep, diapers, pumps and other counts. Numbers only."""
    tz = ZoneInfo(tz_name)
    b_eff = min(b, now)
    na, nb = _night_bounds(a, b, tz)
    evs = _with_t(rows)
    inwin = [r for r in evs if a <= r["_t"] < b_eff]

    def n(etype, sub=None):
        return sum(1 for r in inwin if r["event_type"] == etype
                   and (sub is None or r.get("event_subtype") == sub))

    # Sessions are assigned to the window they START in. Feeds just before `a`
    # are included so a session crossing the edge isn't split in two.
    sess = [s for s in feed_sessions([r for r in evs if a - dt.timedelta(hours=3) <= r["_t"] < b_eff], now)
            if a <= s["start"] < b_eff]
    starts = [s["start"] for s in sess]
    gaps = [(y - x).total_seconds() / 60 for x, y in zip(starts, starts[1:])]

    sleeps = pair_sleeps([r for r in evs if r["event_type"] == "sleep"], now)
    sleep_min = night_sleep = 0.0
    longest = 0.0
    n_sleeps = 0
    for s in sleeps:
        m = _overlap_min(s["start"], s["end"], a, b_eff)
        if m <= 0:
            continue
        sleep_min += m
        night_sleep += _overlap_min(s["start"], s["end"], max(na, a), min(nb, b_eff))
        if a <= s["start"] < b_eff:
            n_sleeps += 1
            longest = max(longest, (s["end"] - s["start"]).total_seconds() / 60)

    poops = [r for r in evs if r["event_type"] == "diaper"
             and r.get("event_subtype") in ("poop", "both") and r["_t"] < b_eff]
    last_poop_h = round((b_eff - poops[-1]["_t"]).total_seconds() / 3600, 1) if poops else None

    pumps = [r for r in inwin if r["event_type"] == "pump"]
    return {
        "has_data": bool(inwin) or sleep_min > 0,
        "feed_sessions": len(sess),
        "feed_rows": n("feed"),
        "feed_min": round(sum(s["minutes"] for s in sess)),
        "L_min": round(sum(s["L_min"] for s in sess)),
        "R_min": round(sum(s["R_min"] for s in sess)),
        "bottle_ml": round(sum(s["ml"] for s in sess)),
        "night_feed_sessions": sum(1 for s in sess if na <= s["start"] < nb),
        "avg_feed_gap_min": round(sum(gaps) / len(gaps)) if gaps else None,
        "longest_feed_gap_min": round(max(gaps)) if gaps else None,
        "sleep_min": round(sleep_min),
        "night_sleep_min": round(night_sleep),
        "day_sleep_min": round(sleep_min - night_sleep),
        "longest_sleep_min": round(longest),
        "sleeps": n_sleeps,
        "diapers": n("diaper"),
        "diaper_pee": n("diaper", "pee"),
        "diaper_poop": n("diaper", "poop"),
        "diaper_both": n("diaper", "both"),
        "hours_since_poop": last_poop_h,
        "pumps": len(pumps),
        "pump_ml": round(sum(_ml(r) for r in pumps)),
        "baths": n("bath"),
        "tummy": n("tummy_time"),
        "medicines": n("medicine"),
    }
