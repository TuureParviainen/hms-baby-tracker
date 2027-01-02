"""Crying in the Stats tab (SDD-013): storage, spells, gaps, hour profile."""
import asyncio
import datetime as dt

from app import analytics, cry
from app.db import Database

TZ = "Europe/Helsinki"     # UTC+2 in December
NOW = dt.datetime(2026, 12, 24, 12, 0, tzinfo=dt.timezone.utc)


def at(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    return dt.datetime(2026, 12, day, h, m, tzinfo=dt.timezone(dt.timedelta(hours=2))).isoformat()


def rows(*items):
    return cry.clean([{"at": a, "sec": s, "kind": k} for a, s, k in items])


def payload(rs, view="week", now=NOW):
    out = analytics.build([], TZ, view, dt.date(2026, 12, 24), 6, now)
    return cry.attach(out, rs, now)


def test_clean_drops_bad_rows_and_stores_utc():
    got = cry.clean([{"at": at(22, "18:00"), "sec": 61.4}, {"at": "nope", "sec": 5}, {"sec": 5}, None,
                     {"at": at(22, "18:00"), "sec": 0}, {"at": at(22, "18:00"), "sec": 9, "kind": "x"}])
    assert got == [{"start_at": "2026-12-22T16:00:00+00:00", "sec": 61, "kind": "cry"}]
    assert cry.clean("x") == [] and cry.clean(None) == []


def test_no_data_is_hidden():
    out = payload([])
    assert out["has_cry"] is False and out["cry"] == [] and out["cry_gaps"] == []
    assert "cry_min" not in out["days"][0]["kpi"]


def test_close_cries_are_one_spell():
    out = payload(rows((at(22, "18:00"), 60, "cry"), (at(22, "18:09"), 120, "cry"), (at(22, "18:30"), 60, "cry")))
    assert [(s["n"], s["cry_min"]) for s in out["cry"]] == [(2, 3.0), (1, 1.0)]


def test_night_cry_belongs_to_the_day_before():
    out = payload(rows((at(22, "07:00"), 60, "cry"), (at(23, "05:00"), 120, "cry")))
    k = {d["date"]: d["kpi"] for d in out["days"]}
    assert (k["2026-12-22"]["cry_min"], k["2026-12-22"]["cries"]) == (3.0, 2)
    assert (k["2026-12-23"]["cry_min"], k["2026-12-23"]["cries"]) == (0, 0)   # heard, quiet
    assert k["2026-12-21"]["cry_min"] is None                                 # before the detector


def test_gap_is_unknown_not_quiet():
    out = payload(rows((at(21, "06:00"), 60, "cry"), (at(22, "06:00"), 86400, "gap"), (at(23, "08:00"), 60, "cry")))
    k = {d["date"]: d["kpi"] for d in out["days"]}
    assert k["2026-12-22"]["cry_min"] is None and k["2026-12-23"]["cries"] == 1
    assert out["cry_days"] == 2 and out["avg"]["cry_min"] == 1.0   # 21st and 23rd


def test_hour_profile_divides_by_hours_heard():
    # 18-19 was heard on the 21st and 23rd; the 22nd is a gap, the 24th is not there yet.
    out = payload(rows((at(21, "06:00"), 60, "cry"), (at(21, "18:10"), 600, "cry"), (at(22, "06:00"), 86400, "gap")))
    assert out["cry_hours"][12] == 5.0
    assert out["cry_hours"][13] == 0


def test_store_is_idempotent_and_survives_old_backup(tmp_path):
    async def run():
        db = Database(tmp_path / "b.db", TZ)
        await db.init()
        rs = rows((at(22, "18:00"), 60, "cry"), (at(22, "19:00"), 60, "gap"))
        assert await db.add_cries(rs) == 2
        assert await db.add_cries(rs) == 0
        dump = await db.export_all()
        old = {k: v for k, v in dump["tables"].items() if k != "baby_cry"}
        await db.import_all(old, schema=2)
        assert len(await db.cries()) == 2
        await db.import_all(dump["tables"], schema=2)
        assert await db.cries() == rs
    asyncio.run(run())


def test_sync_reads_sensor_and_never_raises(tmp_path, monkeypatch):
    import httpx

    class Cfg:
        cry_log_entity, supervisor_token = "sensor.x", "t"
    attrs = {"previous": [{"at": at(22, "18:00"), "sec": 60, "start": "18:00"}],
             "episodes": [{"at": at(23, "18:00"), "sec": 30}, {"start": "19:00", "sec": 30}]}
    real = httpx.AsyncClient

    async def run():
        db = Database(tmp_path / "b.db", TZ)
        await db.init()
        for status, want in ((500, 0), (200, 2), (200, 0)):
            tr = httpx.MockTransport(lambda r: httpx.Response(status, json={"attributes": attrs}))
            monkeypatch.setattr(httpx, "AsyncClient", lambda **k: real(transport=tr))
            assert await cry.sync(db, Cfg) == want
    asyncio.run(run())
