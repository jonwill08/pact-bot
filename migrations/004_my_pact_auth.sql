-- My Pact authentication. Apply after 001_bot_state.sql.
-- Uses 002 league roster tables when they exist. Does not require 003.
-- Requires Supabase Auth: auth.uid() and auth.identities.
-- Do not apply this file to production from this PR.
-- Live league writes stay on GitHub. This migration does not change bot startup.

BEGIN;

DO $$
BEGIN
    IF to_regprocedure('auth.uid()') IS NULL OR to_regclass('auth.identities') IS NULL THEN
        RAISE EXCEPTION 'Supabase Auth is required for My Pact authentication';
    END IF;
    IF to_regclass('pact_private.bot_state') IS NULL THEN
        RAISE EXCEPTION '001_bot_state.sql must be applied first';
    END IF;
END $$;

CREATE SCHEMA IF NOT EXISTS pact_private;
REVOKE ALL ON SCHEMA pact_private FROM PUBLIC;

CREATE TABLE IF NOT EXISTS public.my_pact_preferences (
    user_id uuid PRIMARY KEY REFERENCES auth.users (id) ON DELETE CASCADE,
    preferences jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(preferences) = 'object'),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION pact_private.my_pact_default_preferences()
RETURNS jsonb
LANGUAGE sql
IMMUTABLE
SET search_path = pg_temp
AS $$
    SELECT jsonb_build_object(
        'favorite_player_id', NULL,
        'favorite_team_id', NULL,
        'default_season', NULL,
        'sections', jsonb_build_object(
            'logs', true,
            'ranks', true,
            'contracts', true
        )
    );
$$;

CREATE OR REPLACE FUNCTION pact_private.my_pact_normalize_preferences(p_preferences jsonb)
RETURNS jsonb
LANGUAGE plpgsql
IMMUTABLE
SET search_path = pact_private, pg_temp
AS $$
DECLARE
    incoming jsonb := coalesce(p_preferences, '{}'::jsonb);
    defaults jsonb := pact_private.my_pact_default_preferences();
    sections jsonb;
    season text;
    player_id text;
    team_id text;
    key text;
BEGIN
    IF jsonb_typeof(incoming) <> 'object' THEN
        RAISE EXCEPTION 'preferences must be an object';
    END IF;

    FOR key IN SELECT jsonb_object_keys(incoming)
    LOOP
        IF key NOT IN ('favorite_player_id', 'favorite_team_id', 'default_season', 'sections') THEN
            RAISE EXCEPTION 'unknown preference key';
        END IF;
    END LOOP;

    IF incoming ? 'favorite_player_id' AND jsonb_typeof(incoming->'favorite_player_id') NOT IN ('string', 'null') THEN
        RAISE EXCEPTION 'favorite_player_id must be a string or null';
    END IF;
    IF incoming ? 'favorite_team_id' AND jsonb_typeof(incoming->'favorite_team_id') NOT IN ('string', 'null') THEN
        RAISE EXCEPTION 'favorite_team_id must be a string or null';
    END IF;
    IF incoming ? 'default_season' AND jsonb_typeof(incoming->'default_season') NOT IN ('string', 'null') THEN
        RAISE EXCEPTION 'default_season must be a string or null';
    END IF;

    player_id := nullif(incoming->>'favorite_player_id', '');
    team_id := nullif(incoming->>'favorite_team_id', '');
    season := nullif(incoming->>'default_season', '');
    IF season IS NOT NULL AND season !~ '^s[0-9]+$' THEN
        RAISE EXCEPTION 'default_season must look like s4';
    END IF;

    sections := defaults->'sections';
    IF incoming ? 'sections' THEN
        IF jsonb_typeof(incoming->'sections') <> 'object' THEN
            RAISE EXCEPTION 'sections must be an object';
        END IF;
        FOR key IN SELECT jsonb_object_keys(incoming->'sections')
        LOOP
            IF key NOT IN ('logs', 'ranks', 'contracts') THEN
                RAISE EXCEPTION 'unknown preference section';
            END IF;
            IF jsonb_typeof(incoming->'sections'->key) <> 'boolean' THEN
                RAISE EXCEPTION 'preference sections must be booleans';
            END IF;
        END LOOP;
        sections := sections || (incoming->'sections');
    END IF;

    RETURN jsonb_build_object(
        'favorite_player_id', player_id,
        'favorite_team_id', team_id,
        'default_season', season,
        'sections', sections
    );
