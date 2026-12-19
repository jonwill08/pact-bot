-- Pact Network editorial articles and journalist bios.
-- Apply after 007_site_admin.sql. Do not apply this file to production from this PR.
-- Public visitors read only published rows through RPCs. Generation stays in PactBot.

BEGIN;

DO $$
BEGIN
    IF to_regclass('pact_private.bot_state') IS NULL THEN
        RAISE EXCEPTION '001_bot_state.sql must be applied first';
    END IF;
    IF to_regprocedure('pact_private.my_pact_is_admin()') IS NULL THEN
        RAISE EXCEPTION '007_site_admin.sql must be applied first';
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS pact_private.editorial_journalists (
    journalist_id text PRIMARY KEY CHECK (journalist_id ~ '^[a-z0-9-]+$' AND length(journalist_id) BETWEEN 3 AND 40),
    display_name text NOT NULL CHECK (length(display_name) BETWEEN 1 AND 80 AND display_name = btrim(display_name) AND display_name !~ '[[:cntrl:]]'),
    desk text NOT NULL CHECK (desk IN ('insider', 'analyst', 'hater', 'historian', 'reporter')),
    column_name text NOT NULL CHECK (length(column_name) BETWEEN 1 AND 40),
    title text NOT NULL CHECK (length(title) BETWEEN 1 AND 40),
    bio text NOT NULL CHECK (length(bio) BETWEEN 1 AND 400 AND bio !~ '[[:cntrl:]]'),
    avatar_slug text NOT NULL CHECK (avatar_slug ~ '^[a-z0-9-]+$')
);

CREATE TABLE IF NOT EXISTS pact_private.editorial_settings (
    key text PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 40),
    value jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS pact_private.editorial_articles (
    article_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    slug text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9-]+$' AND length(slug) BETWEEN 3 AND 80),
    journalist_id text NOT NULL REFERENCES pact_private.editorial_journalists (journalist_id),
    season text NOT NULL CHECK (season ~ '^s[0-9]+$'),
    desk text NOT NULL CHECK (desk IN ('insider', 'analyst', 'hater', 'historian', 'reporter')),
    headline text NOT NULL CHECK (length(headline) BETWEEN 1 AND 160 AND headline = btrim(headline) AND headline !~ '[[:cntrl:]]'),
    dek text NOT NULL CHECK (length(dek) BETWEEN 1 AND 400 AND dek = btrim(dek) AND dek !~ '[[:cntrl:]]'),
    body text NOT NULL CHECK (length(body) BETWEEN 1 AND 20000 AND body !~ E'[\\x00-\\x08\\x0B\\x0C\\x0E-\\x1F]'),
    paragraphs jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(paragraphs) = 'array'),
    related_players text[] NOT NULL DEFAULT '{}',
    related_teams text[] NOT NULL DEFAULT '{}',
    related_games text[] NOT NULL DEFAULT '{}',
    source_event_ids text[] NOT NULL DEFAULT '{}',
    league_revision bigint CHECK (league_revision IS NULL OR league_revision >= 0),
    sample_size_note text NOT NULL DEFAULT '' CHECK (length(sample_size_note) <= 400 AND sample_size_note !~ '[[:cntrl:]]'),
    grounding jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(grounding) = 'object'),
    fact_hash text NOT NULL CHECK (length(fact_hash) BETWEEN 8 AND 64),
    status text NOT NULL CHECK (status IN ('draft', 'review', 'published', 'retracted')),
    auto_generated boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz,
    retracted_at timestamptz,
    CHECK (status <> 'published' OR published_at IS NOT NULL),
    UNIQUE (journalist_id, fact_hash)
);

CREATE INDEX IF NOT EXISTS editorial_articles_status_season_idx
    ON pact_private.editorial_articles (status, season, published_at DESC)
    WHERE status = 'published';

CREATE INDEX IF NOT EXISTS editorial_articles_journalist_idx
    ON pact_private.editorial_articles (journalist_id, status);

ALTER TABLE pact_private.editorial_journalists ENABLE ROW LEVEL SECURITY;
ALTER TABLE pact_private.editorial_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE pact_private.editorial_articles ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON pact_private.editorial_journalists FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON pact_private.editorial_settings FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON pact_private.editorial_articles FROM PUBLIC, anon, authenticated, service_role;

