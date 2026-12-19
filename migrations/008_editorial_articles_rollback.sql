-- Remove editorial publishing. Do not run against production from this PR.

BEGIN;

DROP FUNCTION IF EXISTS public.editorial_admin_ping();
DROP FUNCTION IF EXISTS public.editorial_set_status(text, text);
DROP FUNCTION IF EXISTS public.editorial_admin_queue();
DROP FUNCTION IF EXISTS public.published_editorial_article(text);
DROP FUNCTION IF EXISTS public.published_editorial_articles(text);
DROP FUNCTION IF EXISTS public.editorial_journalists();
DROP FUNCTION IF EXISTS pact_private.editorial_article_json(pact_private.editorial_articles, pact_private.editorial_journalists);
DROP TABLE IF EXISTS pact_private.editorial_articles;
DROP TABLE IF EXISTS pact_private.editorial_settings;
DROP TABLE IF EXISTS pact_private.editorial_journalists;

COMMIT;
