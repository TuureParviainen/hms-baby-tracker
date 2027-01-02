# SDD-013: Crying in the Stats tab

## 1. Why

The camera's cry log showed when crying happened, but not how the days compare or
what the crying followed. The pattern chart already has one row per day, 06:00 to 06:00.

## 2. What

- **Source:** the HA sensor in `cry_log_entity` (SDD-011). It holds today and the day
  before, so the app copies each episode (`at`, `sec`) every 5 minutes into `baby_cry`.
- **Pattern (week / month / custom):** a strip on the top edge of each row. Cries at most
  10 minutes apart are drawn as one spell. When crying is the only kind shown it fills the row.
- **By time of day:** average minutes per hour under the rows, on the same axis.
- **Day clock, tile and per-day bars** show crying too. Everything is hidden without cry data.
- **Gaps:** a `gap` row marks time when the detector could not hear. It is hatched and left
  out of averages: unknown, not quiet.
- **API:** `GET /api/stats` adds `has_cry`, `cry`, `cry_gaps`, `cry_hours`, `cry_days`,
  `kpi.cry_min`, `kpi.cries`. `POST /api/cry/import` loads older episodes, safe to repeat.
- **Backup:** `baby_cry` is exported. Restoring a backup without it keeps the stored rows.

## 3. Limits

Gaps are entered through the import; the app does not detect a silent microphone.

## 4. Verification

`tests/test_cry.py`; phone-size browser run on a copy of the production data.
