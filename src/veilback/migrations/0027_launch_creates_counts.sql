-- Migration 0027 (launch creates the counts). No BEGIN/COMMIT (the applier wraps the file).
--
-- The launch page (veilback/web/holders.launch, as surveys_web) must create the cycle's published_counts row: the
-- aggregate job only UPDATEs it and refuses a cycle without one. 0026 took every write on published_counts away from
-- surveys_web; this gives back INSERT of the cycle id ONLY, so the row starts at the column defaults (issued,
-- received, destroyed = 0) and web can never write a count, in particular never `destroyed` (the 0022/0023 gates).
GRANT INSERT (cycle_id) ON published_counts TO surveys_web;
