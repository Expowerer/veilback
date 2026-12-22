-- Migration 0083 (peer choice is opened by an admin). No BEGIN/COMMIT (the applier wraps the file).
--
-- A draft had two meanings: the admin is still preparing it, and people already choose peers in it. `peers_open` splits
-- them: until an admin opens the choice, nobody but admins sees the draft. It has no meaning after the launch and none in
-- the mode where the admin picks the peers. No new grant: the web role already writes `cycle`, and nobody else reads this.
ALTER TABLE cycle ADD COLUMN peers_open boolean NOT NULL DEFAULT false;

-- A draft in which people have already proposed peers for themselves stays open to them; rows an admin added or a copy
-- brought in do not open it.
UPDATE cycle c SET peers_open = true
 WHERE c.status = 'draft' AND c.kind = '360' AND c.reviewer_mode <> 'admin'
   AND EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = c.id AND p.role = 'peer'
                 AND (NOT p.approved OR lower(p.nominated_by) = lower(p.reviewee)));

-- The view-as copy of the table lists its columns when it is made, so it is made again (as in 0061, 0064, 0079).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
