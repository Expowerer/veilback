-- Migration 0250 (no e-mail in the address of a report). No BEGIN/COMMIT (the applier wraps the file).
--
-- A random key of the report row: the address of a report names the report by it, never by a person. Every report has a
-- key of its own, so the same person has another one in every cycle and two keys say nothing about each other. It is not
-- `audit_ref` (0084): the journal holds that one, and an address kept in a browser must not lead to a journal line. The
-- key opens nothing: the page asks the same rights as before, and an unknown key is answered like a report the reader may
-- not see. It goes when the report goes. No role gets UPDATE on the column, and no other role than the web app reads it.
ALTER TABLE report ADD COLUMN link_key uuid NOT NULL DEFAULT gen_random_uuid();
ALTER TABLE report ADD CONSTRAINT report_link_key_uniq UNIQUE (link_key);
