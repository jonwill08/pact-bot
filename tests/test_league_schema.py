"""B1 league schema: disposable local Postgres, synthetic fixtures, public read contract."""
import asyncio
import json
import socket
import subprocess
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[1]
MIG_001 = (ROOT / "migrations/001_bot_state.sql").read_text()
MIG_002 = (ROOT / "migrations/002_league_schema.sql").read_text()
MIG_002_DOWN = (ROOT / "migrations/002_league_schema_rollback.sql").read_text()
SNAPSHOT_FIXTURE = json.loads((ROOT / "tests/fixtures/league_snapshot_s4.json").read_text())
REVISION_FIXTURE = json.loads((ROOT / "tests/fixtures/league_revision_s4.json").read_text())

PUBLIC_SNAPSHOT_COLUMNS = (
    "schema_version", "season", "revision", "updated_at",
    "teams", "contracts", "free_agents", "transactions",
)
PUBLIC_REVISION_COLUMNS = ("season", "revision", "updated_at")
PRIVATE_TABLES = (
    "bot_state", "players", "player_aliases", "identity_links", "seasons",
    "teams", "team_seasons", "contracts", "availability", "moves",
    "applied_moves", "unresolved_cases", "league_outbox",
)
FORBIDDEN_PUBLIC_KEYS = {
    "channel_id", "approval_note", "raw_record", "discord_id", "identity",
    "memory", "private_note", "proposal_id", "alias", "links",
}
# Synthetic stand-ins only. Tests never print these values.
SYNTHETIC_IDENTITY = "synthetic-link-1"
SYNTHETIC_CHANNEL = "synthetic-channel-1"
SYNTHETIC_APPROVAL = "synthetic-approval-note"
SYNTHETIC_MEMORY = "synthetic-memory-note"
SYNTHETIC_RAW = {"source": "synthetic-raw"}


def _pg_binaries():
    pgserver = pytest.importorskip("pgserver")
    return Path(pgserver.__file__).parent / "pginstall" / "bin"


