-- Free agents can post a build, positions, and a preferred role.
-- Public reads return only posts for players who are still available.
-- Apply after 002, 004, and 005. Do not apply this file to production from this PR.

BEGIN;

CREATE TABLE IF NOT EXISTS pact_private.free_agent_posts (
    season text NOT NULL REFERENCES pact_private.seasons (season),
    player_id text NOT NULL REFERENCES pact_private.players (player_id),
    build text NOT NULL DEFAULT '' CHECK (length(build) <= 60 AND build = btrim(build) AND build !~ '[[:cntrl:]]'),
    positions text[] NOT NULL DEFAULT '{}' CHECK (
        positions <@ ARRAY['PG','SG','SF','PF','C']::text[]
        AND cardinality(positions) <= 3
    ),
    role text NOT NULL DEFAULT '' CHECK (length(role) <= 60 AND role = btrim(role) AND role !~ '[[:cntrl:]]'),
    note text NOT NULL DEFAULT '' CHECK (length(note) <= 280 AND note = btrim(note) AND note !~ '[[:cntrl:]]'),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (season, player_id),
    CHECK (build <> '' OR role <> '' OR note <> '' OR cardinality(positions) > 0)
);

ALTER TABLE pact_private.free_agent_posts ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON pact_private.free_agent_posts FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION pact_private.free_agent_player_id(p_gamertag text)
RETURNS text
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT p.player_id
    FROM pact_private.players p
    JOIN pact_private.availability a ON a.player_id = p.player_id
    WHERE a.season = pact_private.my_pact_current_season()
      AND a.status = 'available'
      AND lower(p.gamertag) = lower(p_gamertag)
    LIMIT 1;
$$;

CREATE OR REPLACE FUNCTION public.free_agent_posts()
RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT coalesce(jsonb_agg(jsonb_build_object(
        'gamertag', p.gamertag,
        'build', f.build,
        'positions', to_jsonb(f.positions),
        'role', f.role,
        'note', f.note,
        'updated_at', f.updated_at
    ) ORDER BY p.gamertag), '[]'::jsonb)
    FROM pact_private.free_agent_posts f
    JOIN pact_private.players p ON p.player_id = f.player_id
    JOIN pact_private.availability a
      ON a.season = f.season AND a.player_id = f.player_id AND a.status = 'available'
    WHERE f.season = pact_private.my_pact_current_season();
$$;

CREATE OR REPLACE FUNCTION public.save_free_agent_post(p_build text, p_positions text[], p_role text, p_note text)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    did text := pact_private.my_pact_discord_id();
    tag text;
    season text := pact_private.my_pact_current_season();
    pid text;
    build text := btrim(coalesce(p_build, ''));
    role text := btrim(coalesce(p_role, ''));
    note text := btrim(coalesce(p_note, ''));
    positions text[] := coalesce(p_positions, '{}');
BEGIN
    IF auth.uid() IS NULL OR did IS NULL THEN
        RAISE EXCEPTION 'Discord sign-in required';
    END IF;
    tag := pact_private.my_pact_account_gamertag(did);
    IF tag IS NULL THEN
        RAISE EXCEPTION 'A verified gamertag is required';
    END IF;
    IF season IS NULL THEN
        RAISE EXCEPTION 'No published season';
    END IF;
    pid := pact_private.free_agent_player_id(tag);
    IF pid IS NULL THEN
        RAISE EXCEPTION 'Only a current free agent can post';
    END IF;
    IF length(build) > 60 OR length(role) > 60 OR length(note) > 280
       OR build ~ '[[:cntrl:]]' OR role ~ '[[:cntrl:]]' OR note ~ '[[:cntrl:]]' THEN
        RAISE EXCEPTION 'Post is too long or contains invalid characters';
    END IF;
    IF positions IS NULL OR NOT (positions <@ ARRAY['PG','SG','SF','PF','C']::text[]) OR cardinality(positions) > 3 THEN
        RAISE EXCEPTION 'Choose up to three positions';
    END IF;
    SELECT coalesce(array_agg(pos ORDER BY array_position(ARRAY['PG','SG','SF','PF','C'], pos)), '{}')
      INTO positions
      FROM (SELECT DISTINCT unnest(positions) AS pos) cleaned;
    IF build = '' AND role = '' AND note = '' AND cardinality(positions) = 0 THEN
        DELETE FROM pact_private.free_agent_posts WHERE season = season AND player_id = pid;
        RETURN '[]'::jsonb;
    END IF;
    INSERT INTO pact_private.free_agent_posts (season, player_id, build, positions, role, note, updated_at)
    VALUES (season, pid, build, positions, role, note, now())
    ON CONFLICT (season, player_id) DO UPDATE
       SET build = EXCLUDED.build,
           positions = EXCLUDED.positions,
           role = EXCLUDED.role,
           note = EXCLUDED.note,
           updated_at = now();
    RETURN public.free_agent_posts();
END;
$$;

REVOKE ALL ON FUNCTION pact_private.free_agent_player_id(text) FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.free_agent_posts() FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.save_free_agent_post(text, text[], text, text) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.free_agent_posts() TO anon, authenticated;
GRANT EXECUTE ON FUNCTION public.save_free_agent_post(text, text[], text, text) TO authenticated;

COMMIT;
