-- 023: per-player settings for the Profile screen.
--
-- Home course and tees: pre-fill round setup and anchor the "next round
-- target". Apply by hand in the Supabase SQL editor. Safe to re-run.

CREATE TABLE IF NOT EXISTS user_profiles (
    user_id          text PRIMARY KEY,
    home_course_id   text,
    home_course_name text,
    home_tee_name    text,
    home_tee_rating  numeric,
    home_tee_slope   integer,
    home_course_par  integer,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);

-- The backend uses the service role. Grant only what it needs: no DELETE.
GRANT SELECT, INSERT, UPDATE ON user_profiles TO service_role;
