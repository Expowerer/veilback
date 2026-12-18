-- Migration 0026 (RULES V4, C3, U1, J5). No BEGIN/COMMIT (the applier wraps it).
--
-- 0001 gave surveys_web SELECT, INSERT, UPDATE on report and published_counts. Since 0022/0023 those two tables are the
-- database's evidence of "aggregated"; a surveys_web holder could insert a fabricated report row or a destroyed count and
-- pass the release gate (V4) or block every unlock window (U1). Least privilege, traced against veilback/web/:
--   report: web never INSERTs (only jobs/surveys as surveys_aggregate); it UPDATEs exactly calibrated + calibration_reason
--           (repo_calibrate.save_calibration), released_at (release/revoke), acknowledged_at (repo_report.acknowledge).
--   published_counts: web only SELECTs (trust screen, release gate, unlock list); no writer, so no column is kept (issued
--           is written by no web code).
REVOKE INSERT, UPDATE ON report FROM surveys_web;
--           Also department + department_frozen: the 0025 cycle_freeze_report_department trigger runs as the releasing web role
--           when the cycle goes `released`; the 0025 report_department_guard refuses any other change (M8).
GRANT UPDATE (calibrated, calibration_reason, released_at, acknowledged_at, department, department_frozen) ON report TO surveys_web;
REVOKE INSERT, UPDATE ON published_counts FROM surveys_web;

-- Hygiene (0024 trigger function): pin the search_path so the trigger cannot be redirected by a role-local path.
ALTER FUNCTION cycle_holder_not_admin() SET search_path = pg_catalog, public, pg_temp;
