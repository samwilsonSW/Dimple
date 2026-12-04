-- 022: store what a handicap score differential is made from.
--
-- tee_name / tee_rating / tee_slope were listed in API_CONTRACT.md for months
-- but never created, so every round threw its rating and slope away after
-- computing stats. A rolling handicap index needs them on the round.
--
-- Apply by hand in the Supabase SQL editor. Safe to re-run.

ALTER TABLE rounds ADD COLUMN IF NOT EXISTS tee_name text;
ALTER TABLE rounds ADD COLUMN IF NOT EXISTS tee_rating numeric;
ALTER TABLE rounds ADD COLUMN IF NOT EXISTS tee_slope integer;
-- true when rating/slope were back-filled rather than entered with the round
ALTER TABLE rounds ADD COLUMN IF NOT EXISTS rating_estimated boolean NOT NULL DEFAULT false;
-- WHS score differential (18-hole equivalent); null when rating/slope unknown
ALTER TABLE rounds ADD COLUMN IF NOT EXISTS score_differential numeric;
