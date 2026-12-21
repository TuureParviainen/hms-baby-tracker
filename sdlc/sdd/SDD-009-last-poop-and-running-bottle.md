# SDD-009: Last Poop sensor, `type` attributes, and a running bottle

Status: IMPLEMENTED and verified in production (fork build 2026.5.4-t7, 2026-12-21)
Baseline: fork test-instance 2026.5.4-t5 (tags `pre-reminders-2026-12-21-*`)

## 1. Problem

Three newborn reminders are wanted in Home Assistant: **feed** due 3 h after the
last feed, **diaper** check 3 h after the last diaper, and **no poop in 24 h**.
The first two can be built on the existing `Last Feed` / `Last Diaper` timestamp
sensors. The third can't: nothing exposes when the last *dirty* diaper was, and
`Last Diaper` is reset by every pee. An alert also has to say *what* was logged
last (breast or bottle, pee or both), which the sensors don't carry.

Separately, a bottle could only be logged after the fact. A breast feed has had
**▶ Start now** (a running feed you stop later) since the feed sheet landed; a
bottle did not, so a bottle in progress didn't show as the last feed until it
was over.

## 2. Non-goals

- **No new alerts in the add-on.** Thresholds, repeats and delivery live in HA
  automations, where they can change without a release and survive add-on
  restarts (the add-on's own APScheduler timers are in-memory).
- **No medical logic.** "24 h" is the parent's threshold, set in HA.
- No schema change. `running` and `value`/`value_unit` already exist.

## 3. Design

### 3.1 Last poop
`stats.last_poop(rows)` returns `(logged_at, subtype)` of the newest diaper whose
subtype is `poop` or `both`, chosen by timestamp (any row order). `compute()`
adds `last_poop_at` / `last_poop_type` to the stats, so they ride on the retained
`baby/state` JSON.

`state_stats()` computes from the newest **200** rows (~a week). A poop older
than that would read as "never" exactly when the alert matters most, so when the
window has none, it falls back to every diaper (`events_of_types(("diaper",))`).

### 3.2 Discovery
New timestamp sensor `Last Poop` (`unique_id: baby_last_poop`, entity
`sensor.baby_tracker_last_poop`). `Last Feed`, `Last Diaper` and `Last Poop`
gain `json_attributes_topic: baby/state` and a template that yields
`{"type": <subtype or null>}`. Existing unique_ids are unchanged, so existing
entities keep their ids.

### 3.3 Running bottle
- `ingest`: `running` is accepted for a feed with no length that is a breast with
  a side **or a bottle**. Everything else still drops the flag.
- `analytics.last_feeds()`: `running` lists breast and bottle rows; each slim row
  carries `kind` (the subtype). The day clock draws a running bottle as open.
- `web/feed.js`: Start now shows on the Bottle sheet (no side needed; ml optional
  at start). Each kind has its own tile chip ("⏱ L 07:32" / "⏱ 07:32"). Tapping a
  running bottle opens the stop sheet with no sides and the ml stepper (amount is
  normally known at the end; pre-filled from the usual amount). Stopping is the
  existing PATCH with `duration_min` (+ `value` ml), which clears `running`.
- i18n: `feed.startedToastBottle`, `feed.runningSinceBottle` in all catalogs.

## 4. Surface

| Where | Change |
|---|---|
| `baby/state` | + `last_poop_at`, `last_poop_type` |
| MQTT discovery | + `sensor/baby_tracker/last_poop`; `type` attribute on last_feed / last_diaper / last_poop |
| `GET /api/feed/last` | `running` may contain bottles; every row has `kind` |
| `POST /api/event` | `running: true` now valid for `feed/bottle` |
| Web UI | Bottle sheet: ▶ Start now; bottle tile chip; bottle stop sheet |

## 5. Tests

`tests/test_stats.py` (last poop: none / pee+change only / newer pee skipped /
newest of poop+both / older than today / row order), `tests/test_mqtt_discovery.py`
(sensor config, `type` attribute renders, unique_ids stable, state carries
last_poop and falls back past the 200-row window), `tests/test_feed_sheet.py`
(running bottle start → stop with ml; breast + bottle both listed with kind;
flag dropped for timed bottle / solid / side-less breast; open-max expiry; day
clock draws a running bottle; MQTT kill switch env). Template rendering uses
jinja2 when installed (dev-only), skipped otherwise.

Result on 2026-12-21: **263 passed** (baseline 247 + 16 new).

## 6. Verification (developer checklist)

- [x] `pytest -q` green on `feat/feed-dialog-stats` and `test-instance`.
- [x] Local: `scratch/seed.py scratch/devdata`, run uvicorn (`MQTT_ENABLED=0`), phone-width
      window. Bottle → ▶ Start now → bottle tile chip ticks, Breast has none, journal says
      "running". Tap the chip → "Finish feed", "Bottle running since …", no sides, ml shown.
      Finish → "Bottle feed · N min · X ml", chip gone. Start again → Undo removes it.
      Breast Start-now still shows "⏱ L …" on the Breast tile only. No console errors.
- [x] In HA after updating: `sensor.baby_tracker_last_poop` exists, and its time + `type`
      attribute match the newest poop/both in the journal; `last_feed` / `last_diaper`
      carry `type` too.
- [x] Log a test "both" diaper → `last_poop` and `last_diaper` update within seconds;
      delete it → both roll back.
- [x] A running bottle moves `last_feed` at its **start** (type `bottle`).
- [x] Restart the add-on → the sensors come back with the same values.

## 7. Results (2026-12-21)

- Tests: 263 passed on both branches (baseline 247).
- Local smoke (phone width): bottle Start now → chip → Finish 5 min · 90 ml; Undo; breast
  Start now unchanged; no console errors.
- Production: t6 started without the Supervisor token (`#!/usr/bin/env bashio` under
  s6-overlay), so MQTT stayed off. **t7** switched run.sh to `with-contenv` (upstream
  eaab384) → "MQTT connected to core-mosquitto:1883".
- HA had its MQTT **discovery prefix set to `tasmota`**, so no discovery was ever seen
  (0 MQTT entities). Changed to the default `homeassistant`; all Baby Tracker entities
  appeared. Last Poop = 2026-12-19 04:52 UTC, type `both`, matching the journal.
- Test "both" diaper moved Last Diaper + Last Poop within seconds; deleting it rolled
  both back. A running bottle moved Last Feed at its start (type `bottle`). Add-on
  restart: values unchanged.
- HA reminder automations (outside this repo) fire Telegram + Companion push; verified
  by trace, including the repeat-gap guard and the clear-on-log automation.
- Rollback points: tags `pre-reminders-2026-12-21-feat` / `-test`; HA backup
  `baby-fork-pre-t6`.
