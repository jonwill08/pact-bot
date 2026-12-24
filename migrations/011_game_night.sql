-- Game Night: which preview and review posts PactBot has made for each Game Center booking. Apply after
-- 010_game_center_password.sql, and before the bot version that uses it. Undo with 011_game_night_rollback.sql.
--
-- Private. It holds where each post is and what it last showed, so a restart can't post twice. Nothing reads it but the bot.
BEGIN;

CREATE TABLE pact_private.game_night_posts (
    booking_id uuid NOT NULL REFERENCES pact_private.game_center_bookings (booking_id) ON DELETE CASCADE,
    game_id integer NOT NULL DEFAULT 0 CHECK (game_id >= 0),  -- 0 is the preview
    season text NOT NULL,
    seq bigint GENERATED ALWAYS AS IDENTITY,                   -- the order reviews were made in
    channel_id text NOT NULL,
    message_id text,
    tried_at timestamptz,                                      -- when the last send began; set with no message_id = look before sending again
    title text NOT NULL DEFAULT '',                            -- that send's title, to recognise it by
    shown text NOT NULL DEFAULT '',                            -- fingerprint of what Discord shows
    facts text NOT NULL DEFAULT '',                            -- fingerprint of the approved box score behind a review
    corrected boolean NOT NULL DEFAULT false,                  -- the box score changed after it was posted
    error text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (booking_id, game_id)
);

DO $$
DECLARE
    role_name text;
BEGIN
    REVOKE ALL ON pact_private.game_night_posts FROM PUBLIC;
    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('REVOKE ALL ON pact_private.game_night_posts FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON SEQUENCE pact_private.game_night_posts_seq_seq FROM %I', role_name);
        END IF;
    END LOOP;
END $$;

COMMIT;
