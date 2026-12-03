-- Weekly hour targets per study area (editable via PUT /api/targets/{area}).
-- Daily share shown on Today = hours / 7 (no rest day).
CREATE TABLE IF NOT EXISTS weekly_targets (
  area TEXT NOT NULL PRIMARY KEY,
  hours FLOAT NOT NULL
);
INSERT OR IGNORE INTO weekly_targets (area, hours) VALUES
  ('dsa', 14), ('research', 15), ('ml_theory', 8), ('core_cs', 5), ('ml_systems', 4);
