-- Step 4 (2026-12-03): optional "quiz me" on a session's recall note. The
-- LLM's questions + named gap are stored as JSON on the session so they are
-- generated once, never regenerated. '' = no quiz yet. Additive only.
ALTER TABLE sessions ADD COLUMN quiz TEXT NOT NULL DEFAULT '';
