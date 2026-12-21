"""Feed sheet + analytics: side/duration fields, live vs backfill, note parser,
backup reminder-id remap, MQTT kill switch, sleep pairing and day buckets."""
import asyncio
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app import analytics, feedparse
from app.config import Config
from app.db import Database
from app.mqtt import MqttBridge

UTC = dt.timezone.utc


# --- note parser -----------------------------------------------------------

@pytest.mark.parametrize("note,side,minutes,flag", [
    ("L, 13mins", "L", 13, None),
    ("R,30mins", "R", 30, None),
    ("L, 15m", "L", 15, None),
    ("R, 5mins", "R", 5, None),
    ("L", "L", None, None),
    ("L13m", "L", 13, None),
    ("l, 13 min", "L", 13, None),
    ("Left 10", "L", 10, None),
    ("R. 5m", "R", 5, None),
    ("13 min L", "L", 13, None),
    ("V 12 min", "L", 12, None),
    ("o, 8min", "R", 8, None),
    ("20 min", None, 20, None),
    # real notes from production
    ("L, 28min+ 15min", "L", 43, None),
    ("R, 15mins + 8 mins + 10mins", "R", 33, None),
    ("L, 45mins+20mins", "L", 65, None),
    ("R, 20mibs", "R", 20, None),
    ("15 min, left breast", "L", 15, None),
    ("Right , 6 mins,start time", "R", 6, None),
    ("L, 20MINS", "L", 20, None),
    ("30min, R", "R", 30, None),
    ("R, start time", "R", None, None),
])
def test_parse_note_matches(note, side, minutes, flag):
    p = feedparse.parse_note(note)
    assert p == {"side": side, "duration_min": float(minutes) if minutes else None, "flag": flag}


@pytest.mark.parametrize("note", ["Really fussy", "latched well", "", None, "ok", "rash", "60ml", "120 ml"])
def test_parse_note_ignores_prose(note):
    assert feedparse.parse_note(note) is None


def test_parse_note_flags_ambiguous():
    assert feedparse.parse_note("L 10 R 5")["flag"]
    assert feedparse.parse_note("L 120 min")["flag"]


def test_candidates_only_fill_missing_and_skip_flagged():
    rows = [
        {"id": 1, "event_type": "feed", "event_subtype": "breast", "note": "L, 13mins",
         "logged_at": "x", "side": None, "duration_min": None},
        {"id": 2, "event_type": "feed", "event_subtype": "breast", "note": "R 5m",
         "logged_at": "x", "side": "L", "duration_min": 5.0},          # already tagged
        {"id": 3, "event_type": "feed", "event_subtype": "breast", "note": "L 10 R 5",
         "logged_at": "x", "side": None, "duration_min": None},        # ambiguous
        {"id": 4, "event_type": "feed", "event_subtype": "bottle", "note": "L 10",
         "logged_at": "x", "side": None, "duration_min": None},        # not breast
        {"id": 5, "event_type": "pump", "event_subtype": "left", "note": "15 min",
         "logged_at": "x", "side": None, "duration_min": None},
    ]
    c = {x["id"]: x for x in feedparse.candidates(rows)}
    assert c[1]["fill"] == {"side": "L", "duration_min": 13.0}
    assert 2 not in c and 4 not in c
    assert c[3]["fill"] == {} and c[3]["flag"]
    assert c[5]["fill"] == {"duration_min": 15.0}


# --- REST: fields, live, stop, backfill -------------------------------------

@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MQTT_ENABLED", "0")
    from app.main import create_app
    cfg = Config.load()
    cfg.timezone = "Europe/Helsinki"
    with TestClient(create_app(cfg)) as c:
        yield c


def _iso(d):
    return d.astimezone(UTC).isoformat()


def test_post_breast_with_side_and_duration(client):
    start = dt.datetime.now(UTC) - dt.timedelta(minutes=15)
    r = client.post("/api/event", json={"event_type": "feed", "event_subtype": "breast",
                                        "side": "left", "duration_min": 15,
                                        "logged_at": _iso(start), "live": True}).json()
    ev = r["event"]
    assert ev["side"] == "L" and ev["duration_min"] == 15.0
    last = client.get("/api/feed/last").json()
    assert last["breast"]["side"] == "L" and last["running"] == []


