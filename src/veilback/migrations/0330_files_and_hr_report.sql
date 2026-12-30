-- Migration 0330: two anonymity rules are built. No BEGIN/COMMIT (the applier wraps the file).
-- files_within_rights (CSV and print of what the reader sees) and hr_full_report (HR reads the comments of a report its
-- person opened to them). Both stay off until the system administrator turns them on. The files are logged under the
-- audit action `report_export` (0067), so nothing else changes here.
UPDATE rule_switch SET built = true WHERE code IN ('files_within_rights', 'hr_full_report');
