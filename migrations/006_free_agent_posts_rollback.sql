BEGIN;
DROP FUNCTION IF EXISTS public.save_free_agent_post(text, text[], text, text);
DROP FUNCTION IF EXISTS public.free_agent_posts();
DROP FUNCTION IF EXISTS pact_private.free_agent_player_id(text);
DROP TABLE IF EXISTS pact_private.free_agent_posts;
COMMIT;