def test_pump_side_mirrors_subtype_and_ml(client):
    ev = client.post("/api/event", json={"event_type": "pump", "side": "R", "duration_min": 12,
                                         "value": 80, "value_unit": "ml"}).json()["event"]
    assert ev["event_subtype"] == "right" and ev["side"] == "R"
    row = client.patch(f"/api/event/{ev['id']}", json={"side": "L"}).json()["event"]
    assert row["event_subtype"] == "left" and row["side"] == "L"
    assert client.get("/api/feed/last").json()["pump"]["ml"] == 80


def test_duration_clamped(client):
    ev = client.post("/api/event", json={"event_type": "feed", "event_subtype": "breast",
                                         "side": "R", "duration_min": -4}).json()["event"]
    assert ev["duration_min"] == 0.0


def test_running_feed_then_stop(client):
    ev = client.post("/api/event", json={"event_type": "feed", "event_subtype": "breast",
                                         "side": "R", "running": True}).json()["event"]
    # a side without minutes is NOT running unless started with "Start now"
    client.post("/api/event", json={"event_type": "feed", "event_subtype": "breast", "side": "L"})
    running = client.get("/api/feed/last").json()["running"]
    assert [r["id"] for r in running] == [ev["id"]]
    client.patch(f"/api/event/{ev['id']}", json={"duration_min": 11})
    assert client.get("/api/feed/last").json()["running"] == []


def test_live_flag_arms_feed_reminder_backfill_does_not(client, monkeypatch):
    from app import scheduler
    armed = []
    monkeypatch.setattr(scheduler.Reminders, "arm_feed", lambda self, sub, anchor=None: armed.append(sub))
    old = dt.datetime.now(UTC) - dt.timedelta(hours=8)
    client.post("/api/event", json={"event_type": "feed", "event_subtype": "breast", "side": "L",
                                    "duration_min": 10, "logged_at": _iso(old), "live": True})
    assert armed == []          # too old to be live, even when asked
    recent = dt.datetime.now(UTC) - dt.timedelta(minutes=20)
    client.post("/api/event", json={"event_type": "feed", "event_subtype": "breast", "side": "L",
                                    "duration_min": 10, "logged_at": _iso(recent), "live": False})
    assert armed == []          # a plain backfill never arms
    client.post("/api/event", json={"event_type": "feed", "event_subtype": "breast", "side": "L",
                                    "duration_min": 10, "logged_at": _iso(recent), "live": True})
    assert armed == ["breast"]


def test_backfill_notes_preview_then_apply(client):
    t = _iso(dt.datetime.now(UTC) - dt.timedelta(days=2))
    eid = client.post("/api/event", json={"event_type": "feed", "event_subtype": "breast",
                                          "note": "R,30mins", "logged_at": t}).json()["event"]["id"]
    prev = client.post("/api/backfill/notes").json()
    assert prev["applied"] == 0 and prev["fillable"] == 1
    done = client.post("/api/backfill/notes?apply=true").json()
    assert done["applied"] == 1
    again = client.post("/api/backfill/notes").json()
    assert again["fillable"] == 0          # nothing left to fill
    last = client.get("/api/feed/last").json()["breast"]
    assert last["id"] == eid and last["side"] == "R" and last["duration_min"] == 30.0


def test_stats_endpoint_shapes(client):
    for view, n in (("day", 1), ("week", 7), ("month", 30)):
        s = client.get(f"/api/stats?view={view}").json()
        assert len(s["days"]) == n and s["tz"] == "Europe/Helsinki"
    assert client.get("/api/stats?date=nope").status_code == 400


# --- backup: reminder ids survive a restore ---------------------------------

