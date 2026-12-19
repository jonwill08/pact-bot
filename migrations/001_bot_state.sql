BEGIN;
CREATE SCHEMA IF NOT EXISTS pact_private;
REVOKE ALL ON SCHEMA pact_private FROM PUBLIC;
CREATE TABLE IF NOT EXISTS pact_private.bot_state (
    name text PRIMARY KEY,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    revision bigint NOT NULL DEFAULT 1 CHECK (revision > 0)
);
REVOKE ALL ON pact_private.bot_state FROM PUBLIC;
DO $$
DECLARE role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('REVOKE ALL ON SCHEMA pact_private FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON pact_private.bot_state FROM %I', role_name);
        END IF;
    END LOOP;
END $$;
COMMIT;