END;
$$;

CREATE OR REPLACE FUNCTION pact_private.my_pact_preferences_guard()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pact_private, pg_temp
AS $$
BEGIN
    NEW.preferences := pact_private.my_pact_normalize_preferences(NEW.preferences);
    NEW.updated_at := now();
    IF TG_OP = 'UPDATE' AND NEW.user_id <> OLD.user_id THEN
        RAISE EXCEPTION 'preference owner cannot change';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS my_pact_preferences_guard ON public.my_pact_preferences;
CREATE TRIGGER my_pact_preferences_guard
    BEFORE INSERT OR UPDATE ON public.my_pact_preferences
    FOR EACH ROW
    EXECUTE FUNCTION pact_private.my_pact_preferences_guard();

-- Discord ID from the signed-in Auth identity. Never returned to clients.
CREATE OR REPLACE FUNCTION pact_private.my_pact_discord_id()
RETURNS text
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = auth, pg_temp
AS $$
    SELECT coalesce(
        nullif(i.provider_id, ''),
        nullif(i.identity_data->>'provider_id', ''),
        nullif(i.identity_data->>'sub', '')
    )
    FROM auth.identities i
    WHERE i.user_id = auth.uid()
      AND i.provider = 'discord'
    ORDER BY i.last_sign_in_at DESC NULLS LAST
    LIMIT 1;
$$;

-- Verified Discord-to-gamertag map. Uses PactBot links.json by_id only.
-- Name links, aliases, and seen accounts are not website identity.
CREATE OR REPLACE FUNCTION pact_private.my_pact_account_gamertag(p_discord_id text)
RETURNS text
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pact_private, pg_temp
AS $$
#variable_conflict use_variable
DECLARE
    links jsonb;
    tag text;
BEGIN
    IF p_discord_id IS NULL OR p_discord_id = '' THEN
        RETURN NULL;
    END IF;

    SELECT payload INTO links
    FROM pact_private.bot_state
    WHERE name = 'links.json';

    IF links IS NOT NULL THEN
        tag := nullif(links->'by_id'->>p_discord_id, '');
        IF tag IS NOT NULL THEN
            RETURN tag;
        END IF;
    END IF;

    IF to_regclass('pact_private.identity_links') IS NOT NULL
       AND to_regclass('pact_private.players') IS NOT NULL THEN
        SELECT p.gamertag INTO tag
        FROM pact_private.identity_links l
        JOIN pact_private.players p ON p.player_id = l.player_id
        WHERE l.discord_id = p_discord_id
        LIMIT 1;
        RETURN tag;
    END IF;

    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION pact_private.my_pact_current_season()
RETURNS text
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pact_private, pg_temp
AS $$
DECLARE
    season text;
BEGIN
    IF to_regclass('pact_private.seasons') IS NULL THEN
        RETURN NULL;
    END IF;
    SELECT s.season INTO season
    FROM pact_private.seasons s
    WHERE s.published
    ORDER BY substring(s.season FROM 2)::integer DESC
    LIMIT 1;
    RETURN season;
END;
$$;

CREATE OR REPLACE FUNCTION pact_private.my_pact_session_payload()
RETURNS jsonb
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pact_private, public, pg_temp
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
            -- League schema is not applied yet. The Discord ID link is still verified.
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
        IF captain_team_id IS NULL THEN
            SELECT ts.team_id, ts.name
            INTO captain_team_id, captain_team_name
            FROM pact_private.team_seasons ts
            JOIN pact_private.contracts c
              ON c.season = ts.season
             AND c.team_id = ts.team_id
             AND c.player_id = player_id
             AND c.status IN ('active', 'reserve', 'benched', 'pending')
            WHERE ts.season = season
              AND ts.captain_player_id IS NULL
              AND ts.captain_gamertag = gamertag;
        END IF;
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

