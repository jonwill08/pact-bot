-- Local rollback for 004_my_pact_auth.sql.
-- Leaves 001_bot_state.sql, league schema, and Auth identities in place.
-- Do not run against production from this PR.

BEGIN;

DROP POLICY IF EXISTS my_pact_preferences_select_own ON public.my_pact_preferences;
DROP POLICY IF EXISTS my_pact_preferences_insert_own ON public.my_pact_preferences;
DROP POLICY IF EXISTS my_pact_preferences_update_own ON public.my_pact_preferences;
DROP POLICY IF EXISTS my_pact_preferences_delete_own ON public.my_pact_preferences;

DROP FUNCTION IF EXISTS public.save_my_pact_preferences(jsonb);
DROP FUNCTION IF EXISTS public.my_pact_session();
DROP TABLE IF EXISTS public.my_pact_preferences;

DROP FUNCTION IF EXISTS pact_private.my_pact_session_payload();
DROP FUNCTION IF EXISTS pact_private.my_pact_current_season();
DROP FUNCTION IF EXISTS pact_private.my_pact_account_gamertag(text);
DROP FUNCTION IF EXISTS pact_private.my_pact_discord_id();
DROP FUNCTION IF EXISTS pact_private.my_pact_preferences_guard();
DROP FUNCTION IF EXISTS pact_private.my_pact_normalize_preferences(jsonb);
DROP FUNCTION IF EXISTS pact_private.my_pact_default_preferences();

COMMIT;
