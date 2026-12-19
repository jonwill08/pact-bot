-- B3 database-backed moves. Apply only after 002_league_schema.sql.
-- Do not apply this file to production from this PR.
-- Adds outbox retry columns. Live GitHub league writes stay the default.

BEGIN;

ALTER TABLE pact_private.league_outbox
    ADD COLUMN IF NOT EXISTS delivery_attempts integer NOT NULL DEFAULT 0
        CHECK (delivery_attempts >= 0),
    ADD COLUMN IF NOT EXISTS last_attempt_at timestamptz;

COMMIT;
