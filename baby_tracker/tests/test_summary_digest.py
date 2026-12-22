"""SDD-011: the AI summary digest counts feeding SESSIONS, covers the 06->06
tracker day, adds sleep/diaper/feed detail, a 7-day baseline and crying."""
import asyncio
import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from app import analytics, summary
from app.config import Config
from app.db import Database

UTC = dt.timezone.utc
TZ = "Europe/Helsinki"
HEL = ZoneInfo(TZ)


def L(day, h, m=0):
    """Helsinki wall-clock on 2026-12-<day> -> aware datetime."""
    return dt.datetime(2026, 12, day, h, m, tzinfo=HEL)


def _feed(t, sub="breast", side=None, dur=None, ml=None, running=False, rid=0):
    return {"id": rid, "event_type": "feed", "event_subtype": sub, "side": side,
            "duration_min": dur, "value": ml, "value_unit": "ml" if ml else None,
            "running": 1 if running else None, "logged_at": t.astimezone(UTC).isoformat()}


def _ev(t, etype, sub=None):
    return {"id": 0, "event_type": etype, "event_subtype": sub,
            "logged_at": t.astimezone(UTC).isoformat()}


NOW = L(22, 9).astimezone(UTC)


# --- feed sessions -------------------------------------------------------------

def test_left_then_right_is_one_session():
    s = analytics.feed_sessions([_feed(L(21, 10), side="L", dur=12),
                                 _feed(L(21, 10, 22), side="R", dur=10)], NOW)
    assert len(s) == 1
    assert s[0]["rows"] == 2 and round(s[0]["minutes"]) == 22
    assert round(s[0]["L_min"]) == 12 and round(s[0]["R_min"]) == 10


def test_feeds_45_min_apart_are_two_sessions():
    s = analytics.feed_sessions([_feed(L(21, 10), side="L", dur=10),
                                 _feed(L(21, 10, 55), side="R", dur=10)], NOW)
    assert len(s) == 2


def test_gap_counts_from_the_end_of_the_previous_feed():
    # 40 min feed, next starts 25 min after it ENDS (65 min after its start)
    s = analytics.feed_sessions([_feed(L(21, 10), side="L", dur=40),
                                 _feed(L(21, 11, 5), side="R", dur=10)], NOW)
    assert len(s) == 1


def test_breast_plus_bottle_top_up_is_one_session_with_ml():
    s = analytics.feed_sessions([_feed(L(21, 10), side="L", dur=15),
                                 _feed(L(21, 10, 20), sub="bottle", ml=60)], NOW)
    assert len(s) == 1
    assert s[0]["ml"] == 60 and s[0]["kinds"] == ["breast", "bottle"]


def test_running_feed_runs_to_now():
    now = L(21, 10, 15).astimezone(UTC)
    s = analytics.feed_sessions([_feed(L(21, 10), side="L", running=True)], now)
    assert round(s[0]["minutes"]) == 15


# --- one tracker day -----------------------------------------------------------

def _day_rows():
    return [
        # session 1 at 07:00 (L+R), session 2 at 10:00 (breast + bottle top-up)
        _feed(L(21, 7), side="L", dur=10), _feed(L(21, 7, 15), side="R", dur=8),
        _feed(L(21, 10), side="L", dur=12), _feed(L(21, 10, 20), sub="bottle", ml=50),
        # night session at 23:00, plus one at 03:00 (still the 21st's day)
        _feed(L(21, 23), side="R", dur=15), _feed(L(22, 3), side="L", dur=10),
        # 06:30 on the 22nd belongs to the NEXT day
        _feed(L(22, 6, 30), side="R", dur=10),
        # sleep 12:00-14:00 (day) and 22:30-05:00 (night)
        _ev(L(21, 12), "sleep", "start"), _ev(L(21, 14), "sleep", "end"),
        _ev(L(21, 22, 30), "sleep", "start"), _ev(L(22, 5), "sleep", "end"),
        _ev(L(21, 8), "diaper", "pee"), _ev(L(21, 11), "diaper", "both"),
        _ev(L(21, 20), "diaper", "poop"),
        _ev(L(21, 18), "bath"), _ev(L(21, 9), "pump", "left"),
    ]


def test_window_kpis_for_a_complete_day():
    a, b = analytics.day_bounds(dt.date(2026, 12, 21), HEL, 6)
    k = analytics.window_kpis(_day_rows(), a, b, NOW, TZ)
    assert k["feed_sessions"] == 4 and k["feed_rows"] == 6
    assert k["night_feed_sessions"] == 2          # 23:00 and 03:00
    assert k["feed_min"] == 10 + 8 + 12 + 15 + 10
    assert k["bottle_ml"] == 50
    assert k["avg_feed_gap_min"] == round((180 + 780 + 240) / 3)
    assert k["longest_feed_gap_min"] == 780
    assert k["sleep_min"] == 120 + 390
    assert k["night_sleep_min"] == 390 and k["day_sleep_min"] == 120
    assert k["longest_sleep_min"] == 390 and k["sleeps"] == 2
    assert (k["diapers"], k["diaper_pee"], k["diaper_poop"], k["diaper_both"]) == (3, 1, 1, 1)
    assert k["hours_since_poop"] == 10.0          # 20:00 -> 06:00
    assert k["baths"] == 1 and k["pumps"] == 1