INSERT INTO pact_private.editorial_settings (key, value) VALUES
    ('auto_generate', jsonb_build_object('enabled', false)),
    ('auto_publish', jsonb_build_object('enabled', false))
ON CONFLICT (key) DO NOTHING;

INSERT INTO pact_private.editorial_journalists
    (journalist_id, display_name, desk, column_name, title, bio, avatar_slug)
VALUES
    ('reed-callaway', 'Reed Callaway', 'insider', 'The Wire', 'Insider',
     'Reed Callaway covers posted signings, trades, and roster sheets. If it is not on a verified log, it is not in The Wire.',
     'reed-callaway'),
    ('sable-quinton', 'Sable Quinton', 'analyst', 'The Tape', 'Analyst',
     'Sable Quinton writes from calculated box-score numbers. Every claim carries a sample size, and unofficial stats stay off the page.',
     'sable-quinton'),
    ('dax-bramble', 'Dax Bramble', 'hater', 'The Bleachers', 'Hater',
     'Dax Bramble is basketball trash talk only: play, records, and posted moves. Real life stays out of The Bleachers.',
     'dax-bramble'),
    ('ione-march', 'Ione March', 'historian', 'The Archive', 'Historian',
     'Ione March keeps the ledger: championships, records, and career context drawn only from seasons that already have results.',
     'ione-march'),
    ('tess-harlan', 'Tess Harlan', 'reporter', 'The Desk', 'Reporter',
     'Tess Harlan files recaps and title stories from verified box scores. If a game is not logged, Tess waits.',
     'tess-harlan')
ON CONFLICT (journalist_id) DO NOTHING;

CREATE OR REPLACE FUNCTION pact_private.editorial_article_json(a pact_private.editorial_articles, j pact_private.editorial_journalists)
RETURNS jsonb
LANGUAGE sql
STABLE
AS $$
    SELECT jsonb_build_object(
        'id', a.slug,
        'article_id', a.article_id,
        'headline', a.headline,
        'summary', a.dek,
        'body', a.body,
        'paragraphs', a.paragraphs,
        'category', CASE a.desk
            WHEN 'insider' THEN 'transaction'
            WHEN 'analyst' THEN 'record'
            WHEN 'hater' THEN 'transaction'
            WHEN 'historian' THEN 'record'
            ELSE 'game'
        END,
        'kind', 'editorial',
        'season', a.season,
        'publishedAt', to_char(a.published_at AT TIME ZONE 'America/New_York', 'Mon FMDD · FMHH12:MI AM'),
        'published_at', a.published_at,
        'relatedPlayers', to_jsonb(a.related_players),
        'relatedTeams', to_jsonb(a.related_teams),
        'relatedGames', to_jsonb(a.related_games),
        'sourceEventIds', to_jsonb(a.source_event_ids),
        'leagueRevision', a.league_revision,
        'sampleSize', a.sample_size_note,
        'status', a.status,
        'author', j.display_name,
        'authorId', j.journalist_id,
        'authorDesk', j.desk,
        'authorColumn', j.column_name,
        'authorTitle', j.title,
        'authorBio', j.bio,
        'authorAvatar', j.avatar_slug
    );
$$;

CREATE OR REPLACE FUNCTION public.editorial_journalists()
RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT coalesce(jsonb_agg(jsonb_build_object(
        'id', j.journalist_id,
        'name', j.display_name,
        'desk', j.desk,
        'column', j.column_name,
        'title', j.title,
        'bio', j.bio,
        'avatar', j.avatar_slug
    ) ORDER BY j.display_name), '[]'::jsonb)
    FROM pact_private.editorial_journalists j;
$$;

CREATE OR REPLACE FUNCTION public.published_editorial_articles(p_season text DEFAULT NULL)
RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT coalesce(jsonb_agg(pact_private.editorial_article_json(a, j) ORDER BY a.published_at DESC, a.slug), '[]'::jsonb)
    FROM pact_private.editorial_articles a
    JOIN pact_private.editorial_journalists j ON j.journalist_id = a.journalist_id
    WHERE a.status = 'published' AND a.published_at IS NOT NULL
      AND (p_season IS NULL OR a.season = p_season);
