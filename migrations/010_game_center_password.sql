-- Game Center: the lobby password the ready captain shares with the captain they book. Apply after 009_game_center.sql,
-- and before the bot version that uses it. Undo with 010_game_center_password_rollback.sql.
--
-- It is never on the public board or in game_center_events, and it is blanked as soon as the matchup stops being played.
BEGIN;
ALTER TABLE pact_private.game_center_ready
    ADD COLUMN password text NOT NULL DEFAULT '' CHECK (length(password) <= 50);
COMMIT;
