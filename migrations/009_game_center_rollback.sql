-- Removes Game Center only. Its ready posts, bookings and history are deleted; approved games, standings,
-- contracts and bot_state are not touched. Turn GAME_CENTER off in the bot before running this.
BEGIN;
DROP FUNCTION IF EXISTS public.game_center_board();
DROP FUNCTION IF EXISTS pact_private.game_center_pairs(text);
DROP TABLE IF EXISTS pact_private.game_center_events;
DROP TABLE IF EXISTS pact_private.game_center_notices;
DROP TABLE IF EXISTS pact_private.game_center_games;
DROP TABLE IF EXISTS pact_private.game_center_live_teams;
DROP TABLE IF EXISTS pact_private.game_center_bookings;
DROP TABLE IF EXISTS pact_private.game_center_challenges;
DROP TABLE IF EXISTS pact_private.game_center_ready;
DROP TABLE IF EXISTS pact_private.game_center_testers;
DROP TABLE IF EXISTS pact_private.game_center_settings;
COMMIT;
