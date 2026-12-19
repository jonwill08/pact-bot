-- Local rollback for 003_database_moves.sql. Leaves 001 and 002 in place.
-- Do not run against production from this PR.

BEGIN;

ALTER TABLE IF EXISTS pact_private.league_outbox
    DROP COLUMN IF EXISTS last_attempt_at,
    DROP COLUMN IF EXISTS delivery_attempts;

COMMIT;