def test_session_crossing_the_day_start_is_not_split():
    # 05:50 L + 06:05 R = one session that started on the PREVIOUS day
    rows = [_feed(L(21, 5, 50), side="L", dur=10), _feed(L(21, 6, 5), side="R", dur=10)]
    a, b = analytics.day_bounds(dt.date(2026, 12, 21), HEL, 6)
    assert analytics.window_kpis(rows, a, b, NOW, TZ)["feed_sessions"] == 0
    a0, b0 = analytics.day_bounds(dt.date(2026, 12, 20), HEL, 6)
    assert analytics.window_kpis(rows, a0, b0, NOW, TZ)["feed_sessions"] == 1


# --- digest: window choice, baseline, crying, privacy ----------------------------

class FakeDB:
    def __init__(self, rows):
        self.rows = rows

    async def events_of_types(self, types):
        return [r for r in self.rows if r["event_type"] in types]

    async def recent(self, limit=200):
        return []

    async def metric_series(self, m, limit=5):
        return []

    async def latest_of_type(self, t):
        rs = sorted((r for r in self.rows if r["event_type"] == t), key=lambda r: r["logged_at"])
        return rs[-1] if rs else None


def _cfg(**kw):
    cfg = Config(timezone=TZ, time_format="24h")
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


def test_auto_run_summarises_the_finished_day():
    d = asyncio.run(summary.build_digest(FakeDB(_day_rows()), _cfg(), NOW, complete=True))
    assert d["period"]["complete"] is True and d["period"]["day"] == "Mon 21.12."
    assert d["day"]["feed_sessions"] == 4


def test_manual_run_summarises_today_so_far():
    d = asyncio.run(summary.build_digest(FakeDB(_day_rows()), _cfg(), NOW, complete=False))
    assert d["period"]["complete"] is False and d["period"]["to"] == "09:00"
    assert d["day"]["feed_sessions"] == 1          # the 06:30 feed


def test_before_six_the_current_day_is_still_yesterday():
    now = L(22, 5).astimezone(UTC)
    d = asyncio.run(summary.build_digest(FakeDB(_day_rows()), _cfg(), now, complete=False))
    assert d["period"]["day"] == "Mon 21.12."


def test_baseline_averages_previous_days():
    rows = []
    for day, n in ((14, 8), (15, 6)):             # 8 and 6 sessions, 2 h apart
        rows += [_feed(L(day, 7) + dt.timedelta(hours=2 * i), side="L", dur=10) for i in range(n)]
    rows += _day_rows()
    d = asyncio.run(summary.build_digest(FakeDB(rows), _cfg(), NOW, complete=True))
    assert d["baseline"]["days"] == 2 and d["baseline"]["feed_sessions"] == 7.0
    text = summary.render_digest(d)
    assert "Feeding sessions: 4 (7-day avg 7)" in text
    assert "from 6 logged feeds" in text


def test_cry_line(monkeypatch):
    async def fake(cfg, complete):
        assert complete is True
        return {"episodes": 4, "minutes": 8.4}
    monkeypatch.setattr(summary, "_cry_stats", fake)
    d = asyncio.run(summary.build_digest(FakeDB(_day_rows()), _cfg(), NOW, complete=True))
    assert "Crying detected by the room microphone: 4 episodes, 8.4 min total" in summary.render_digest(d)


@pytest.mark.parametrize("complete,attrs,expected", [
    (True, {"previous": [{"start": "10:24", "sec": 35}] * 4, "previous_total_min": 8.4},
     {"episodes": 4, "minutes": 8.4}),
    (False, {"episodes": [{"start": "01:00", "sec": 60}], "total_min": 1.0},
     {"episodes": 1, "minutes": 1.0}),
])
def test_cry_stats_reads_the_ha_sensor(monkeypatch, complete, attrs, expected):
    import httpx

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"state": "1", "attributes": attrs}

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            assert url.endswith("/states/sensor.baby_cry_log_tonight")
            return Resp()

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    cfg = _cfg(cry_log_entity="sensor.baby_cry_log_tonight", supervisor_token="t")
    assert asyncio.run(summary._cry_stats(cfg, complete)) == expected


def test_cry_stats_off_or_failing_is_none(monkeypatch):
    import httpx
    assert asyncio.run(summary._cry_stats(_cfg(), True)) is None          # no entity
    assert asyncio.run(summary._cry_stats(
        _cfg(cry_log_entity="sensor.x", supervisor_token=None), True)) is None

    class Boom:
        def __init__(self, *a, **k):
            raise httpx.ConnectError("down")
    monkeypatch.setattr(httpx, "AsyncClient", Boom)
    assert asyncio.run(summary._cry_stats(
        _cfg(cry_log_entity="sensor.x", supervisor_token="t"), True)) is None


def test_digest_contains_no_note_text():
    rows = _day_rows()
    for r in rows:
        r["note"] = "SECRETNAME at grandma's"
    d = asyncio.run(summary.build_digest(FakeDB(rows), _cfg(), NOW, complete=True))
    prompt = summary.build_prompt(_cfg(), d)
    assert "SECRETNAME" not in prompt and "grandma" not in prompt


def test_digest_endpoint_is_a_dry_run(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import llm
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MQTT_ENABLED", "0")

    async def boom(*a, **k):
        raise AssertionError("the dry run must not call the LLM")
    monkeypatch.setattr(llm, "generate", boom)
    from app.main import create_app
    cfg = Config.load()
    cfg.timezone = TZ
    with TestClient(create_app(cfg)) as c:
        c.post("/api/event", json={"event_type": "diaper", "event_subtype": "pee"})
        r = c.get("/api/summary/digest?complete=false").json()
        assert r["digest"]["day"]["diapers"] == 1
        assert r["text"].startswith("Period: ")
        assert c.get("/api/summary").json()["used_today"] == 0
