"""AI daily summaries (SDD-003): build a DE-IDENTIFIED digest of the day, run it
through the configured LLM provider, and store/publish a warm recap.

Privacy is enforced here: `build_digest` emits ONLY aggregate numbers and labels
(counts, sleep, trends, last temp/weight) — never a note, special note, name, or
any free text. `build_prompt` appends that digest to the (editable) instruction,
so the provider never receives identifiable data regardless of the prompt.
"""
from __future__ import annotations

import datetime as dt
import logging
from zoneinfo import ZoneInfo

from . import analytics, display, i18n, llm
from .timefmt import clock

log = logging.getLogger("baby.summary")


class CapReached(Exception):
    """The local 2/day cap is already used up for today."""


def _parse(iso: str) -> dt.datetime:
    d = dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d


def _fmt(n) -> str:
    if n is None:
        return "?"
    return str(int(n)) if float(n) == int(n) else str(round(float(n), 2))




def _hm(mins) -> str:
    return f"{int(mins) // 60}h{int(mins) % 60}m"


def _day(cfg, now: dt.datetime) -> str:
    return now.astimezone(ZoneInfo(cfg.timezone)).strftime("%Y-%m-%d")


def _local_time(cfg, now: dt.datetime) -> str:
    return clock(now.astimezone(ZoneInfo(cfg.timezone)),
                 getattr(cfg, "time_format", "12h"))


DAY_START_HOUR = 6        # the tracker day (Stats tab, cry log): 06:00 -> 06:00
BASELINE_DAYS = 7
SUPERVISOR_CORE = "http://supervisor/core/api"


def _day_window(cfg, now: dt.datetime, complete: bool):
    """(day_date, start, end, complete) of the digest day.

    `complete` (the auto run): the last FINISHED 06->06 day. Otherwise the
    current day so far (06:00 -> now)."""
    tz = ZoneInfo(cfg.timezone)
    local = now.astimezone(tz)
    cur = local.date() - dt.timedelta(days=1 if local.hour < DAY_START_HOUR else 0)
    day = cur - dt.timedelta(days=1) if complete else cur
    a, b = analytics.day_bounds(day, tz, DAY_START_HOUR)
    return day, a, b, b <= now


async def _cry_stats(cfg, complete: bool) -> dict | None:
    """Crying from the HA cry-log sensor (Frigate audio), or None.

    Auto run: the `previous` (finished) day; manual run: today so far. Never
    raises: a missing token/entity or an HA error just drops the line."""
    entity = (getattr(cfg, "cry_log_entity", "") or "").strip()
    token = getattr(cfg, "supervisor_token", None)
    if not entity or not token:
        return None
    try:
        import httpx
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{SUPERVISOR_CORE}/states/{entity}",
                            headers={"Authorization": f"Bearer {token}"})
            r.raise_for_status()
            attrs = r.json().get("attributes") or {}
        if complete:
            eps, total = attrs.get("previous"), attrs.get("previous_total_min")
        else:
            eps, total = attrs.get("episodes"), attrs.get("total_min")
        if eps is None:
            return None
        n = len(eps) if isinstance(eps, list) else int(eps)
        return {"episodes": n, "minutes": round(float(total or 0), 1)}
    except Exception as e:  # never let HA break the summary
        log.info("cry stats unavailable: %s", e)
        return None


