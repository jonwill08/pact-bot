-- Website admin can open captain tools for testing and monitoring.
-- Admin status is separate from captain membership.
-- Apply after 004, 005, and 006. Do not apply this file to production from this PR.

BEGIN;

CREATE TABLE IF NOT EXISTS pact_private.site_admins (
    discord_id text PRIMARY KEY CHECK (length(discord_id) BETWEEN 1 AND 32 AND discord_id = btrim(discord_id) AND discord_id !~ '[[:cntrl:]]')
);

ALTER TABLE pact_private.site_admins ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON pact_private.site_admins FROM PUBLIC, anon, authenticated, service_role;

-- Seed the verified owner link. The Discord ID stays in the private table.
INSERT INTO pact_private.site_admins (discord_id)
SELECT min(x.key)
FROM pact_private.bot_state b,
     LATERAL jsonb_each_text(coalesce(b.payload->'verified_by_id', '{}'::jsonb)) x
WHERE b.name = 'links.json'
  AND lower(x.value) = 'omgimsobricked'
  AND b.payload->'by_id'->>x.key = x.value
HAVING count(*) = 1
ON CONFLICT (discord_id) DO NOTHING;

CREATE OR REPLACE FUNCTION pact_private.my_pact_is_admin()
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM pact_private.site_admins a
        WHERE a.discord_id = pact_private.my_pact_discord_id()
    );
$$;

CREATE OR REPLACE FUNCTION pact_private.my_pact_session_payload()
RETURNS jsonb
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
#variable_conflict use_variable
DECLARE
    uid uuid := auth.uid();
    discord_id text;
    gamertag text;
    player_id text;
    display_name text;
    player_verified boolean := false;
    season text;
    team_id text;
    roster_status text;
    captain_team_id text;
    captain_team_name text;
    prefs jsonb := pact_private.my_pact_default_preferences();
    prefs_updated timestamptz;
    link_status text := 'unlinked';
BEGIN
    IF uid IS NULL THEN
        RETURN jsonb_build_object(
            'schema_version', 1,
            'signed_in', false,
            'user_id', NULL,
            'linked', false,
            'link_status', 'signed_out',
            'player_id', NULL,
            'gamertag', NULL,
            'display_name', NULL,
            'season', NULL,
            'team_id', NULL,
            'roster_status', NULL,
            'is_captain', false,
            'is_admin', false,
            'captain_team_id', NULL,
            'captain_team_name', NULL,
            'preferences', prefs,
            'preferences_updated_at', NULL
        );
    END IF;

    SELECT p.preferences, p.updated_at INTO prefs, prefs_updated
    FROM public.my_pact_preferences p
    WHERE p.user_id = uid;
    IF prefs IS NULL THEN
        prefs := pact_private.my_pact_default_preferences();
    ELSE
        prefs := pact_private.my_pact_normalize_preferences(prefs);
    END IF;

    discord_id := pact_private.my_pact_discord_id();
    IF discord_id IS NULL THEN
        link_status := 'no_discord_identity';
    ELSE
        gamertag := pact_private.my_pact_account_gamertag(discord_id);
        IF gamertag IS NULL THEN
            link_status := 'unlinked';
        ELSIF to_regclass('pact_private.players') IS NULL THEN
            link_status := 'linked';
            player_verified := false;
        ELSE
            link_status := 'unverified';
            SELECT p.player_id, p.display_name
            INTO player_id, display_name
            FROM pact_private.players p
            WHERE p.gamertag = gamertag;
            IF player_id IS NOT NULL AND player_id !~ '^u' THEN
                player_verified := true;
                link_status := 'linked';
            ELSE
                player_id := NULL;
                display_name := NULL;
            END IF;
        END IF;
    END IF;

    season := pact_private.my_pact_current_season();

    IF player_verified AND season IS NOT NULL AND to_regclass('pact_private.contracts') IS NOT NULL THEN
        SELECT c.team_id, c.roster_status
        INTO team_id, roster_status
        FROM pact_private.contracts c
        WHERE c.season = season
          AND c.player_id = player_id
          AND c.status IN ('active', 'reserve', 'benched', 'pending');
    END IF;

    IF player_verified AND season IS NOT NULL AND to_regclass('pact_private.team_seasons') IS NOT NULL THEN
        SELECT ts.team_id, ts.name
        INTO captain_team_id, captain_team_name
        FROM pact_private.team_seasons ts
        WHERE ts.season = season
          AND ts.captain_player_id = player_id;
    END IF;

    RETURN jsonb_build_object(
        'schema_version', 1,
        'signed_in', true,
        'user_id', uid,
        'linked', link_status = 'linked',
        'link_status', link_status,
        'player_id', CASE WHEN player_verified THEN player_id ELSE NULL END,
        'gamertag', gamertag,
        'display_name', CASE WHEN player_verified THEN display_name ELSE NULL END,
        'season', season,
        'team_id', team_id,
        'roster_status', roster_status,
        'is_captain', captain_team_id IS NOT NULL,
        'is_admin', pact_private.my_pact_is_admin(),
        'captain_team_id', captain_team_id,
        'captain_team_name', captain_team_name,
        'preferences', prefs,
        'preferences_updated_at', prefs_updated
    );
END;
$$;

REVOKE ALL ON FUNCTION pact_private.my_pact_is_admin() FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION pact_private.my_pact_session_payload() FROM PUBLIC, anon, authenticated, service_role;

COMMIT;
