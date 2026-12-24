-- Game Center: ready posts, challenges, bookings and the public board. Apply after 004_my_pact_auth.sql.
-- Do not apply this file to production from its pull request. It only adds objects; contracts, moves, games,
-- standings and bot_state are not changed. Undo with 009_game_center_rollback.sql.
--
-- PactBot is the only writer. The site reads public.game_center_board(), which holds team names, times, counts and
-- game ids. Discord accounts, reasons and review notes stay in pact_private.

BEGIN;

DO $$
BEGIN
    IF to_regclass('pact_private.team_seasons') IS NULL THEN
        RAISE EXCEPTION '002_league_schema.sql must be applied first';
    END IF;
    IF to_regprocedure('pact_private.my_pact_account_gamertag(text)') IS NULL THEN
        RAISE EXCEPTION '004_my_pact_auth.sql must be applied first';
    END IF;
END $$;

-- One row per competition an admin has set up. At most one is enabled.
CREATE TABLE pact_private.game_center_settings (
    season text PRIMARY KEY REFERENCES pact_private.seasons (season),
    games_per_pair integer NOT NULL CHECK (games_per_pair BETWEEN 1 AND 6),
    deadline date,
    board_channel_id text NOT NULL,
    results_channel_id text NOT NULL,
    board_url text NOT NULL CHECK (board_url LIKE 'https://discord.com/channels/%'),
    enabled boolean NOT NULL DEFAULT false,
    -- A test uses game_center_testers instead of the real captains, stays off the public board, and is erased when it ends.
    testing boolean NOT NULL DEFAULT false,
    -- Why booking is unavailable ('' = it is available), and when approved games were last read.
    problem text NOT NULL DEFAULT 'not_checked',
    games_read_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by text NOT NULL
);
CREATE UNIQUE INDEX game_center_one_enabled ON pact_private.game_center_settings (enabled) WHERE enabled;

-- Who stands in for each team's captain during a test. The real captains in team_seasons are never changed.
CREATE TABLE pact_private.game_center_testers (
    season text NOT NULL REFERENCES pact_private.game_center_settings (season) ON DELETE CASCADE,
    team_id text NOT NULL,
    discord_id text NOT NULL,
    PRIMARY KEY (season, team_id),
    UNIQUE (season, discord_id),
    FOREIGN KEY (season, team_id) REFERENCES pact_private.team_seasons (season, team_id)
);

CREATE TABLE pact_private.game_center_ready (
    ready_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    season text NOT NULL REFERENCES pact_private.game_center_settings (season),
    team_id text NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'booked', 'cancelled', 'expired')),
    opened_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    -- The one Discord post. rev goes up with every change; posted_rev is the last one Discord shows.
    channel_id text NOT NULL,
    message_id text,
    rev integer NOT NULL DEFAULT 1,
    posted_rev integer NOT NULL DEFAULT 0,
    closed_note text NOT NULL DEFAULT '',
    FOREIGN KEY (season, team_id) REFERENCES pact_private.team_seasons (season, team_id)
);
CREATE UNIQUE INDEX game_center_one_open_ready ON pact_private.game_center_ready (season, team_id) WHERE status = 'open';

CREATE TABLE pact_private.game_center_challenges (
    challenge_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    ready_id uuid NOT NULL REFERENCES pact_private.game_center_ready (ready_id),
    season text NOT NULL,
    team_id text NOT NULL,
    games integer NOT NULL CHECK (games IN (1, 2)),
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'accepted', 'declined', 'expired', 'closed')),
    asked_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    FOREIGN KEY (season, team_id) REFERENCES pact_private.team_seasons (season, team_id)
);
CREATE UNIQUE INDEX game_center_one_open_challenge ON pact_private.game_center_challenges (ready_id, team_id) WHERE status = 'open';

