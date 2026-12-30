"""Pause / continue of a running feed (SDD-012)."""
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app import analytics, ingest
from app.config import Config
from app.db import Database
from app.main import create_app

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 30, 18, 0, tzinfo=UTC)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MQTT_ENABLED", "0")
    cfg = Config.load()
    cfg.timezone = "Europe/Helsinki"
    with TestClient(create_app(cfg)) as c:
        yield c


def _iso(minutes_ago, now=None):
    return ((now or dt.datetime.now(UTC)) - dt.timedelta(minutes=minutes_ago)).isoformat()


def _start(client, ago=20, sub="breast", **kw):
    body = {"event_type": "feed", "event_subtype": sub, "running": True, "logged_at": _iso(ago), **kw}
    if sub == "breast":
        body.setdefault("side", "L")
    return client.post("/api/event", json=body).json()["event"]


def _running(client):
    return client.get("/api/feed/last").json()["running"]


def _row(start_ago, now=NOW, **kw):
    return {"id": 1, "event_type": "feed", "event_subtype": "breast", "side": "L",
            "logged_at": _iso(start_ago, now), **kw}


# --- API ---------------------------------------------------------------------

@pytest.mark.parametrize("sub", ["breast", "bottle"])
def test_pause_and_resume_add_up(client, sub):
    i = _start(client, sub=sub)["id"]
    ev = client.post(f"/api/event/{i}/pause").json()["event"]
    assert ev["paused_at"] and ev["running"] == 1 and ev["duration_min"] is None
    assert _running(client)[0]["paused_at"] == ev["paused_at"]      # the other phone sees it
    for expect in (4, 10):       # two pauses: 4 min, then 6 min more
        client.patch(f"/api/event/{i}", json={"paused_at": _iso(4 if expect == 4 else 6)})
        ev = client.post(f"/api/event/{i}/resume").json()["event"]
        assert ev["paused_at"] is None and ev["pause_min"] == pytest.approx(expect, abs=0.05)
    assert _running(client)[0]["pause_min"] == pytest.approx(10, abs=0.05)


def test_double_taps_are_harmless(client):
    i = _start(client)["id"]
    first = client.post(f"/api/event/{i}/pause").json()["event"]["paused_at"]
    assert client.post(f"/api/event/{i}/pause").json()["event"]["paused_at"] == first
    client.post(f"/api/event/{i}/resume")
    before = client.post(f"/api/event/{i}/resume")
    assert before.status_code == 200 and before.json()["event"]["paused_at"] is None


def test_only_a_running_feed_can_be_paused(client):
    done = client.post("/api/event", json={"event_type": "feed", "event_subtype": "breast",
                                           "side": "L", "duration_min": 10}).json()["event"]
    old = _start(client, ago=200)
    diaper = client.post("/api/event", json={"event_type": "diaper", "event_subtype": "pee"}).json()["event"]
    for ev in (done, old, diaper):
        assert client.post(f"/api/event/{ev['id']}/pause").status_code == 409
    assert client.post("/api/event/99999/pause").status_code == 404


def test_finish_while_paused_then_undo(client):
    i = _start(client, pause_min=3)["id"]
    paused = client.post(f"/api/event/{i}/pause").json()["event"]["paused_at"]
    ev = client.patch(f"/api/event/{i}", json={"duration_min": 12}).json()["event"]
    assert (ev["duration_min"], ev["pause_min"], ev["paused_at"], ev["running"]) == (12, 3, None, None)
    # Undo restores the running, paused feed.
    client.patch(f"/api/event/{i}", json={"duration_min": None, "running": True, "pause_min": 3,
                                          "paused_at": paused})
    r = _running(client)[0]
    assert r["paused_at"] == paused and r["pause_min"] == 3


def test_journal_entry_and_bad_input(client):
    i = _start(client)["id"]
    client.patch(f"/api/event/{i}", json={"duration_min": 14, "pause_min": 6})
    e = next(x for x in client.get("/api/log").json()["entries"] if x["id"] == i)
    assert e["duration_min"] == 14 and e["pause_min"] == 6
    assert client.patch(f"/api/event/{i}", json={"paused_at": "nope"}).status_code == 400
    assert client.patch(f"/api/event/{i}", json={"pause_min": -5}).json()["event"]["pause_min"] is None


