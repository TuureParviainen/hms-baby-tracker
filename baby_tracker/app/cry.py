"""Crying heard by the camera (Frigate audio), for the Stats tab (SDD-013).

Home Assistant keeps the cry log sensor (`cry_log_entity`) for about a day, so the
app copies every episode into its own table `baby_cry`. Rows are kind "cry", or kind
"gap" for a stretch when the detector could not hear: a gap is unknown, not quiet.
"""
from __future__ import annotations

import datetime as dt
import logging
from zoneinfo import ZoneInfo

from .analytics import _ms, _overlap_min, _parse, day_bounds

log = logging.getLogger("baby.cry")
SUPERVISOR_CORE = "http://supervisor/core/api"
SYNC_MINUTES = 5
# Cries closer together than this are drawn as one spell: single cries last about a
# minute, which is under a pixel on a 24 h axis.
SPELL_GAP = dt.timedelta(minutes=10)
MAX_SEC = 7 * 24 * 3600


def clean(items) -> list[dict]:
    """Valid rows {start_at (UTC ISO, whole seconds), sec, kind}; bad ones are dropped."""
    out = []
    for e in items if isinstance(items, list) else []:
        try:
            start = _parse(e["at"]).replace(microsecond=0)
            sec = int(round(float(e["sec"])))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        kind = e.get("kind") or "cry"
        if 0 < sec <= MAX_SEC and kind in ("cry", "gap"):
            out.append({"start_at": start.isoformat(), "sec": sec, "kind": kind})
    return out


async def sync(db, cfg) -> int:
    """Copy new episodes from the HA sensor. Never raises; returns rows added."""
    entity = (getattr(cfg, "cry_log_entity", "") or "").strip()
    token = getattr(cfg, "supervisor_token", None)
    if not entity or not token:
        return 0
    try:
        import httpx
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{SUPERVISOR_CORE}/states/{entity}",
                            headers={"Authorization": f"Bearer {token}"})
            r.raise_for_status()
            attrs = r.json().get("attributes") or {}
        rows = clean((attrs.get("previous") or []) + (attrs.get("episodes") or []))
        return await db.add_cries(rows) if rows else 0
    except Exception as e:  # HA restarting must not break the app
        log.info("cry sync skipped: %s", e)
        return 0


def _spans(rows, kind):
    out = []
    for r in rows:
        if r["kind"] == kind:
            a = _parse(r["start_at"])
            out.append((a, a + dt.timedelta(seconds=r["sec"])))
    return sorted(out)


def _minus(a, b, cuts):
    """[a, b) without the `cuts` (sorted spans)."""
    out = []
    for x, y in cuts:
        if y <= a or x >= b:
            continue
        if x > a:
            out.append((a, x))
        a = max(a, y)
    if a < b:
        out.append((a, b))
    return out


def attach(out: dict, rows: list[dict], now: dt.datetime | None = None) -> dict:
    """Add crying to an analytics.build() payload.

    has_cry: any cry data at all. cry: spells to draw. cry_gaps: stretches without a
    working detector. cry_hours: 24 average minutes per hour slot from start_hour
    (None = never heard). kpi.cry_min / kpi.cries: None on a day with no coverage."""
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    cries, gaps = _spans(rows, "cry"), _spans(rows, "gap")
    out["has_cry"] = bool(cries)
    out["cry"], out["cry_gaps"], out["cry_hours"] = [], [], []
    if not cries:
        return out
    tz, h0 = ZoneInfo(out["tz"]), out["start_hour"]
    first = min(cries[0][0], gaps[0][1] if gaps else cries[0][0])
    days = [(d, *day_bounds(dt.date.fromisoformat(d["date"]), tz, h0)) for d in out["days"]]
    win_a, win_b = days[0][1], days[-1][2]

    spells = []
    for a, b in cries:
        if b <= win_a or a >= win_b:
            continue
        sec = (b - a).total_seconds()
        if spells and a - spells[-1]["b"] <= SPELL_GAP:
            s = spells[-1]
            s["b"], s["n"], s["sec"] = max(s["b"], b), s["n"] + 1, s["sec"] + sec
        else:
            spells.append({"a": a, "b": b, "n": 1, "sec": sec})
    out["cry"] = [{"type": "cry", "start_ms": _ms(s["a"]), "end_ms": _ms(s["b"]),
                   "n": s["n"], "cry_min": round(s["sec"] / 60, 1)} for s in spells]
    off = ([(win_a, first)] if first > win_a else []) + gaps
    out["cry_gaps"] = [{"start_ms": _ms(max(a, win_a)), "end_ms": _ms(min(b, win_b, now))}
                       for a, b in off if b > win_a and a < min(win_b, now)]

    heard, cried = [0.0] * 24, [0.0] * 24
    for d, a, b in days:
        live = _minus(max(a, first), min(b, now), gaps)
        k = d["kpi"]
        if not live:
            k["cry_min"] = k["cries"] = None
            continue
        k["cry_min"] = round(sum(_overlap_min(x, y, a, b) for x, y in cries), 1)
        k["cries"] = sum(1 for x, _ in cries if a <= x < b)
        # Slots are local clock hours, so they line up with the chart on DST days too.
        t = a
        while t < b:
            e = min(b, t + dt.timedelta(hours=1))
            i = (t.astimezone(tz).hour - h0) % 24
            heard[i] += sum(_overlap_min(x, y, t, e) for x, y in live)
            cried[i] += sum(_overlap_min(x, y, t, e) for x, y in cries)
            t = e
    out["cry_hours"] = [round(60 * c / h, 2) if h >= 1 else None for c, h in zip(cried, heard)]
    # Averages use finished days with full coverage only.
    full = [d for d, a, b in days if b <= now and a >= first
            and not any(x < b and y > a for x, y in gaps)]
    if full:
        for key in ("cry_min", "cries"):
            out["avg"][key] = round(sum(d["kpi"][key] for d in full) / len(full), 1)
    out["cry_days"] = len(full)
    return out
