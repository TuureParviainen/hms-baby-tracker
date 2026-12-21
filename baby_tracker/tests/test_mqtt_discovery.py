"""SDD-009: the Last Poop sensor and the `type` attribute on the timestamp sensors.

HA builds its feed / diaper / no-poop reminders on these discovery configs, so
the entity ids (unique_ids) must stay stable and the attribute template must
render the subtype that was logged last.
"""
import asyncio
import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient

from app.config import Config
from app.mqtt import STATE_TOPIC, MqttBridge


class _FakeClient:
    def __init__(self):
        self.published = []

    async def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, qos, retain))


def _sensor_configs():
    bridge = MqttBridge(Config())
    fake = _FakeClient()
    bridge._client = fake
    asyncio.run(bridge._publish_discovery())
    out = {}
    for topic, payload, _qos, retain in fake.published:
        if topic.startswith("homeassistant/sensor/baby_tracker/"):
            assert retain is True
            out[topic.split("/")[3]] = json.loads(payload)
    return out


def _render(template, state):
    """Render an HA-style template (value_json) with plain Jinja + tojson.
    jinja2 is a dev-only dependency (HA itself renders these in production)."""
    jinja2 = pytest.importorskip("jinja2")
    env = jinja2.Environment()
    env.filters["tojson"] = lambda v: json.dumps(v)
    return env.from_string(template).render(value_json=state)


def test_last_poop_sensor_is_a_timestamp_on_baby_state():
    cfg = _sensor_configs()["last_poop"]
    assert cfg["unique_id"] == "baby_last_poop"
    assert cfg["name"] == "Last Poop"
    assert cfg["device_class"] == "timestamp"
    assert cfg["state_topic"] == STATE_TOPIC == "baby/state"
    at = "2026-12-19T04:52:10+00:00"
    assert _render(cfg["value_template"], {"last_poop_at": at}) == at
    assert _render(cfg["value_template"], {"last_poop_at": None}) == ""


def test_type_attribute_on_feed_diaper_poop():
    cfgs = _sensor_configs()
    state = {"last_feed_type": "bottle", "last_diaper_type": "pee", "last_poop_type": "both"}
    expect = {"last_feed": "bottle", "last_diaper": "pee", "last_poop": "both"}
    for oid, typ in expect.items():
        cfg = cfgs[oid]
        assert cfg["json_attributes_topic"] == STATE_TOPIC
        assert json.loads(_render(cfg["json_attributes_template"], state)) == {"type": typ}
    # never logged -> null, still valid JSON
    assert json.loads(_render(cfgs["last_poop"]["json_attributes_template"], {})) == {"type": None}


def test_existing_sensor_unique_ids_unchanged():
    ids = {c["unique_id"] for c in _sensor_configs().values()}
    for oid in ("last_feed", "last_diaper", "last_sleep", "feeds_today", "diapers_today",
                "sleep_today", "contractions_today", "get_ready", "supplies_low"):
        assert f"baby_{oid}" in ids
    # sensors without a subtype carry no attribute config
    assert "json_attributes_template" not in _sensor_configs()["feeds_today"]


def test_state_includes_last_poop_and_falls_back_past_the_200_row_window(tmp_path, monkeypatch):
    """The retained baby/state carries last_poop_*; a poop older than the
    200-row stats window is still found (not reported as "never")."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MQTT_ENABLED", "0")
    from app import main

    published = []

    async def capture(self, stats):
        published.append(stats)

    monkeypatch.setattr(MqttBridge, "publish_state", capture)
    cfg = Config.load()
    cfg.timezone = "Europe/Helsinki"
    now = dt.datetime.now(dt.timezone.utc)
    old_poop = (now - dt.timedelta(days=3)).isoformat()
    with TestClient(main.create_app(cfg)) as c:
        c.post("/api/event", json={"event_type": "diaper", "event_subtype": "poop",
                                   "logged_at": old_poop})
        # push the poop out of the 200 most recent rows
        for i in range(201):
            c.post("/api/event", json={"event_type": "diaper", "event_subtype": "pee",
                                       "logged_at": (now - dt.timedelta(minutes=i)).isoformat()})
    last = published[-1]
    assert last["last_poop_type"] == "poop"
    assert dt.datetime.fromisoformat(last["last_poop_at"]) == dt.datetime.fromisoformat(old_poop)
    assert last["last_diaper_type"] == "pee"
