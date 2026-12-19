-- Local rollback for 002_league_schema.sql. Leaves 001_bot_state.sql and the running bot untouched.
-- Do not run against production from this PR.

BEGIN;

DROP POLICY IF EXISTS league_snapshots_public_read ON public.league_snapshots;
DROP POLICY IF EXISTS league_revisions_public_read ON public.league_revisions;
DROP TABLE IF EXISTS public.league_snapshots;
DROP TABLE IF EXISTS public.league_revisions;

DROP TABLE IF EXISTS pact_private.league_outbox;
DROP TABLE IF EXISTS pact_private.applied_moves;
DROP TABLE IF EXISTS pact_private.unresolved_cases;
DROP TABLE IF EXISTS pact_private.moves;
DROP TABLE IF EXISTS pact_private.availability;
DROP TABLE IF EXISTS pact_private.contracts;
DROP TABLE IF EXISTS pact_private.team_seasons;
DROP TABLE IF EXISTS pact_private.teams;
DROP TABLE IF EXISTS pact_private.identity_links;
DROP TABLE IF EXISTS pact_private.player_aliases;
DROP TABLE IF EXISTS pact_private.players;
DROP TABLE IF EXISTS pact_private.seasons;

DROP FUNCTION IF EXISTS pact_private.publish_league_snapshot(text);
DROP FUNCTION IF EXISTS pact_private.guard_public_revision();
DROP FUNCTION IF EXISTS pact_private.guard_applied_move();
DROP FUNCTION IF EXISTS pact_private.guard_season_revision();

COMMIT;
