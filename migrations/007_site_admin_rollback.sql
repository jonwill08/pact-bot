-- Restore the session payload from migration 004 and remove website admin.
BEGIN;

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
        'captain_team_id', captain_team_id,
        'captain_team_name', captain_team_name,
        'preferences', prefs,
        'preferences_updated_at', prefs_updated
    );
END;
$$;

DROP FUNCTION IF EXISTS pact_private.my_pact_is_admin();
DROP TABLE IF EXISTS pact_private.site_admins;

COMMIT;
