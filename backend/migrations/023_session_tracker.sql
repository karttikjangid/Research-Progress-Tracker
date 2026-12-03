-- Redesign step 1 (2026-12-03): the timer becomes the app's core. A session now
-- carries which area it was for, what kind of work it was, the cold attempt
-- written before looking at a solution, the from-memory recall written after,
-- and the last "still working?" check-in (anchor of the server-enforced idle
-- rule). Additive only: old rows keep area/mode NULL and show as "unassigned".
-- New-style sessions use kind='work' and planned_minutes=0 (the column stays
-- NOT NULL for the legacy struggle_timer path).
ALTER TABLE sessions ADD COLUMN area TEXT;
ALTER TABLE sessions ADD COLUMN mode TEXT;
ALTER TABLE sessions ADD COLUMN cold_attempt TEXT NOT NULL DEFAULT '';
ALTER TABLE sessions ADD COLUMN recall TEXT NOT NULL DEFAULT '';
ALTER TABLE sessions ADD COLUMN last_checkin_at TEXT;
