-- 2026-12-03: areas follow the owner's eight-week plan — DSA, ML depth,
-- Project, plus Other (admin: applications, transcripts). Remap the original
-- five areas so nothing already logged is orphaned:
--   research → project, ml_theory → ml_depth, ml_systems → ml_depth,
--   core_cs → other (core CS is out of the plan until February).
UPDATE sessions    SET area = 'project'  WHERE area = 'research';
UPDATE sessions    SET area = 'ml_depth' WHERE area IN ('ml_theory', 'ml_systems');
UPDATE sessions    SET area = 'other'    WHERE area = 'core_cs';
UPDATE checkpoints SET area = 'project'  WHERE area = 'research';
UPDATE checkpoints SET area = 'ml_depth' WHERE area IN ('ml_theory', 'ml_systems');
UPDATE checkpoints SET area = 'other'    WHERE area = 'core_cs';
UPDATE mistakes    SET area = 'project'  WHERE area = 'research';
UPDATE mistakes    SET area = 'ml_depth' WHERE area IN ('ml_theory', 'ml_systems');
UPDATE mistakes    SET area = 'other'    WHERE area = 'core_cs';
DELETE FROM weekly_targets;
INSERT INTO weekly_targets (area, hours) VALUES
  ('dsa', 14), ('ml_depth', 16), ('project', 16), ('other', 0);
