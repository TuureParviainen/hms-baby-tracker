"""SDD-010: a feed, diaper or bath logged while a sleep is open ends that sleep
`auto_end_sleep_min` (default 5) minutes before the event."""
import asyncio
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app import analytics, ingest
from app.config import Config
from app.db import Database

UTC = dt.timezone.utc
S = dt.datetime(2026, 12, 22, 0, 0, tzinfo=UTC)   # sleep start


def _iso(d):
    return d.astimezone(UTC).isoformat()


def _cfg(**kw):
    cfg = Config(timezone="Europe/Helsinki", time_format="24h")
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


def _run(tmp_path, steps, cfg=None):
    """Log (type, subtype, time, extra) steps through create_event; return (rows, results)."""
    cfg = cfg or _cfg()
    db = Database(str(tmp_path / "baby.sqlite"), cfg.timezone)

    async def go():
        await db.init()
        out = []
        for etype, sub, when, *extra in steps:
            kw = extra[0] if extra else {}
            out.append(await ingest.create_event(db, cfg, etype, sub, logged_at=_iso(when), **kw))
        return await db.recent(100), out

    return asyncio.run(go())


def _sleep_rows(rows):
    return sorted((r for r in rows if r["event_type"] == "sleep"), key=lambda r: r["logged_at"])


@pytest.mark.parametrize("etype,sub", [("diaper", "pee"), ("diaper", "both"),
                                       ("feed", "breast"), ("feed", "bottle"),
                                       ("feed", "solid"), ("bath", None)])
def test_trigger_ends_sleep_five_minutes_before(tmp_path, etype, sub):
    t = S + dt.timedelta(hours=3)
    rows, res = _run(tmp_path, [("sleep", "start", S), (etype, sub, t)])
    ended = res[1]["sleep_ended"]
    assert ended is not None
    assert ingest._parse(ended["logged_at"]) == t - dt.timedelta(minutes=5)
    assert ended["note"] == f"auto: ended by {etype}"
    sl = _sleep_rows(rows)
    assert [r["event_subtype"] for r in sl] == ["start", "end"]


def test_pump_does_not_end_sleep(tmp_path):
    rows, res = _run(tmp_path, [("sleep", "start", S),
                                ("pump", "left", S + dt.timedelta(hours=1))])
    assert res[1]["sleep_ended"] is None
    assert len(_sleep_rows(rows)) == 1


def test_no_open_sleep_does_nothing(tmp_path):
    rows, res = _run(tmp_path, [("sleep", "start", S),
                                ("sleep", "end", S + dt.timedelta(hours=1)),
                                ("diaper", "pee", S + dt.timedelta(hours=2))])
    assert res[2]["sleep_ended"] is None
    assert len(_sleep_rows(rows)) == 2


def test_nothing_without_any_sleep(tmp_path):
    _, res = _run(tmp_path, [("diaper", "pee", S)])
    assert res[0]["sleep_ended"] is None


def test_short_sleep_ends_at_the_event(tmp_path):
    t = S + dt.timedelta(minutes=3)
    _, res = _run(tmp_path, [("sleep", "start", S), ("diaper", "pee", t)])
    assert ingest._parse(res[1]["sleep_ended"]["logged_at"]) == t


def test_backfill_before_sleep_start_does_nothing(tmp_path):
    rows, res = _run(tmp_path, [("sleep", "start", S),
                                ("feed", "bottle", S - dt.timedelta(minutes=20))])
    assert res[1]["sleep_ended"] is None
    assert len(_sleep_rows(rows)) == 1


def test_backfill_after_sleep_start_ends_it(tmp_path):
    t = S + dt.timedelta(hours=2)
    _, res = _run(tmp_path, [("sleep", "start", S), ("diaper", "poop", t)])
    assert ingest._parse(res[1]["sleep_ended"]["logged_at"]) == t - dt.timedelta(minutes=5)