async def build_digest(db, cfg, now: dt.datetime | None = None,
                       complete: bool = False) -> dict:
    """De-identified aggregate digest for the LLM (SDD-011). Numbers only, no free text.

    Covers one tracker day (06:00 -> 06:00): the last finished one for the auto
    run (`complete`), else today so far. Feeds are counted as SESSIONS (rows
    <=30 min apart = one feed), with a 7-day baseline before it."""
    now = now or dt.datetime.now(dt.timezone.utc)
    day, a, b, done = _day_window(cfg, now, complete)
    rows = await db.events_of_types(analytics.DIGEST_TYPES)
    k = analytics.window_kpis(rows, a, b, now, cfg.timezone)

    base_days = []
    for i in range(1, BASELINE_DAYS + 1):
        ba, bb = analytics.day_bounds(day - dt.timedelta(days=i), ZoneInfo(cfg.timezone), DAY_START_HOUR)
        bk = analytics.window_kpis(rows, ba, bb, now, cfg.timezone)
        if bk["has_data"]:
            base_days.append(bk)
    baseline = None
    if base_days:
        baseline = {key: round(sum(x[key] for x in base_days) / len(base_days), 1)
                    for key in ("feed_sessions", "feed_min", "sleep_min", "longest_sleep_min",
                                "night_sleep_min", "diapers", "diaper_poop", "diaper_both")}
        baseline["days"] = len(base_days)

    # last temperature (+ fever)
    last_temp = None
    for r in await db.recent(500):
        if r.get("event_type") == "temperature" and r.get("value") is not None:
            v, u = r["value"], (r.get("value_unit") or "")
            c = (v - 32) * 5 / 9 if "F" in u else v
            last_temp = {"value": v, "unit": u, "fever": c >= cfg.fever_threshold_c}
            break

    # latest growth metric + delta
    growth = {}
    for m in ("weight", "length", "head_circumference"):
        series = await db.metric_series(m, 5)
        if series:
            last = series[-1]
            delta = round(last["value"] - series[-2]["value"], 2) if len(series) >= 2 else None
            growth[m] = {"value": last["value"], "unit": last.get("value_unit"), "delta": delta}

    is_sleeping = False
    latest_sleep = await db.latest_of_type("sleep")
    if latest_sleep and not done:
        is_sleeping = latest_sleep.get("event_subtype") == "start"

    return {
        "period": {"day": day.strftime("%a %d.%m."), "complete": done,
                   "from": "06:00", "to": "06:00" if done else _local_time(cfg, now)},
        "day": k,
        "baseline": baseline,
        "is_sleeping": is_sleeping,
        "crying": await _cry_stats(cfg, complete),
        "last_temp": last_temp,
        "growth": growth,
    }


