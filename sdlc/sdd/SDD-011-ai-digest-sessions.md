# SDD-011: AI summary digest with feeding sessions, the 06→06 day and more detail

Status: IMPLEMENTED (fork build 2026.5.4-t8, 2026-12-22)
Baseline: fork test-instance 2026.5.4-t7

## 1. Problem

`summary.build_digest` (SDD-003) gave the model row counts:
- A breast feed logged **L then R** counted as two feeds. That inflated the feed count and halved the "average gap".
- "Today" began at midnight, but the auto summary runs at `summary_hour`, so a 06:00 run saw only 00:00–06:00.
- There were no feeding minutes, ml, longest sleep, night/day split or poop detail; the only trend was a 3-day list.

## 2. Design

The digest is still aggregate numbers only: no notes, names or free text.

- **Day:** the tracker day 06:00→06:00 (`analytics.day_bounds`), the same as the
  Stats tab and the HA cry log.
  - The **auto** run summarises the last *finished* day.
  - A **manual** run summarises today so far.
  - The digest's first line names the period.
- **Feeding sessions:** `analytics.feed_sessions()`.
  - Feeds (breast, bottle, solid) whose start is ≤ `FEED_SESSION_GAP_MIN` (30) min after the current session's end join it.
  - A row's end is start + duration, or `now` while running.
  - A session belongs to the day it starts in; feeds from 3 h before the window are read so an edge session isn't split.
- **Per window** (`analytics.window_kpis`):
  - sessions (and raw rows), feed minutes, L/R minutes, bottle ml, night (22–06) sessions, average/longest gap between session starts;
  - sleep total, night/day, longest, count;
  - diapers by subtype, and hours from the last poop to the end of the period;
  - pumps (+ml), baths, tummy time, medicines.
- **Baseline:** the per-day average over the 7 previous days that have data.
  It's shown as "(7-day avg N)" next to the headline numbers and left out when it is 0.
- **Crying:** an optional `cry_log_entity` option (e.g. `sensor.baby_cry_log_tonight`).
  - The app reads it through `http://supervisor/core/api/states/<entity>` (needs `homeassistant_api: true`).
  - Auto run: `previous` + `previous_total_min`. Manual run: `episodes` + `total_min`.
  - Any failure leaves the line out.
- **Dry run:** `GET /api/summary/digest?complete=true|false` returns the digest and its
  text, without calling the provider or using the cap.
- The default prompt says "the day's" instead of "today's". A user-set prompt is untouched.

## 3. Non-goals

The Stats tab and the MQTT "Feeds Today" sensor still count rows; sessions there could come later.

## 4. Verification

`tests/test_summary_digest.py` (17 cases) covers:
- session merging: L+R, the 45-min split, gap from the session end, a bottle top-up, a running feed;
- a full-day KPI fixture;
- an edge session;
- auto vs manual windows and the before-06:00 rollover;
- the baseline;
- the cry line, the HA read and the HA failure path;
- the privacy regression;
- the dry-run endpoint.

`tests/test_summary.py` and `tests/test_i18n.py` were updated to the new shape.
