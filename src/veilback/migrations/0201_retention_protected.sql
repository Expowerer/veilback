-- Migration 0201 (the protected list goes with the reports). No BEGIN/COMMIT (the applier wraps the file).
--
-- cycle_protected_person (0190) names people of HR and is needed only while a report of the cycle exists: the retention
-- job removes it in the same step that removes the cycle's last report.
GRANT SELECT (cycle_id), DELETE ON cycle_protected_person TO surveys_retention;