CREATE TABLE pact_private.game_center_bookings (
    booking_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    -- One ready post can be booked once, and one challenge accepted once.
    ready_id uuid NOT NULL UNIQUE REFERENCES pact_private.game_center_ready (ready_id),
    challenge_id uuid NOT NULL UNIQUE REFERENCES pact_private.game_center_challenges (challenge_id),
    season text NOT NULL,
    team_a text NOT NULL,
    team_b text NOT NULL,
    games integer NOT NULL CHECK (games IN (1, 2)),
    released integer NOT NULL DEFAULT 0 CHECK (released BETWEEN 0 AND games),
    -- confirmed: agreed, still playing. pending: a captain says they're played. complete: every game is recorded or released.
    status text NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed', 'pending', 'complete', 'released')),
    prior_game_ids integer[] NOT NULL DEFAULT '{}',
    review_note text NOT NULL DEFAULT '',
    confirmed_at timestamptz NOT NULL DEFAULT now(),
    played_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (team_a < team_b),
    FOREIGN KEY (season, team_a) REFERENCES pact_private.team_seasons (season, team_id),
    FOREIGN KEY (season, team_b) REFERENCES pact_private.team_seasons (season, team_id)
);

-- The teams tied up right now. The primary key is what makes a second live booking for a team impossible.
CREATE TABLE pact_private.game_center_live_teams (
    season text NOT NULL,
    team_id text NOT NULL,
    booking_id uuid NOT NULL REFERENCES pact_private.game_center_bookings (booking_id),
    PRIMARY KEY (season, team_id)
);

-- Every approved regular-season game, copied from the site's games file. The primary key lets a game count once.
CREATE TABLE pact_private.game_center_games (
    season text NOT NULL REFERENCES pact_private.game_center_settings (season),
    game_id integer NOT NULL,
    team_a text NOT NULL,
    team_b text NOT NULL,
    score_a integer NOT NULL,
    score_b integer NOT NULL,
    played_on date,
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    -- When the screenshots behind the approval were posted. Null when that isn't known.
    posted_from timestamptz,
    posted_to timestamptz,
    booking_id uuid REFERENCES pact_private.game_center_bookings (booking_id),
    decision text CHECK (decision IN ('linked', 'outside', 'review')),
    decided_by text,
    gone boolean NOT NULL DEFAULT false,
    PRIMARY KEY (season, game_id),
    CHECK (team_a < team_b),
    CHECK ((decision IS NOT DISTINCT FROM 'linked') = (booking_id IS NOT NULL))
);
CREATE INDEX game_center_games_booking ON pact_private.game_center_games (booking_id);

-- Pings to send once each. dedupe_key stops a repeated click or a restart from sending one twice.
CREATE TABLE pact_private.game_center_notices (
    dedupe_key text PRIMARY KEY,
    ready_id uuid NOT NULL REFERENCES pact_private.game_center_ready (ready_id),
    challenge_id uuid REFERENCES pact_private.game_center_challenges (challenge_id),
    to_discord_ids text[] NOT NULL,
    body text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz,
    message_id text,
    removed_at timestamptz
);

-- Private history: who did what, and the reason for every release or admin fix.
CREATE TABLE pact_private.game_center_events (
    event_id bigserial PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    season text NOT NULL,
    kind text NOT NULL,
    actor text NOT NULL,
    ready_id uuid,
    booking_id uuid,
    detail jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(detail) = 'object')
);

-- Per pair: games left on the schedule, and how many of those are already reserved by a booking.
CREATE FUNCTION pact_private.game_center_pairs(p_season text)
RETURNS TABLE (team_a text, team_b text, played integer, remaining integer, reserved integer)
LANGUAGE sql
STABLE
SET search_path = ''
AS $$
    SELECT a.team_id, b.team_id, p.n::integer,
           greatest(0, s.games_per_pair - p.n)::integer,
           least(greatest(0, s.games_per_pair - p.n), r.n)::integer
    FROM pact_private.game_center_settings s
    JOIN pact_private.team_seasons a ON a.season = s.season
    JOIN pact_private.team_seasons b ON b.season = s.season AND a.team_id < b.team_id
    CROSS JOIN LATERAL (
        SELECT count(*) AS n FROM pact_private.game_center_games g
        WHERE g.season = s.season AND g.team_a = a.team_id AND g.team_b = b.team_id AND NOT g.gone
    ) p
    CROSS JOIN LATERAL (
        SELECT coalesce(sum(k.games - k.released - (
            SELECT count(*) FROM pact_private.game_center_games g WHERE g.booking_id = k.booking_id
        )), 0) AS n
        FROM pact_private.game_center_bookings k
        WHERE k.season = s.season AND k.team_a = a.team_id AND k.team_b = b.team_id
          AND k.status IN ('confirmed', 'pending')
    ) r
    WHERE s.season = p_season;
