-- Migration 0066 (pulse results by department). No BEGIN/COMMIT (the applier wraps the file).
--
-- The label of one person, frozen at launch with the audience: written in the INSERT (the roster guard of 0054 refuses every
-- UPDATE) and destroyed with the roster at aggregation. NULL = the wave has no segments. The headcounts per label go to
-- pulse_segment_frame (0054).
ALTER TABLE pulse_audience ADD COLUMN seg_label text CHECK (length(seg_label) BETWEEN 1 AND 200);
