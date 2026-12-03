-- Pauses inside a work session. Working time = (end_or_now - started_at) minus
-- the sum of pause durations, computed server-side only. An open pause has
-- resumed_at NULL. reason='idle' rows are written by the server's idle rule
-- (no check-in for 90+5 min), backdated to last check-in + 90 min.
CREATE TABLE IF NOT EXISTS session_pauses (
  id INTEGER NOT NULL PRIMARY KEY,
  session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  paused_at TEXT NOT NULL,
  resumed_at TEXT,
  reason TEXT NOT NULL DEFAULT 'manual' CHECK (reason IN ('manual', 'idle'))
);
CREATE INDEX IF NOT EXISTS ix_session_pauses_session ON session_pauses (session_id);