def test_pause_never_lands_on_other_events(client):
    ev = client.post("/api/event", json={"event_type": "pump", "event_subtype": "left", "duration_min": 10,
                                         "pause_min": 5, "paused_at": _iso(1)}).json()["event"]
    assert ev["pause_min"] is None and ev["paused_at"] is None


def test_norm_pause():
    assert ingest.norm_pause(None) is None and ingest.norm_pause(0) is None
    assert ingest.norm_pause("x") is None and ingest.norm_pause(6.128) == 6.13


# --- length, end and statistics -------------------------------------------------

def test_span_of_a_finished_feed_includes_the_pause():
    r = _row(60, duration_min=14, pause_min=6)
    t = analytics._parse(r["logged_at"])
    end, is_open, active = analytics.feed_span(r, t, NOW)
    assert (end - t).total_seconds() / 60 == 20 and active == 14 and not is_open


def test_span_running_paused_and_forgotten():
    def span(ago, **kw):
        r = _row(ago, running=1, **kw)
        t = analytics._parse(r["logged_at"])
        end, is_open, active = analytics.feed_span(r, t, NOW)
        return (None if end is None else (end - t).total_seconds() / 60), is_open, active
    assert span(20, pause_min=5) == (20, True, 15)
    assert span(20, pause_min=5, paused_at=_iso(8, NOW)) == (12, True, 7)
    # Forgotten: over 3 h old. Paused ones keep what was fed before the pause.
    assert span(300) == (None, False, 0)
    assert span(300, paused_at=_iso(290, NOW)) == (10, False, 10)
    assert analytics.last_feeds([_row(300, running=1, paused_at=_iso(290, NOW))], NOW)["running"] == []


def test_stats_count_active_minutes_but_draw_the_whole_feed():
    out = analytics.build([_row(60, duration_min=14, pause_min=6)], "Europe/Helsinki", "day",
                          dt.date(2026, 12, 30), 6, NOW)
    k, it = out["days"][0]["kpi"], out["intervals"][0]
    assert k["feed_min"] == 14 and k["L_min"] == 14 and k["untagged_feeds"] == 0
    assert it["end_ms"] - it["start_ms"] == 20 * 60000 and it["active_min"] == 14


def test_sessions_use_the_real_end_and_active_minutes():
    # Ends 20 min after its start; the next row, 28 min later, is the same feeding.
    rows = [_row(100, duration_min=14, pause_min=6), _row(52, duration_min=5)]
    s = analytics.feed_sessions(rows, NOW)
    assert len(s) == 1 and s[0]["minutes"] == 19


# --- storage ----------------------------------------------------------------------

def test_old_database_gains_the_columns_and_backup_keeps_them(tmp_path):
    import asyncio
    import sqlite3
    p = str(tmp_path / "old.db")
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE baby_events (id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL, "
              "event_subtype TEXT, note TEXT, logged_at TEXT NOT NULL, value REAL, value_unit TEXT, "
              "reminder_id INTEGER, side TEXT, duration_min REAL, running INTEGER)")
    c.execute("INSERT INTO baby_events (event_type, event_subtype, logged_at, side, duration_min) "
              "VALUES ('feed','breast','2026-12-01T10:00:00+00:00','L',12)")
    c.commit(); c.close()

    async def go():
        db = Database(p, "Europe/Helsinki")
        await db.init()
        await db.init()          # a second start changes nothing
        old = (await db.recent())[0]
        await db.insert_event("feed", "breast", side="R", duration_min=9, pause_min=2.5,
                              logged_at="2026-12-02T10:00:00+00:00")
        dump = await db.export_all()
        new = Database(str(tmp_path / "new.db"), "Europe/Helsinki")
        await new.init()
        await new.import_all(dump["tables"], schema=dump["schema"])
        # A backup from before pauses has no such keys.
        for r in dump["tables"]["baby_events"]:
            r.pop("pause_min"); r.pop("paused_at")
        restored = await new.recent()
        await new.import_all(dump["tables"], schema=dump["schema"])
        return old, restored, await new.recent()
    old, restored, legacy = asyncio.run(go())
    assert old["duration_min"] == 12 and old["pause_min"] is None and old["paused_at"] is None
    assert [r["pause_min"] for r in restored] == [2.5, None]
    assert [r["pause_min"] for r in legacy] == [None, None]
