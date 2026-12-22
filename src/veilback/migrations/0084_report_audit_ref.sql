-- Migration 0084 (whose report an export was). No BEGIN/COMMIT (the applier wraps the file).
--
-- A random id of the report row: the export audit row holds it instead of a name or an address. It says nothing by
-- itself; only a role that reads `report` can turn it into a person, and it stops resolving when retention removes the
-- report. The audit row keeps its own retention period. No role gets UPDATE on the column.
ALTER TABLE report ADD COLUMN audit_ref uuid NOT NULL DEFAULT gen_random_uuid();
ALTER TABLE report ADD CONSTRAINT report_audit_ref_uniq UNIQUE (audit_ref);