def test_option_zero_turns_it_off(tmp_path):
    rows, res = _run(tmp_path, [("sleep", "start", S),
                                ("diaper", "pee", S + dt.timedelta(hours=2))],
                     cfg=_cfg(auto_end_sleep_min=0))
    assert res[1]["sleep_ended"] is None
    assert len(_sleep_rows(rows)) == 1


def test_custom_minutes(tmp_path):
    t = S + dt.timedelta(hours=2)
    _, res = _run(tmp_path, [("sleep", "start", S), ("bath", None, t)],
                  cfg=_cfg(auto_end_sleep_min=10))
    assert ingest._parse(res[1]["sleep_ended"]["logged_at"]) == t - dt.timedelta(minutes=10)


def test_running_feed_start_ends_sleep(tmp_path):
    t = S + dt.timedelta(hours=4)
    _, res = _run(tmp_path, [("sleep", "start", S),
                             ("feed", "bottle", t, {"running": True})])
    assert res[1]["running"] == 1
    assert ingest._parse(res[1]["sleep_ended"]["logged_at"]) == t - dt.timedelta(minutes=5)


def test_second_event_after_auto_end_does_nothing(tmp_path):
    rows, res = _run(tmp_path, [("sleep", "start", S),
                                ("diaper", "pee", S + dt.timedelta(hours=2)),
                                ("feed", "breast", S + dt.timedelta(hours=2, minutes=2))])
    assert res[2]["sleep_ended"] is None
    assert len(_sleep_rows(rows)) == 2


def test_next_sleep_toggle_starts_a_new_sleep(tmp_path):
    """After an auto end, a plain sleep press (no subtype) must toggle to START."""
    rows, res = _run(tmp_path, [("sleep", "start", S),
                                ("diaper", "pee", S + dt.timedelta(hours=2)),
                                ("sleep", None, S + dt.timedelta(hours=3))])
    assert res[2]["event_subtype"] == "start"


def test_pair_sleeps_uses_the_auto_end(tmp_path):
    t = S + dt.timedelta(hours=3)
    rows, _ = _run(tmp_path, [("sleep", "start", S), ("diaper", "pee", t)])
    sl = [{**r, "_t": ingest._parse(r["logged_at"])} for r in _sleep_rows(rows)]
    pairs = analytics.pair_sleeps(sl, now=t + dt.timedelta(hours=5))
    assert len(pairs) == 1
    assert pairs[0]["end"] == t - dt.timedelta(minutes=5)
    assert pairs[0]["guessed_end"] is False


# --- REST: response carries sleep_ended; undo = two deletes -----------------

@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MQTT_ENABLED", "0")
    from app.main import create_app
    cfg = Config.load()
    cfg.timezone = "Europe/Helsinki"
    with TestClient(create_app(cfg)) as c:
        yield c


def test_api_response_and_undo(client):
    now = dt.datetime.now(UTC)
    client.post("/api/event", json={"event_type": "sleep", "event_subtype": "start",
                                    "logged_at": _iso(now - dt.timedelta(hours=2))})
    r = client.post("/api/event", json={"event_type": "diaper", "event_subtype": "pee"}).json()
    se = r["event"]["sleep_ended"]
    assert se and se["event_type"] == "sleep" and se["event_subtype"] == "end"
    # the feed sheet's undo deletes both rows
    assert client.delete(f"/api/event/{r['event']['id']}").json()["ok"]
    assert client.delete(f"/api/event/{se['id']}").json()["ok"]
    state = client.get("/api/log").json()
    assert state["stats"]["is_sleeping"] is True


def test_config_option_parsing(monkeypatch, tmp_path):
    import json
    opts = tmp_path / "options.json"
    opts.write_text(json.dumps({"auto_end_sleep_min": 99, "cry_log_entity": " sensor.x "}))
    monkeypatch.setattr("app.config.OPTIONS_PATH", opts)
    cfg = Config.load()
    assert cfg.auto_end_sleep_min == 60          # clamped
    assert cfg.cry_log_entity == "sensor.x"
