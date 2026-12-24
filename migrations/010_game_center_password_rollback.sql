-- Removes only the game passwords. Go back to the bot version before them first: the newer one needs this column.
BEGIN;
ALTER TABLE pact_private.game_center_ready DROP COLUMN IF EXISTS password;
COMMIT;
