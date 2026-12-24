-- Removes only Game Night's record of its posts. Clear GAME_NIGHT_CHANNEL first. Posts already in Discord stay there.
BEGIN;
DROP TABLE IF EXISTS pact_private.game_night_posts;
COMMIT;