def render_digest(d: dict) -> str:
    k, p, bl = d["day"], d["period"], d.get("baseline")
    # A metric never logged in the baseline days has no meaningful average.
    def vs(key):
        if not bl or not bl.get(key):
            return ""
        v = bl[key]
        # Same units as the value it sits next to: sleep in h/m, minutes whole.
        shown = _hm(round(v)) if key.endswith("sleep_min") else \
            str(round(v)) if key.endswith("_min") else _fmt(v)
        return f" (7-day avg {shown})"
    lines = [f"Period: {p['day']} {p['from']} to {p['to']}"
             + (" (complete day)" if p["complete"] else " (day so far)")]

    feed = f"Feeding sessions: {k['feed_sessions']}{vs('feed_sessions')}"
    if k["feed_rows"] != k["feed_sessions"]:
        feed += f", from {k['feed_rows']} logged feeds (left/right and top-ups within 30 min count as one)"
    lines.append(feed)
    detail = []
    if k["feed_min"]:
        detail.append(f"{k['feed_min']} min feeding{vs('feed_min')}")
    if k["L_min"] or k["R_min"]:
        detail.append(f"left {k['L_min']} min, right {k['R_min']} min")
    if k["bottle_ml"]:
        detail.append(f"bottle {k['bottle_ml']} ml")
    if k["night_feed_sessions"]:
        detail.append(f"{k['night_feed_sessions']} sessions at night (22-06)")
    if detail:
        lines.append("Feeding detail: " + ", ".join(detail))
    if k["avg_feed_gap_min"] is not None:
        lines.append(f"Gap between feeding sessions: average {_hm(k['avg_feed_gap_min'])}, "
                     f"longest {_hm(k['longest_feed_gap_min'])}")

    lines.append(f"Sleep: {_hm(k['sleep_min'])} total{vs('sleep_min')}"
                 + (" (currently sleeping)" if d.get("is_sleeping") else ""))
    if k["sleeps"]:
        lines.append(f"Sleep detail: {k['sleeps']} sleep{'s' if k['sleeps'] != 1 else ''} started, longest {_hm(k['longest_sleep_min'])}"
                     f"{vs('longest_sleep_min')}, night (22-06) {_hm(k['night_sleep_min'])}, "
                     f"day {_hm(k['day_sleep_min'])}")

    lines.append(f"Diapers: {k['diapers']}{vs('diapers')} (pee {k['diaper_pee']}, "
                 f"poop {k['diaper_poop']}, both {k['diaper_both']})")
    if k["hours_since_poop"] is not None:
        lines.append(f"Hours from last poop to the end of the period: {_fmt(k['hours_since_poop'])}")
    if d.get("crying"):
        c = d["crying"]
        lines.append(f"Crying detected by the room microphone: {c['episodes']} episodes, "
                     f"{_fmt(c['minutes'])} min total")
    lines.append(f"Pumps {k['pumps']}" + (f" ({k['pump_ml']} ml)" if k["pump_ml"] else "")
                 + f", baths {k['baths']}, tummy time {k['tummy']}, medicines {k['medicines']}")
    if d.get("last_temp"):
        t = d["last_temp"]
        lines.append(f"Last temperature: {_fmt(t['value'])} {t['unit']}"
                     + (" (FEVER)" if t["fever"] else ""))
    labels = {"weight": "Weight", "length": "Length", "head_circumference": "Head"}
    for key, g in (d.get("growth") or {}).items():
        delta = f" (change {'+' if (g['delta'] or 0) >= 0 else ''}{_fmt(g['delta'])} {g['unit']})" \
            if g["delta"] is not None else ""
        lines.append(f"{labels[key]}: {_fmt(g['value'])} {g['unit']}{delta}")
    if bl:
        lines.append(f"(7-day averages are per full day over the {bl['days']} days before"
                     + (")" if p["complete"] else "; this period is only part of a day)"))
    return "\n".join(lines)


def build_prompt(cfg, digest: dict) -> str:
    """The instruction, the (optional) output-language line, then the digest.

    The language line is APPENDED, never substituted, so the configured prompt
    body survives untouched — including its "do not use em-dashes" instruction,
    which measurably changes the output. English appends nothing at all, so a
    default install sends a byte-identical prompt to the pre-i18n releases.
    """
    prompt = cfg.summary_prompt
    lang = display.device_lang(cfg)
    if lang != "en":
        prompt = f"{prompt}\nRespond in {i18n.english_name(lang)}."
    return f"{prompt}\n\nRecent activity:\n{render_digest(digest)}"


async def generate(db, cfg, mqtt=None, install_token: str | None = None,
                   source: str = "manual", now: dt.datetime | None = None) -> dict | None:
    """Run one summary. Returns the stored row, or None when disabled.

    Raises `CapReached` when the local daily cap is used up, or `llm.CapError` /
    `llm.ProviderError` on provider issues (the caller maps these to responses).
    """
    if not cfg.summary_enabled:
        return None
    now = now or dt.datetime.now(dt.timezone.utc)
    day = _day(cfg, now)
    if await db.count_summaries_today(day) >= cfg.summary_daily_cap:
        raise CapReached(day)
    digest = await build_digest(db, cfg, now, complete=(source == "auto"))
    text = (await llm.generate(cfg, build_prompt(cfg, digest), install_token)) or ""
    text = text.strip() or "No summary available."
    row = await db.insert_summary(text, cfg.summary_provider, source, day)
    if mqtt is not None:
        await mqtt.publish_summary(text, _local_time(cfg, now), source)
    log.info("summary[%s] via %s: %s", source, cfg.summary_provider, text[:80])
    return row