$$;

CREATE OR REPLACE FUNCTION public.published_editorial_article(p_slug text)
RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT coalesce(pact_private.editorial_article_json(a, j), 'null'::jsonb)
    FROM pact_private.editorial_articles a
    JOIN pact_private.editorial_journalists j ON j.journalist_id = a.journalist_id
    WHERE a.slug = p_slug AND a.status = 'published' AND a.published_at IS NOT NULL;
$$;

CREATE OR REPLACE FUNCTION public.editorial_admin_queue()
RETURNS jsonb
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    IF auth.uid() IS NULL OR NOT pact_private.my_pact_is_admin() THEN
        RAISE EXCEPTION 'League admin required';
    END IF;
    RETURN coalesce((
        SELECT jsonb_agg(pact_private.editorial_article_json(a, j) || jsonb_build_object(
            'factHash', a.fact_hash,
            'grounding', a.grounding,
            'autoGenerated', a.auto_generated,
            'createdAt', a.created_at,
            'updatedAt', a.updated_at
        ) ORDER BY a.created_at DESC, a.slug)
        FROM pact_private.editorial_articles a
        JOIN pact_private.editorial_journalists j ON j.journalist_id = a.journalist_id
    ), '[]'::jsonb);
END;
$$;

CREATE OR REPLACE FUNCTION public.editorial_set_status(p_slug text, p_status text)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    row pact_private.editorial_articles;
    writer pact_private.editorial_journalists;
BEGIN
    IF auth.uid() IS NULL OR NOT pact_private.my_pact_is_admin() THEN
        RAISE EXCEPTION 'League admin required';
    END IF;
    IF p_status NOT IN ('review', 'published', 'retracted') THEN
        RAISE EXCEPTION 'Invalid status';
    END IF;
    IF p_status = 'published' THEN
        UPDATE pact_private.editorial_articles
           SET status = 'published',
               updated_at = now(),
               published_at = coalesce(published_at, now()),
               retracted_at = NULL
         WHERE slug = p_slug AND status IN ('draft', 'review', 'published')
         RETURNING * INTO row;
    ELSIF p_status = 'retracted' THEN
        UPDATE pact_private.editorial_articles
           SET status = 'retracted',
               updated_at = now(),
               retracted_at = now()
         WHERE slug = p_slug AND status = 'published'
         RETURNING * INTO row;
    ELSE
        UPDATE pact_private.editorial_articles
           SET status = 'review',
               updated_at = now()
         WHERE slug = p_slug AND status IN ('draft', 'review')
         RETURNING * INTO row;
    END IF;
    IF row.article_id IS NULL THEN
        RAISE EXCEPTION 'Article not found or status change not allowed';
    END IF;
    SELECT * INTO writer FROM pact_private.editorial_journalists WHERE journalist_id = row.journalist_id;
    RETURN pact_private.editorial_article_json(row, writer);
END;
$$;

CREATE OR REPLACE FUNCTION public.editorial_admin_ping()
RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT jsonb_build_object('ok', auth.uid() IS NOT NULL AND pact_private.my_pact_is_admin());
$$;

REVOKE ALL ON FUNCTION pact_private.editorial_article_json(pact_private.editorial_articles, pact_private.editorial_journalists) FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.editorial_journalists() FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.published_editorial_articles(text) FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.published_editorial_article(text) FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.editorial_admin_queue() FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.editorial_set_status(text, text) FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.editorial_admin_ping() FROM PUBLIC, anon, authenticated, service_role;

GRANT EXECUTE ON FUNCTION public.editorial_journalists() TO anon, authenticated;
GRANT EXECUTE ON FUNCTION public.published_editorial_articles(text) TO anon, authenticated;
GRANT EXECUTE ON FUNCTION public.published_editorial_article(text) TO anon, authenticated;
GRANT EXECUTE ON FUNCTION public.editorial_admin_queue() TO authenticated;
GRANT EXECUTE ON FUNCTION public.editorial_set_status(text, text) TO authenticated;
GRANT EXECUTE ON FUNCTION public.editorial_admin_ping() TO authenticated;

COMMIT;