class LocalPostgres:
    def __enter__(self):
        binaries = _pg_binaries()
        self._folder = tempfile.TemporaryDirectory()
        folder = self._folder.name
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        subprocess.run(
            [binaries / "initdb", "-D", folder, "-A", "trust", "-U", "tester"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self._ctl = [binaries / "pg_ctl", "-D", folder]
        opts = f"-c listen_addresses=127.0.0.1 -c unix_socket_directories='' -p {port}"
        subprocess.run(
            self._ctl + ["-o", opts, "-l", str(Path(folder) / "log"), "start"],
            check=True, stdout=subprocess.DEVNULL,
        )
        self.uri = f"postgresql://tester@127.0.0.1:{port}/postgres"
        return self

    def __exit__(self, *exc):
        subprocess.run(self._ctl + ["stop"], check=True, stdout=subprocess.DEVNULL)
        self._folder.cleanup()


async def connect(uri):
    return await psycopg.AsyncConnection.connect(uri, autocommit=True)


async def apply_base(conn):
    await conn.execute("CREATE ROLE anon")
    await conn.execute("CREATE ROLE authenticated")
    await conn.execute("CREATE ROLE service_role")
    await conn.execute(MIG_001)
    await conn.execute(MIG_002)


async def seed_synthetic(conn):
    await conn.execute(
        "INSERT INTO pact_private.bot_state(name, payload) VALUES ('memory.json', %s::jsonb)",
        (json.dumps({"note": SYNTHETIC_MEMORY}),),
    )
    await conn.execute(
        "INSERT INTO pact_private.players(player_id, gamertag, display_name) VALUES "
        "('p1', 'DemoGuard', 'Demo Guard'), ('p2', 'DemoWing', NULL)"
    )
    await conn.execute(
        "INSERT INTO pact_private.player_aliases(alias, alias_norm, player_id) "
        "VALUES ('Demo Guard', 'demoguard', 'p1')"
    )
    await conn.execute(
        "INSERT INTO pact_private.identity_links(player_id, discord_id, source) "
        "VALUES ('p1', %s, 'synthetic')",
        (SYNTHETIC_IDENTITY,),
    )
    await conn.execute(
        "INSERT INTO pact_private.teams(team_id, name) VALUES ('t0', 'Prior'), ('t1', 'Demo')"
    )
    await conn.execute(
        "INSERT INTO pact_private.seasons(season, status, published, schema_version, revision, updated_at) "
        "VALUES ('s4', 'in_progress', true, 1, 41, '2026-12-18T21:00:00Z'), "
        "('s5', 'in_progress', false, 1, 0, now())"
    )
    await conn.execute(
        "INSERT INTO pact_private.team_seasons"
        "(season, team_id, name, cap, used, captain_player_id, captain_gamertag) "
        "VALUES ('s4', 't1', 'Demo', 12, 2, 'p1', 'DemoGuard')"
    )
    await conn.execute(
        "INSERT INTO pact_private.contracts("
        "contract_id, season, player_id, team_id, years_left, status, option_type, no_trade, "
        "guaranteed_starter, reserve, roster_status, bench_status, prior_team_id, unresolved_flags"
        ") VALUES ("
        "'c1', 's4', 'p1', 't1', 2, 'active', 'player', false, true, false, 'roster', NULL, 't0', "
        "ARRAY['pending_option_ruling'])"
    )
    await conn.execute(
        "INSERT INTO pact_private.availability(season, player_id, status, prior_team_id, unresolved_flags) "
        "VALUES ('s4', 'p1', 'signed', 't0', '{}'), ('s4', 'p2', 'available', NULL, '{}')"
    )
    await conn.execute(
        "INSERT INTO pact_private.moves("
        "proposal_id, season, public_id, kind, player_id, team_id, occurred_on, display_date, "
        "display_text, display_note, applied, unresolved_flags, raw_record, approval_note, channel_id"
        ") VALUES ("
        "'prop-42', 's4', 'tx42', 'sign', 'p1', 't1', '2026-12-18', 'Dec 18', "
        "'Demo signs DemoGuard', NULL, true, '{}', %s::jsonb, %s, %s)",
        (json.dumps(SYNTHETIC_RAW), SYNTHETIC_APPROVAL, SYNTHETIC_CHANNEL),
    )
    await conn.execute(
        "INSERT INTO pact_private.applied_moves(proposal_id, season) VALUES ('prop-42', 's4')"
    )
    await conn.execute(
        "INSERT INTO pact_private.unresolved_cases(case_id, season, subject, flags, private_note) "
        "VALUES ('case-1', 's4', 'p1', ARRAY['pending_option_ruling'], %s)",
        (SYNTHETIC_APPROVAL,),
    )


def as_public(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, list):
        return [as_public(v) for v in value]
    if isinstance(value, dict):
        return {k: as_public(v) for k, v in value.items()}
    return value


def snapshot_body(row):
    body = {key: as_public(row[key]) for key in PUBLIC_SNAPSHOT_COLUMNS}
    return body


async def fetch_dicts(conn, sql, params=None):
    cur = await conn.execute(sql, params)
    cols = [d.name for d in cur.description]
    return [dict(zip(cols, row)) for row in await cur.fetchall()]


async def expect_denied(conn, sql, params=None):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        await conn.execute(sql, params)


def walk_keys(value, found):
    if isinstance(value, dict):
        found.update(value)
        for item in value.values():
            walk_keys(item, found)
    elif isinstance(value, list):
        for item in value:
            walk_keys(item, found)


def test_migration_files_are_separate_from_bot_state():
    assert "CREATE TABLE IF NOT EXISTS pact_private.bot_state" not in MIG_002
    assert "ALTER TABLE pact_private.bot_state" not in MIG_002
    assert "league_snapshots" in MIG_002
    assert "league_revisions" in MIG_002
    assert SNAPSHOT_FIXTURE["season"] == "s4"
    assert SNAPSHOT_FIXTURE["revision"] == 42
    assert REVISION_FIXTURE == {
        "season": "s4", "revision": 42, "updated_at": SNAPSHOT_FIXTURE["updated_at"],
    }


def test_league_schema_read_contract():
    with LocalPostgres() as cluster:
        asyncio.run(exercise(cluster.uri))


async def exercise(uri):
    async with await connect(uri) as conn:
        await apply_base(conn)
        await seed_synthetic(conn)

        # bot_state from 001 is unchanged and still private.
        cur = await conn.execute("SELECT payload FROM pact_private.bot_state WHERE name='memory.json'")
        assert (await cur.fetchone())[0]["note"] == SYNTHETIC_MEMORY

        with pytest.raises(psycopg.errors.UniqueViolation):
            await conn.execute(
                "INSERT INTO pact_private.moves(proposal_id, season, public_id, kind) "
                "VALUES ('prop-42', 's4', 'tx99', 'sign')"
            )
        with pytest.raises(psycopg.errors.UniqueViolation):
            await conn.execute(
                "INSERT INTO pact_private.applied_moves(proposal_id, season) VALUES ('prop-42', 's4')"
            )

        cur = await conn.execute("SELECT pact_private.publish_league_snapshot('s4')")
        assert (await cur.fetchone())[0] == 42

        rows = await fetch_dicts(
            conn,
            "SELECT schema_version, season, revision, updated_at, teams, contracts, free_agents, transactions "
            "FROM public.league_snapshots WHERE season = %s",
            ("s4",),
        )
        assert len(rows) == 1
        published = snapshot_body(rows[0])
        expected = dict(SNAPSHOT_FIXTURE)
        expected["updated_at"] = published["updated_at"]
        assert published == expected

        rest = await fetch_dicts(
            conn,
            "SELECT coalesce(json_agg(row_to_json(s)), '[]'::json) AS body FROM ("
            "SELECT schema_version, season, revision, updated_at, teams, contracts, free_agents, transactions "
            "FROM public.league_snapshots WHERE season = 's4') s",
        )
        sample = rest[0]["body"]
        assert isinstance(sample, list) and len(sample) == 1

        revision_rows = await fetch_dicts(
            conn, "SELECT season, revision, updated_at FROM public.league_revisions WHERE season = 's4'"
        )
        assert len(revision_rows) == 1
        signal = {key: as_public(revision_rows[0][key]) for key in PUBLIC_REVISION_COLUMNS}
        assert signal["season"] == "s4" and signal["revision"] == 42

        outbox = await fetch_dicts(
            conn, "SELECT payload FROM pact_private.league_outbox WHERE season='s4' AND revision=42"
        )
        assert outbox[0]["payload"] == {"season": "s4", "revision": 42}

        public_keys = set()
        walk_keys(published, public_keys)
        assert not (public_keys & FORBIDDEN_PUBLIC_KEYS)
        blob = json.dumps(published)
        for marker in (SYNTHETIC_IDENTITY, SYNTHETIC_CHANNEL, SYNTHETIC_APPROVAL, SYNTHETIC_MEMORY, "synthetic-raw"):
            assert marker not in blob

        flags = await fetch_dicts(
            conn, "SELECT unresolved_flags FROM pact_private.contracts WHERE contract_id='c1'"
        )
        assert flags[0]["unresolved_flags"] == ["pending_option_ruling"]
        cases = await fetch_dicts(
            conn, "SELECT flags FROM pact_private.unresolved_cases WHERE case_id='case-1'"
        )
        assert cases[0]["flags"] == ["pending_option_ruling"]

        with pytest.raises(psycopg.errors.RaiseException, match="not published"):
            await conn.execute("SELECT pact_private.publish_league_snapshot('s5')")
        empty = await fetch_dicts(conn, "SELECT season FROM public.league_snapshots WHERE season='s5'")
        assert empty == []

        await conn.execute(
            "INSERT INTO pact_private.moves(proposal_id, season, public_id, kind, player_id, team_id, applied) "
            "VALUES ('prop-43', 's4', 'tx43', 'extension', 'p1', 't1', true)"
        )
        await conn.execute(
            "INSERT INTO pact_private.applied_moves(proposal_id, season) VALUES ('prop-43', 's4')"
        )
        cur = await conn.execute("SELECT pact_private.publish_league_snapshot('s4')")
        assert (await cur.fetchone())[0] == 43
        cur = await conn.execute("SELECT revision FROM public.league_revisions WHERE season='s4'")
        assert (await cur.fetchone())[0] == 43

        with pytest.raises(psycopg.errors.RaiseException, match="revision"):
            await conn.execute("UPDATE pact_private.seasons SET revision = 1 WHERE season='s4'")
        with pytest.raises(psycopg.errors.RaiseException, match="revision"):
            await conn.execute("UPDATE public.league_snapshots SET revision = 1 WHERE season='s4'")

        await permission_checks(conn)

        await conn.execute(MIG_002_DOWN)
        cur = await conn.execute("SELECT to_regclass('public.league_snapshots')")
        assert (await cur.fetchone())[0] is None
        cur = await conn.execute("SELECT payload FROM pact_private.bot_state WHERE name='memory.json'")
        assert (await cur.fetchone())[0]["note"] == SYNTHETIC_MEMORY


async def permission_checks(conn):
    for role in ("anon", "authenticated"):
        await conn.execute(f"SET ROLE {role}")
        try:
            rows = await fetch_dicts(
                conn,
                "SELECT schema_version, season, revision, updated_at, teams, contracts, free_agents, transactions "
                "FROM public.league_snapshots WHERE season='s4'",
            )
            assert len(rows) == 1 and rows[0]["season"] == "s4" and rows[0]["revision"] >= 42
            signal = await fetch_dicts(
                conn, "SELECT season, revision, updated_at FROM public.league_revisions WHERE season='s4'"
            )
            assert len(signal) == 1 and signal[0]["season"] == "s4"
            unpublished = await fetch_dicts(
                conn, "SELECT season FROM public.league_snapshots WHERE season='s5'"
            )
            assert unpublished == []

            await expect_denied(
                conn,
                "INSERT INTO public.league_snapshots("
                "schema_version, season, revision, updated_at, teams, contracts, free_agents, transactions"
                ") VALUES (1, 's9', 1, now(), '[]', '[]', '[]', '[]')",
            )
            await expect_denied(conn, "UPDATE public.league_snapshots SET revision = 99 WHERE season='s4'")
            await expect_denied(conn, "DELETE FROM public.league_snapshots WHERE season='s4'")
            await expect_denied(
                conn,
                "INSERT INTO public.league_revisions(season, revision, updated_at) VALUES ('s9', 1, now())",
            )
            await expect_denied(conn, "UPDATE public.league_revisions SET revision = 99 WHERE season='s4'")
            await expect_denied(conn, "DELETE FROM public.league_revisions WHERE season='s4'")
            await expect_denied(conn, "SELECT pact_private.publish_league_snapshot('s4')")

            for table in PRIVATE_TABLES:
                await expect_denied(conn, f"SELECT * FROM pact_private.{table}")
                await expect_denied(conn, f"DELETE FROM pact_private.{table}")
        finally:
            await conn.execute("RESET ROLE")

    await conn.execute("SET ROLE service_role")
    try:
        await expect_denied(conn, "SELECT * FROM public.league_snapshots")
        await expect_denied(conn, "SELECT * FROM pact_private.bot_state")
        await expect_denied(conn, "SELECT * FROM pact_private.identity_links")
    finally:
        await conn.execute("RESET ROLE")

    cols = await fetch_dicts(
        conn,
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name='league_snapshots' ORDER BY ordinal_position",
    )
    assert [c["column_name"] for c in cols] == list(PUBLIC_SNAPSHOT_COLUMNS)
    cols = await fetch_dicts(
        conn,
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name='league_revisions' ORDER BY ordinal_position",
    )
    assert [c["column_name"] for c in cols] == list(PUBLIC_REVISION_COLUMNS)
