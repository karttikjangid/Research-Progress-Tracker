-- Weekly checkpoints, the Sunday review that gates next week's checkpoints,
-- and the mistake log. Weeks start Monday (ISO); week_start is that Monday's
-- YYYY-MM-DD.
CREATE TABLE IF NOT EXISTS checkpoints (
  id INTEGER NOT NULL PRIMARY KEY,
  week_start TEXT NOT NULL,
  area TEXT,
  title TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open'
    CHECK (status IN ('open', 'done', 'partial', 'missed')),
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_checkpoints_week ON checkpoints (week_start);

CREATE TABLE IF NOT EXISTS week_reviews (
  week_start TEXT NOT NULL PRIMARY KEY,
  completed_at TEXT NOT NULL,
  notes TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mistakes (
  id INTEGER NOT NULL PRIMARY KEY,
  date TEXT NOT NULL,
  area TEXT,
  what TEXT NOT NULL,
  why TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL DEFAULT 'other',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_mistakes_date ON mistakes (date);
