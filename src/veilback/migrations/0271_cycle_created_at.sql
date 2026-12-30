-- Migration 0271 (when a cycle was made, so the list shows new cycles first). No BEGIN/COMMIT (the applier wraps the
-- file).
--
-- A cycle made before this gets the earliest moment its history knows; a draft with no history stays unknown (last).

ALTER TABLE cycle ADD COLUMN created_at timestamptz;
UPDATE cycle c SET created_at = LEAST(c.launched_at,
    (SELECT min(a.at) FROM cycle_audit a WHERE a.cycle_id = c.id),
    (SELECT min(h.at) FROM cycle_change h WHERE h.cycle_id = c.id AND h.action <> 'close_access'));
ALTER TABLE cycle ALTER COLUMN created_at SET DEFAULT now();
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