def test_export_import_remaps_reminder_ids(tmp_path):
    src, dst = Database(str(tmp_path / "a.db")), Database(str(tmp_path / "b.db"))

    async def run():
        await src.init()
        await dst.init()
        r1 = await src.insert_reminder({"title": "A", "interval_min": 60})
        r2 = await src.insert_reminder({"title": "B", "interval_min": 60})
        await src.delete_reminder(r1["id"])                 # leaves a gap in the ids
        await src.insert_event("medicine", None, "dose", "2026-11-01T10:00:00+00:00",
                               reminder_id=r2["id"], side=None)
        await src.insert_event("feed", "breast", None, "2026-11-01T11:00:00+00:00",
                               side="L", duration_min=12)
        data = await src.export_all()
        assert data["schema"] == 2
        await dst.import_all(data["tables"], schema=data["schema"])
        rems = await dst.list_reminders()
        assert [r["title"] for r in rems] == ["B"]
        evs = {e["event_type"]: e for e in await dst.recent(10)}
        assert evs["medicine"]["reminder_id"] == rems[0]["id"]
        assert evs["feed"]["side"] == "L" and evs["feed"]["duration_min"] == 12

    asyncio.run(run())


def test_import_schema1_backup_still_works(tmp_path):
    db = Database(str(tmp_path / "c.db"))

    async def run():
        await db.init()
        legacy = {"baby_events": [{"event_type": "feed", "event_subtype": "breast",
                                   "note": "L", "logged_at": "2026-11-01T10:00:00+00:00",
                                   "value": None, "value_unit": None, "reminder_id": None}]}
        counts = await db.import_all(legacy)
        assert counts["baby_events"] == 1
        assert (await db.recent(1))[0]["side"] is None

    asyncio.run(run())


# --- MQTT kill switch -------------------------------------------------------

def test_mqtt_enabled_false_wins_over_host():
    cfg = Config()
    cfg.mqtt_host = "core-mosquitto"
    cfg.mqtt_enabled = False
    assert MqttBridge(cfg).enabled is False
    cfg.mqtt_enabled = True
    assert MqttBridge(cfg).enabled is True


# --- analytics --------------------------------------------------------------

def _ev(i, et, sub, t, **kw):
    return {"id": i, "event_type": et, "event_subtype": sub, "logged_at": t.isoformat(),
            "note": None, "value": kw.get("value"), "value_unit": kw.get("unit"),
            "side": kw.get("side"), "duration_min": kw.get("dur")}


HEL = analytics.ZoneInfo("Europe/Helsinki")


def _h(y, m, d, hh, mm=0):
    return dt.datetime(y, m, d, hh, mm, tzinfo=HEL)


def test_pair_sleeps_double_start_orphan_end_open():
    now = _h(2026, 11, 2, 12).astimezone(UTC)
    rows = [{"event_subtype": s, "_t": t.astimezone(UTC)} for s, t in [
        ("end", _h(2026, 11, 1, 1)),        # orphan end: dropped
        ("start", _h(2026, 11, 1, 2)),
        ("start", _h(2026, 11, 1, 5)),      # missed end: closes the first at 05:00
        ("end", _h(2026, 11, 1, 7)),
        ("start", _h(2026, 11, 2, 11)),     # still sleeping
    ]]
    s = analytics.pair_sleeps(rows, now)
    assert [(x["start"].astimezone(HEL).hour, x["end"].astimezone(HEL).hour) for x in s] == \
        [(2, 5), (5, 7), (11, 12)]
    assert s[0]["guessed_end"] and s[-1]["open"]


