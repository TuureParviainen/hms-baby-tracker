# SDD-012: Pause a running feed

Status: IMPLEMENTED (fork build 2026.5.4-t10, 2026-12-30)
Baseline: fork test-instance 2026.5.4-t9 (tags `pre-t10-2026-12-30-*`)

## 1. Problem

A breast or bottle feed stops and goes on again (burping, a nap, a diaper). The
"Start now" timer kept counting, so the length had to be corrected by hand and
the time spent feeding was lost.

## 2. Design

- **Tile:** a running Breast/Bottle tile keeps its size and turns yellow, with the
  side and clock on top and a one-tap **Pause** button on the tile itself. Paused:
  the tile goes dark, the clock stands still, the button says **Continue**. (t10 had
  the button under the tile, which changed the grid's height.)
- **Sheet:** in stop mode the Start now button is the same Pause / Continue. The
  sheet stays open, so a typed note or amount survives.
- Any number of pauses per feed. Tapping the tile still opens the stop sheet.
- **Stored on the server**, so every device shows the same state:
  - `pause_min`: total of the finished pauses, in minutes;
  - `paused_at`: UTC time the current pause began, null when not paused.
- **`duration_min` is active time only.** End of the feed = start + duration +
  pauses. Finishing while paused ends the feed where that pause began.
- **API:** `POST /api/event/{id}/pause` and `/resume`, timed by the server and
  idempotent (two phones or a double tap can't flip the state back). 409 when the
  feed isn't running. `pause_min` / `paused_at` are also accepted by POST and
  PATCH, for corrections and for Undo.
- **Statistics:** `analytics.feed_span()` is the one definition of end and active
  minutes. Fed time, L/R minutes and the AI digest count active minutes; the day
  clock, gaps and 30-minute sessions use the real end.
- **Journal:** `Left · 14 min (+6 min pause)`. The pause can be corrected there.
- **Forgotten:** after 3 h a feed no longer counts as running, paused or not. A
  paused one keeps the minutes fed before the pause.

## 3. Unchanged

- Old rows: both columns are null and every number stays the same.
- The feed reminder and the HA sensors count from the start of the feed.
- No switching of sides within a feed; no pause for pumping.

## 4. Verification

`tests/test_pause.py`; a browser run with a phone and a PC on one server (pause on
one, continue on the other, finish while paused, undo, edit, delete + undo); the
migration on a copy of the production data (rows and month statistics identical).