CREATE OR REPLACE FUNCTION public.my_pact_session()
RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pact_private, public, pg_temp
AS $$
    SELECT pact_private.my_pact_session_payload();
$$;

CREATE OR REPLACE FUNCTION public.save_my_pact_preferences(preferences jsonb)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pact_private, public, pg_temp
AS $$
DECLARE
    uid uuid := auth.uid();
    normalized jsonb;
BEGIN
    IF uid IS NULL THEN
        RAISE EXCEPTION 'sign in required';
    END IF;
    normalized := pact_private.my_pact_normalize_preferences(preferences);
    INSERT INTO public.my_pact_preferences (user_id, preferences)
    VALUES (uid, normalized)
    ON CONFLICT (user_id) DO UPDATE
        SET preferences = EXCLUDED.preferences;
    RETURN public.my_pact_session();
END;
$$;

REVOKE ALL ON public.my_pact_preferences FROM PUBLIC;
REVOKE ALL ON FUNCTION public.my_pact_session() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.save_my_pact_preferences(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION pact_private.my_pact_default_preferences() FROM PUBLIC;
REVOKE ALL ON FUNCTION pact_private.my_pact_normalize_preferences(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION pact_private.my_pact_preferences_guard() FROM PUBLIC;
REVOKE ALL ON FUNCTION pact_private.my_pact_discord_id() FROM PUBLIC;
REVOKE ALL ON FUNCTION pact_private.my_pact_account_gamertag(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION pact_private.my_pact_current_season() FROM PUBLIC;
REVOKE ALL ON FUNCTION pact_private.my_pact_session_payload() FROM PUBLIC;

ALTER TABLE public.my_pact_preferences ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS my_pact_preferences_select_own ON public.my_pact_preferences;
DROP POLICY IF EXISTS my_pact_preferences_insert_own ON public.my_pact_preferences;
DROP POLICY IF EXISTS my_pact_preferences_update_own ON public.my_pact_preferences;
DROP POLICY IF EXISTS my_pact_preferences_delete_own ON public.my_pact_preferences;

CREATE POLICY my_pact_preferences_select_own
    ON public.my_pact_preferences
    FOR SELECT
    TO authenticated
    USING (user_id = auth.uid());

CREATE POLICY my_pact_preferences_insert_own
    ON public.my_pact_preferences
    FOR INSERT
    TO authenticated
    WITH CHECK (user_id = auth.uid());

CREATE POLICY my_pact_preferences_update_own
    ON public.my_pact_preferences
    FOR UPDATE
    TO authenticated
    USING (user_id = auth.uid())
    WITH CHECK (user_id = auth.uid());

CREATE POLICY my_pact_preferences_delete_own
    ON public.my_pact_preferences
    FOR DELETE
    TO authenticated
    USING (user_id = auth.uid());

DO $$
DECLARE
    role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('REVOKE ALL ON public.my_pact_preferences FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON FUNCTION public.my_pact_session() FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON FUNCTION public.save_my_pact_preferences(jsonb) FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON FUNCTION pact_private.my_pact_default_preferences() FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON FUNCTION pact_private.my_pact_normalize_preferences(jsonb) FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON FUNCTION pact_private.my_pact_preferences_guard() FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON FUNCTION pact_private.my_pact_discord_id() FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON FUNCTION pact_private.my_pact_account_gamertag(text) FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON FUNCTION pact_private.my_pact_current_season() FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON FUNCTION pact_private.my_pact_session_payload() FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON SCHEMA pact_private FROM %I', role_name);
        END IF;
    END LOOP;

    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'anon') THEN
        GRANT USAGE ON SCHEMA public TO anon;
        GRANT EXECUTE ON FUNCTION public.my_pact_session() TO anon;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'authenticated') THEN
        GRANT USAGE ON SCHEMA public TO authenticated;
        GRANT SELECT, INSERT, UPDATE, DELETE ON public.my_pact_preferences TO authenticated;
        GRANT EXECUTE ON FUNCTION public.my_pact_session() TO authenticated;
        GRANT EXECUTE ON FUNCTION public.save_my_pact_preferences(jsonb) TO authenticated;
    END IF;
END $$;

COMMIT;