def test_day_bucket_with_sleep_crossing_boundary_and_feeds():
    rows = [
        _ev(1, "sleep", "start", _h(2026, 11, 1, 22)),
        _ev(2, "sleep", "end", _h(2026, 11, 2, 7)),          # crosses the 06:00 edge
        _ev(3, "feed", "breast", _h(2026, 11, 2, 7, 30), side="L", dur=15),
        _ev(4, "feed", "breast", _h(2026, 11, 2, 10), side="R", dur=10),
        _ev(5, "feed", "breast", _h(2026, 11, 2, 13)),        # untagged one-tap
        _ev(6, "feed", "bottle", _h(2026, 11, 2, 16), value=120, unit="ml"),
        _ev(7, "pump", "left", _h(2026, 11, 2, 18), dur=12, value=60, unit="ml"),
        _ev(8, "diaper", "pee", _h(2026, 11, 2, 9)),
    ]
    now = _h(2026, 11, 5, 12)
    out = analytics.build(rows, "Europe/Helsinki", "day", dt.date(2026, 11, 2), 6, now)
    k = out["days"][0]["kpi"]
    assert k["feeds"] == 4 and k["breast_feeds"] == 3 and k["untagged_feeds"] == 1
    assert k["feed_min"] == 25 and k["L_min"] == 15 and k["R_min"] == 10
    assert k["sleep_min"] == 60            # only 06:00-07:00 falls in this day
    assert k["bottle_ml"] == 120 and k["pumps"] == 1 and k["pump_ml"] == 60
    assert k["pump_min"] == 12 and k["diapers"] == 1
    assert k["longest_feed_gap_min"] == 180
    prev = analytics.build(rows, "Europe/Helsinki", "day", dt.date(2026, 11, 1), 6, now)
    assert prev["days"][0]["kpi"]["sleep_min"] == 480            # 22:00-06:00
    assert prev["days"][0]["kpi"]["longest_sleep_min"] == 540    # whole 9 h stretch
    assert any(p["untagged"] for p in out["points"])


def test_dst_day_is_25_hours():
    # Finland leaves DST on 2026-10-25 at 04:00 local -> that day is 25 h long.
    out = analytics.build([], "Europe/Helsinki", "day", dt.date(2026, 10, 25), 0,
                          _h(2026, 11, 1, 0))
    d = out["days"][0]
    assert (d["end_ms"] - d["start_ms"]) == 25 * 3600 * 1000


def test_week_marks_partial_and_empty_days():
    now = _h(2026, 11, 4, 12)
    rows = [_ev(1, "feed", "breast", _h(2026, 11, 3, 9), side="L", dur=10)]
    out = analytics.build(rows, "Europe/Helsinki", "week", dt.date(2026, 11, 4), 6, now)
    assert [d["has_data"] for d in out["days"]] == [False] * 5 + [True, False]
    assert out["days"][-1]["partial"] and not out["days"][-2]["partial"]
    assert out["avg_days"] == 1 and out["avg"]["feed_min"] == 10


def test_stats_custom_range(client):
    s = client.get("/api/stats?start=2026-11-20&end=2026-11-01").json()   # either order
    assert s["view"] == "custom" and s["n_days"] == 20
    assert s["days"][0]["date"] == "2026-11-01" and s["days"][-1]["date"] == "2026-11-20"
    big = client.get("/api/stats?start=2026-01-01&end=2026-11-20").json()
    assert big["n_days"] == 92 and big["days"][-1]["date"] == "2026-11-20"


@pytest.mark.parametrize("note,side,minutes", [("R 60ml", "R", None), ("L 120ml", "L", None),
                                               ("R, 80 ml", "R", None)])
def test_ml_is_not_minutes(note, side, minutes):
    p = feedparse.parse_note(note)
    assert p["side"] == side and p["duration_min"] is None


def test_init_normalises_offsets_to_utc(tmp_path):
    db = Database(str(tmp_path / "o.db"))

    async def run():
        await db.init()
        await db.insert_event("feed", "breast", None, "2026-11-01T12:00:00+03:00")
        await db.init()   # migration pass on restart
        assert (await db.recent(1))[0]["logged_at"] == "2026-11-01T09:00:00+00:00"

    asyncio.run(run())


