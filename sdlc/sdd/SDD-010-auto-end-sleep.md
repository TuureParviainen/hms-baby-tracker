# SDD-010: A feed, diaper or bath ends an open sleep

Status: IMPLEMENTED (fork build 2026.5.4-t8, 2026-12-22)
Baseline: fork test-instance 2026.5.4-t7 (tags `pre-t8-2026-12-22-*`)

## 1. Problem

The baby wakes, gets fed or changed, and nobody taps **Sleep end**. `pair_sleeps`
then closes the sleep at the next sleep start, or caps it at 14 h. Sleep totals,
the Stats tab and the AI digest all come out too long unless someone fixes the
end by hand.

## 2. Design

`ingest.auto_end_sleep()` runs inside `create_event`, the funnel every source
goes through: tiles, feed sheet, manual add, MQTT buttons and the ESP32 remote.

- **Triggers:** `feed` (any subtype, including a ▶ Start now running feed, where its
  start counts), `diaper` (any subtype) and `bath`. Not `pump`, which is the parent's.
- **Condition:** the newest sleep row overall is a `start` at S, and the event time
  T > S. A backfilled event from before S, or any event while awake, changes nothing.
- **End:** T − `auto_end_sleep_min`. If that is at or before S, the end goes at T.
- **The row:** a plain `sleep`/`end` with the note `auto: ended by <type>`, editable
  and deletable like any other. The next sleep press toggles to `start` as usual.
- **Option:** `auto_end_sleep_min`, int 0–60, default 5; 0 = off.
- **API:** the created event carries `sleep_ended` (the new row or null). MQTT
  `baby/event` publishes the sleep end first, with `source: auto`.
- **UI:** a toast "Sleep ended HH:MM" with Undo (removes only the sleep end; the status line is cleared by refresh, so it can't carry this). The feed sheet's toast
  Undo deletes the feed **and** its auto sleep end.

## 3. Non-goals

- No schema change.
- Deleting the feed later from the journal does not remove the sleep end; it
  stays a normal row.

## 4. Verification

`tests/test_auto_sleep_end.py` (20 cases) covers:
- every trigger type;
- pump ignored;
- no open sleep;
- a sleep shorter than the offset;
- a backfill before and after S;
- option 0 and a custom offset;
- a running feed;
- a second event after the auto end;
- the sleep toggle afterwards;
- `pair_sleeps` reading a real (not guessed) end;
- the REST response with undo, and option parsing.