$$;

CREATE FUNCTION public.game_center_board()
RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    WITH s AS (SELECT * FROM pact_private.game_center_settings WHERE enabled AND NOT testing),
    b AS (
        SELECT k.status, k.confirmed_at, jsonb_build_object(
            'teams', jsonb_build_array(ta.name, tb.name),
            'games', k.games - k.released,
            'game_ids', (SELECT coalesce(jsonb_agg(g.game_id ORDER BY g.game_id), '[]'::jsonb)
                         FROM pact_private.game_center_games g WHERE g.booking_id = k.booking_id),
            'needs_admin', k.review_note <> '',
            'updated_at', k.updated_at) AS row
        FROM s
        JOIN pact_private.game_center_bookings k ON k.season = s.season AND k.status IN ('confirmed', 'pending')
        JOIN pact_private.team_seasons ta ON ta.season = k.season AND ta.team_id = k.team_a
        JOIN pact_private.team_seasons tb ON tb.season = k.season AND tb.team_id = k.team_b
    )
    SELECT jsonb_build_object('schema_version', 1, 'server_time', now(), 'enabled', EXISTS (SELECT 1 FROM s))
        || coalesce((SELECT jsonb_build_object(
            'season', s.season,
            'problem', s.problem,
            'games_read_at', s.games_read_at,
            'deadline', s.deadline,
            'board_url', s.board_url,
            'ready', CASE WHEN s.problem <> '' THEN '[]'::jsonb ELSE (
                SELECT coalesce(jsonb_agg(jsonb_build_object('team', t.name, 'until', r.expires_at) ORDER BY r.expires_at), '[]'::jsonb)
                FROM pact_private.game_center_ready r
                JOIN pact_private.team_seasons t ON t.season = r.season AND t.team_id = r.team_id
                WHERE r.season = s.season AND r.status = 'open' AND r.expires_at > now()) END,
            'confirmed', (SELECT coalesce(jsonb_agg(b.row ORDER BY b.confirmed_at), '[]'::jsonb) FROM b WHERE b.status = 'confirmed'),
            'awaiting', (SELECT coalesce(jsonb_agg(b.row ORDER BY b.confirmed_at), '[]'::jsonb) FROM b WHERE b.status = 'pending'),
            'remaining', (SELECT coalesce(jsonb_agg(jsonb_build_object(
                    'teams', jsonb_build_array(ta.name, tb.name), 'left', p.remaining, 'reserved', p.reserved) ORDER BY ta.name, tb.name), '[]'::jsonb)
                FROM pact_private.game_center_pairs(s.season) p
                JOIN pact_private.team_seasons ta ON ta.season = s.season AND ta.team_id = p.team_a
                JOIN pact_private.team_seasons tb ON tb.season = s.season AND tb.team_id = p.team_b
                WHERE p.remaining > 0)
        ) FROM s), '{}'::jsonb);
$$;

DO $$
DECLARE
    role_name text;
    item text;
BEGIN
    FOREACH item IN ARRAY ARRAY['settings', 'testers', 'ready', 'challenges', 'bookings', 'live_teams', 'games', 'notices', 'events'] LOOP
        EXECUTE format('REVOKE ALL ON pact_private.%I FROM PUBLIC', 'game_center_' || item);
    END LOOP;
    REVOKE ALL ON FUNCTION pact_private.game_center_pairs(text) FROM PUBLIC;
    REVOKE ALL ON FUNCTION public.game_center_board() FROM PUBLIC;
    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
            FOREACH item IN ARRAY ARRAY['settings', 'testers', 'ready', 'challenges', 'bookings', 'live_teams', 'games', 'notices', 'events'] LOOP
                EXECUTE format('REVOKE ALL ON pact_private.%I FROM %I', 'game_center_' || item, role_name);
            END LOOP;
            EXECUTE format('REVOKE ALL ON SEQUENCE pact_private.game_center_events_event_id_seq FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON FUNCTION pact_private.game_center_pairs(text) FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON FUNCTION public.game_center_board() FROM %I', role_name);
        END IF;
    END LOOP;
    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('GRANT EXECUTE ON FUNCTION public.game_center_board() TO %I', role_name);
        END IF;
    END LOOP;
END $$;

COMMIT;