def test_timed_bottle_counts_as_fed_time_not_untagged():
    rows = [_ev(1, "feed", "bottle", _h(2026, 11, 2, 9), dur=20, value=120, unit="ml"),
            _ev(2, "feed", "bottle", _h(2026, 11, 2, 12), value=90, unit="ml")]   # no length: a point
    out = analytics.build(rows, "Europe/Helsinki", "day", dt.date(2026, 11, 2), 6, _h(2026, 11, 5, 0))
    k = out["days"][0]["kpi"]
    assert k["bottle_feeds"] == 2 and k["bottle_ml"] == 210
    assert k["feed_min"] == 20 and k["untagged_feeds"] == 0
    assert [i["sub"] for i in out["intervals"]] == ["bottle"]


# --- bottle "Start now" (running bottle) -------------------------------------

def test_running_bottle_then_stop_with_ml(client):
    ev = client.post("/api/event", json={"event_type": "feed", "event_subtype": "bottle",
                                         "running": True}).json()["event"]
    assert ev["running"] == 1 and ev["side"] is None and ev["duration_min"] is None
    running = client.get("/api/feed/last").json()["running"]
    assert [(r["id"], r["kind"], r["side"]) for r in running] == [(ev["id"], "bottle", None)]
    row = client.patch(f"/api/event/{ev['id']}", json={"duration_min": 12, "value": 90,
                                                       "value_unit": "ml"}).json()["event"]
    assert row["duration_min"] == 12.0 and row["value"] == 90 and row["value_unit"] == "ml"
    assert not row["running"]
    last = client.get("/api/feed/last").json()
    assert last["running"] == [] and last["bottle"]["ml"] == 90


def test_running_breast_and_bottle_are_both_listed_with_kind(client):
    b = client.post("/api/event", json={"event_type": "feed", "event_subtype": "breast",
                                        "side": "L", "running": True}).json()["event"]
    o = client.post("/api/event", json={"event_type": "feed", "event_subtype": "bottle",
                                        "running": True}).json()["event"]
    kinds = {r["id"]: (r["kind"], r["side"]) for r in client.get("/api/feed/last").json()["running"]}
    assert kinds == {b["id"]: ("breast", "L"), o["id"]: ("bottle", None)}


def test_running_flag_dropped_for_timed_bottle_and_other_types(client):
    timed = client.post("/api/event", json={"event_type": "feed", "event_subtype": "bottle",
                                            "duration_min": 10, "running": True}).json()["event"]
    solid = client.post("/api/event", json={"event_type": "feed", "event_subtype": "solid",
                                            "running": True}).json()["event"]
    bare_breast = client.post("/api/event", json={"event_type": "feed", "event_subtype": "breast",
                                                  "running": True}).json()["event"]   # no side
    assert not timed["running"] and not solid["running"] and not bare_breast["running"]
    assert client.get("/api/feed/last").json()["running"] == []


def test_last_feeds_running_bottle_expires_after_open_max():
    now = _h(2026, 11, 2, 12)
    fresh = dict(_ev(1, "feed", "bottle", now - dt.timedelta(minutes=20)), running=1)
    stale = dict(_ev(2, "feed", "bottle", now - analytics.OPEN_FEED_MAX - dt.timedelta(minutes=1)),
                 running=1)
    timed = dict(_ev(3, "feed", "bottle", now - dt.timedelta(minutes=5), dur=10), running=1)
    out = analytics.last_feeds([fresh, stale, timed], now)
    assert [(r["id"], r["kind"]) for r in out["running"]] == [(1, "bottle")]


def test_running_bottle_is_drawn_open_on_the_day_clock():
    now = _h(2026, 11, 2, 12)
    rows = [dict(_ev(1, "feed", "bottle", now - dt.timedelta(minutes=15)), running=1)]
    out = analytics.build(rows, "Europe/Helsinki", "day", dt.date(2026, 11, 2), 6, now)
    iv = [i for i in out["intervals"] if i["sub"] == "bottle"]
    assert len(iv) == 1 and iv[0]["open"] is True


def test_mqtt_kill_switch_env(monkeypatch):
    monkeypatch.delenv("MQTT_ENABLED", raising=False)
    assert Config.load().mqtt_enabled is True
    monkeypatch.setenv("MQTT_ENABLED", "0")
    assert Config.load().mqtt_enabled is False
