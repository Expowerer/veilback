-- Migration 0078 (pulse run by a small group: audience of a wave). No BEGIN/COMMIT (the applier wraps the file).

-- Who a wave asks: the whole company (default), chosen departments, or named people. Chosen with the draft, applied
-- in the launch transaction; the wave row (and so this column) is frozen at launch (pulse_wave_frozen).
ALTER TABLE pulse_wave ADD COLUMN audience_kind text NOT NULL DEFAULT 'all'
    CHECK (audience_kind IN ('all', 'departments', 'people'));

-- The chosen department labels, or the chosen people by person key. The person rows are deleted by the launch, so no
-- second list of who was asked outlives the frozen audience (pulse_audience, destroyed at aggregation).
CREATE TABLE pulse_audience_pick (
    cycle_id uuid NOT NULL REFERENCES pulse_wave (cycle_id) ON DELETE CASCADE,
    value    text NOT NULL CHECK (length(value) BETWEEN 1 AND 200),
    PRIMARY KEY (cycle_id, value)
);
GRANT SELECT, INSERT, DELETE ON pulse_audience_pick TO surveys_web;
