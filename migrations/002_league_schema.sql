-- League schema and public read contract. Separate from pact_private.bot_state.
-- Apply only after 001_bot_state.sql. Do not apply this file to production from this PR.
-- Raw league rows stay private. Public reads use league_snapshots and league_revisions only.

BEGIN;

CREATE SCHEMA IF NOT EXISTS pact_private;
REVOKE ALL ON SCHEMA pact_private FROM PUBLIC;

CREATE TABLE IF NOT EXISTS pact_private.players (
    player_id text PRIMARY KEY,
    gamertag text NOT NULL,
    display_name text,
    UNIQUE (gamertag)
);

CREATE TABLE IF NOT EXISTS pact_private.player_aliases (
    alias text PRIMARY KEY,
    alias_norm text NOT NULL UNIQUE,
    player_id text NOT NULL REFERENCES pact_private.players (player_id)
);

-- Discord identity mappings stay here. Never copied into public projections.
CREATE TABLE IF NOT EXISTS pact_private.identity_links (
    player_id text NOT NULL REFERENCES pact_private.players (player_id),
    discord_id text NOT NULL UNIQUE,
    source text,
    PRIMARY KEY (player_id, discord_id)
);

CREATE TABLE IF NOT EXISTS pact_private.seasons (
    season text PRIMARY KEY CHECK (season ~ '^s[0-9]+$'),
    status text NOT NULL DEFAULT 'in_progress',
    published boolean NOT NULL DEFAULT false,
    schema_version integer NOT NULL DEFAULT 1 CHECK (schema_version > 0),
    revision bigint NOT NULL DEFAULT 0 CHECK (revision >= 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS pact_private.teams (
    team_id text PRIMARY KEY,
    name text NOT NULL
);

CREATE TABLE IF NOT EXISTS pact_private.team_seasons (
    season text NOT NULL REFERENCES pact_private.seasons (season),
    team_id text NOT NULL REFERENCES pact_private.teams (team_id),
    name text NOT NULL,
    cap integer,
    used integer,
    captain_player_id text REFERENCES pact_private.players (player_id),
    captain_gamertag text,
    PRIMARY KEY (season, team_id)
);

CREATE TABLE IF NOT EXISTS pact_private.contracts (
    contract_id text PRIMARY KEY,
    season text NOT NULL,
    player_id text NOT NULL REFERENCES pact_private.players (player_id),
    team_id text NOT NULL,
    years_left integer,
    status text NOT NULL CHECK (status IN (
        'active', 'reserve', 'benched', 'pending', 'released', 'cut', 'traded', 'gone', 'retired'
    )),
    option_type text CHECK (option_type IS NULL OR option_type IN ('player', 'team')),
    no_trade boolean,
    guaranteed_starter boolean,
    reserve boolean,
    roster_status text CHECK (roster_status IS NULL OR roster_status IN ('roster', 'bench', 'inactive', 'gone')),
    bench_status text CHECK (bench_status IS NULL OR bench_status IN ('active', 'commissioner_benched')),
    prior_team_id text REFERENCES pact_private.teams (team_id),
    unresolved_flags text[] NOT NULL DEFAULT '{}',
    UNIQUE (season, player_id),
    FOREIGN KEY (season, team_id) REFERENCES pact_private.team_seasons (season, team_id)
);

CREATE TABLE IF NOT EXISTS pact_private.availability (
    season text NOT NULL REFERENCES pact_private.seasons (season),
    player_id text NOT NULL REFERENCES pact_private.players (player_id),
    status text NOT NULL CHECK (status IN ('available', 'signed', 'retired', 'withheld', 'unknown')),
    prior_team_id text REFERENCES pact_private.teams (team_id),
    unresolved_flags text[] NOT NULL DEFAULT '{}',
    PRIMARY KEY (season, player_id)
);

CREATE TABLE IF NOT EXISTS pact_private.moves (
    proposal_id text PRIMARY KEY,
    season text NOT NULL REFERENCES pact_private.seasons (season),
    public_id text NOT NULL,
    kind text NOT NULL,
    player_id text REFERENCES pact_private.players (player_id),
    team_id text REFERENCES pact_private.teams (team_id),
    occurred_on date,
    display_date text,
    display_text text,
    display_note text,
    applied boolean NOT NULL DEFAULT false,
    unresolved_flags text[] NOT NULL DEFAULT '{}',
    raw_record jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(raw_record) = 'object'),
    approval_note text,
    channel_id text,
    UNIQUE (season, public_id)
);

-- Applied proposal IDs are unique, so a move cannot be recorded as applied twice.
CREATE TABLE IF NOT EXISTS pact_private.applied_moves (
    proposal_id text PRIMARY KEY REFERENCES pact_private.moves (proposal_id),
    season text NOT NULL REFERENCES pact_private.seasons (season),
    applied_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS pact_private.unresolved_cases (
    case_id text PRIMARY KEY,
    season text NOT NULL REFERENCES pact_private.seasons (season),
    subject text,
    flags text[] NOT NULL,
    private_note text
);

-- Post-commit delivery. Payload is season and revision only; never a full snapshot.
CREATE TABLE IF NOT EXISTS pact_private.league_outbox (
    outbox_id bigserial PRIMARY KEY,
    season text NOT NULL REFERENCES pact_private.seasons (season),
    revision bigint NOT NULL CHECK (revision > 0),
    event_kind text NOT NULL,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    delivered_at timestamptz,
    UNIQUE (season, revision, event_kind)
);

CREATE OR REPLACE FUNCTION pact_private.guard_season_revision()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pact_private, pg_temp
AS $$
BEGIN
    IF NEW.revision < OLD.revision THEN
        RAISE EXCEPTION 'season revision cannot decrease';
    END IF;
    IF NEW.revision > OLD.revision + 1 THEN
        RAISE EXCEPTION 'season revision must increase by one accepted change';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS seasons_revision_guard ON pact_private.seasons;
CREATE TRIGGER seasons_revision_guard
    BEFORE UPDATE OF revision ON pact_private.seasons
    FOR EACH ROW
    EXECUTE FUNCTION pact_private.guard_season_revision();

CREATE OR REPLACE FUNCTION pact_private.guard_applied_move()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pact_private, pg_temp
AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND OLD.applied AND NOT NEW.applied THEN
        RAISE EXCEPTION 'applied proposal cannot be unmarked';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS moves_applied_guard ON pact_private.moves;
CREATE TRIGGER moves_applied_guard
    BEFORE UPDATE OF applied ON pact_private.moves
    FOR EACH ROW
    EXECUTE FUNCTION pact_private.guard_applied_move();

CREATE TABLE IF NOT EXISTS public.league_snapshots (
    schema_version integer NOT NULL CHECK (schema_version > 0),
    season text PRIMARY KEY CHECK (season ~ '^s[0-9]+$'),
    revision bigint NOT NULL CHECK (revision > 0),
    updated_at timestamptz NOT NULL,
    teams jsonb NOT NULL CHECK (jsonb_typeof(teams) = 'array'),
    contracts jsonb NOT NULL CHECK (jsonb_typeof(contracts) = 'array'),
    free_agents jsonb NOT NULL CHECK (jsonb_typeof(free_agents) = 'array'),
    transactions jsonb NOT NULL CHECK (jsonb_typeof(transactions) = 'array')
);

-- Small public signal for Realtime invalidation. No snapshot body.
CREATE TABLE IF NOT EXISTS public.league_revisions (
    season text PRIMARY KEY CHECK (season ~ '^s[0-9]+$'),
    revision bigint NOT NULL CHECK (revision > 0),
    updated_at timestamptz NOT NULL
);

CREATE OR REPLACE FUNCTION pact_private.guard_public_revision()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.revision <= OLD.revision THEN
        RAISE EXCEPTION 'public revision must increase';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS league_snapshots_revision_guard ON public.league_snapshots;
CREATE TRIGGER league_snapshots_revision_guard
    BEFORE UPDATE OF revision ON public.league_snapshots
    FOR EACH ROW
    EXECUTE FUNCTION pact_private.guard_public_revision();

DROP TRIGGER IF EXISTS league_revisions_revision_guard ON public.league_revisions;
CREATE TRIGGER league_revisions_revision_guard
    BEFORE UPDATE OF revision ON public.league_revisions
    FOR EACH ROW
    EXECUTE FUNCTION pact_private.guard_public_revision();

CREATE OR REPLACE FUNCTION pact_private.publish_league_snapshot(p_season text)
RETURNS bigint
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pact_private, public, pg_temp
AS $$
DECLARE
    next_revision bigint;
    published_at timestamptz;
    schema_ver integer;
    team_rows jsonb;
    contract_rows jsonb;
    free_agent_rows jsonb;
    transaction_rows jsonb;
BEGIN
    SELECT schema_version INTO schema_ver
    FROM pact_private.seasons
    WHERE season = p_season AND published
    FOR UPDATE;
    IF schema_ver IS NULL THEN
        RAISE EXCEPTION 'season is not published';
    END IF;

    UPDATE pact_private.seasons
    SET revision = revision + 1,
        updated_at = now()
    WHERE season = p_season
    RETURNING revision, updated_at INTO next_revision, published_at;

    SELECT coalesce(jsonb_agg(jsonb_build_object(
        'id', ts.team_id,
        'name', ts.name,
        'cap', ts.cap,
        'used', ts.used,
        'captain_player_id', ts.captain_player_id,
        'captain_gamertag', ts.captain_gamertag
    ) ORDER BY ts.team_id), '[]'::jsonb)
    INTO team_rows
    FROM pact_private.team_seasons ts
    WHERE ts.season = p_season;

    SELECT coalesce(jsonb_agg(jsonb_build_object(
        'player_id', c.player_id,
        'gamertag', p.gamertag,
        'display_name', p.display_name,
        'team_id', c.team_id,
        'years_left', c.years_left,
        'status', c.status,
        'option', c.option_type,
        'no_trade', c.no_trade,
        'guaranteed_starter', c.guaranteed_starter,
        'reserve', c.reserve,
        'roster_status', c.roster_status,
        'bench_status', c.bench_status,
        'prior_team_id', c.prior_team_id,
        'availability', a.status,
        'unresolved', to_jsonb(c.unresolved_flags)
    ) ORDER BY c.player_id), '[]'::jsonb)
    INTO contract_rows
    FROM pact_private.contracts c
    JOIN pact_private.players p ON p.player_id = c.player_id
    LEFT JOIN pact_private.availability a
        ON a.season = c.season AND a.player_id = c.player_id
    WHERE c.season = p_season
      AND c.status IN ('active', 'reserve', 'benched', 'pending');

    SELECT coalesce(jsonb_agg(jsonb_build_object(
        'player_id', a.player_id,
        'gamertag', p.gamertag,
        'display_name', p.display_name,
        'availability', a.status,
        'prior_team_id', a.prior_team_id,
        'unresolved', to_jsonb(a.unresolved_flags)
    ) ORDER BY a.player_id), '[]'::jsonb)
    INTO free_agent_rows
    FROM pact_private.availability a
    JOIN pact_private.players p ON p.player_id = a.player_id
    WHERE a.season = p_season
      AND a.status = 'available';

    SELECT coalesce(jsonb_agg(jsonb_build_object(
        'id', m.public_id,
        'kind', m.kind,
        'player_id', m.player_id,
        'team_id', m.team_id,
        'date', m.occurred_on,
        'display_date', m.display_date,
        'display', m.display_text,
        'note', m.display_note,
        'unresolved', to_jsonb(m.unresolved_flags)
    ) ORDER BY m.public_id), '[]'::jsonb)
    INTO transaction_rows
    FROM pact_private.moves m
    WHERE m.season = p_season
      AND m.applied;

    INSERT INTO public.league_snapshots (
        schema_version, season, revision, updated_at, teams, contracts, free_agents, transactions
    ) VALUES (
        schema_ver, p_season, next_revision, published_at,
        team_rows, contract_rows, free_agent_rows, transaction_rows
    )
    ON CONFLICT (season) DO UPDATE SET
        schema_version = EXCLUDED.schema_version,
        revision = EXCLUDED.revision,
        updated_at = EXCLUDED.updated_at,
        teams = EXCLUDED.teams,
        contracts = EXCLUDED.contracts,
        free_agents = EXCLUDED.free_agents,
        transactions = EXCLUDED.transactions;

    INSERT INTO public.league_revisions (season, revision, updated_at)
    VALUES (p_season, next_revision, published_at)
    ON CONFLICT (season) DO UPDATE SET
        revision = EXCLUDED.revision,
        updated_at = EXCLUDED.updated_at;

    INSERT INTO pact_private.league_outbox (season, revision, event_kind, payload)
    VALUES (
        p_season,
        next_revision,
        'revision',
        jsonb_build_object('season', p_season, 'revision', next_revision)
    );

    RETURN next_revision;
END;
$$;

REVOKE ALL ON ALL TABLES IN SCHEMA pact_private FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA pact_private FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA pact_private FROM PUBLIC;
REVOKE ALL ON public.league_snapshots FROM PUBLIC;
REVOKE ALL ON public.league_revisions FROM PUBLIC;

ALTER TABLE public.league_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.league_revisions ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE
    role_name text;
    tbl text;
    readers text := '';
BEGIN
    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('REVOKE ALL ON SCHEMA pact_private FROM %I', role_name);
            FOREACH tbl IN ARRAY ARRAY[
                'bot_state', 'players', 'player_aliases', 'identity_links', 'seasons',
                'teams', 'team_seasons', 'contracts', 'availability', 'moves',
                'applied_moves', 'unresolved_cases', 'league_outbox'
            ] LOOP
                IF to_regclass('pact_private.' || tbl) IS NOT NULL THEN
                    EXECUTE format('REVOKE ALL ON pact_private.%I FROM %I', tbl, role_name);
                END IF;
            END LOOP;
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA pact_private FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA pact_private FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON public.league_snapshots FROM %I', role_name);
            EXECUTE format('REVOKE ALL ON public.league_revisions FROM %I', role_name);
        END IF;
    END LOOP;

    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('GRANT USAGE ON SCHEMA public TO %I', role_name);
            EXECUTE format('GRANT SELECT ON public.league_snapshots TO %I', role_name);
            EXECUTE format('GRANT SELECT ON public.league_revisions TO %I', role_name);
            readers := readers || CASE WHEN readers = '' THEN '' ELSE ', ' END || quote_ident(role_name);
        END IF;
    END LOOP;

    DROP POLICY IF EXISTS league_snapshots_public_read ON public.league_snapshots;
    DROP POLICY IF EXISTS league_revisions_public_read ON public.league_revisions;
    IF readers <> '' THEN
        EXECUTE 'CREATE POLICY league_snapshots_public_read ON public.league_snapshots FOR SELECT TO '
            || readers || ' USING (true)';
        EXECUTE 'CREATE POLICY league_revisions_public_read ON public.league_revisions FOR SELECT TO '
            || readers || ' USING (true)';
    END IF;
END $$;

COMMIT;
