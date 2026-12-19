"""My Pact auth: disposable local Postgres, Discord identity stub, RLS."""
import asyncio
import json
from pathlib import Path
from uuid import UUID

import psycopg
import pytest

from pactbot.league_import import run_import
from pactbot.my_pact_auth import (
    FORBIDDEN_SESSION_KEYS,
    public_session,
    normalize_preferences,
)
from tests.test_league_schema import LocalPostgres, connect, fetch_dicts, seed_synthetic

ROOT = Path(__file__).resolve().parents[1]
MIG_001 = (ROOT / "migrations/001_bot_state.sql").read_text()
MIG_002 = (ROOT / "migrations/002_league_schema.sql").read_text()
MIG_003 = (ROOT / "migrations/003_database_moves.sql").read_text()
MIG_004 = (ROOT / "migrations/004_my_pact_auth.sql").read_text()
MIG_004_DOWN = (ROOT / "migrations/004_my_pact_auth_rollback.sql").read_text()
MIG_007 = (ROOT / "migrations/007_site_admin.sql").read_text()
MIG_007_DOWN = (ROOT / "migrations/007_site_admin_rollback.sql").read_text()
AUTH_STUB = (ROOT / "tests/fixtures/my_pact_auth_stub.sql").read_text()
SIGNED_OUT = json.loads((ROOT / "tests/fixtures/my_pact_session_signed_out.json").read_text())
LINKED = json.loads((ROOT / "tests/fixtures/my_pact_session_linked.json").read_text())
IMPORT_SOURCE = ROOT / "tests/fixtures/league_import_source"

USER_CAPTAIN = "11111111-1111-4111-8111-111111111111"
USER_PLAYER = "22222222-2222-4222-8222-222222222222"
USER_NAME_ONLY = "33333333-3333-4333-8333-333333333333"
USER_UNLINKED = "44444444-4444-4444-8444-444444444444"
# Synthetic stand-ins only. Tests never print these values.
DISCORD_CAPTAIN = "synthetic-discord-captain"
DISCORD_PLAYER = "synthetic-discord-player"
DISCORD_NAME_ONLY = "synthetic-discord-name-only"
DISCORD_UNLINKED = "synthetic-discord-unlinked"
PRIVATE_MARKERS = (
    "verified_by_id",
    DISCORD_CAPTAIN, DISCORD_PLAYER, DISCORD_NAME_ONLY, DISCORD_UNLINKED,
    "synthetic-link-1", "by_id", "by_name",
)


async def apply_auth_stack(conn, league=True):
    await conn.execute("CREATE ROLE anon")
    await conn.execute("CREATE ROLE authenticated")
    await conn.execute("CREATE ROLE service_role")
    await conn.execute(MIG_001)
    await conn.execute(AUTH_STUB)
    if league:
        await conn.execute(MIG_002)
        await conn.execute(MIG_003)
    await conn.execute(MIG_004)
    await conn.execute(MIG_007)


async def seed_auth_users(conn):
    await conn.execute(
        "INSERT INTO auth.users(id) VALUES (%s), (%s), (%s), (%s)",
        (USER_CAPTAIN, USER_PLAYER, USER_NAME_ONLY, USER_UNLINKED),
    )
    await conn.execute(
        "INSERT INTO auth.identities(id, user_id, provider, provider_id, identity_data, last_sign_in_at) VALUES "
        "('id-cap', %s, 'discord', %s, %s::jsonb, now()), "
        "('id-player', %s, 'discord', %s, %s::jsonb, now()), "
        "('id-name', %s, 'discord', %s, %s::jsonb, now()), "
        "('id-unlinked', %s, 'discord', %s, %s::jsonb, now())",
        (
            USER_CAPTAIN, DISCORD_CAPTAIN, json.dumps({"provider_id": DISCORD_CAPTAIN, "sub": DISCORD_CAPTAIN}),
            USER_PLAYER, DISCORD_PLAYER, json.dumps({"provider_id": DISCORD_PLAYER}),
            USER_NAME_ONLY, DISCORD_NAME_ONLY, json.dumps({"full_name": "Demo Guard"}),
            USER_UNLINKED, DISCORD_UNLINKED, json.dumps({"provider_id": DISCORD_UNLINKED}),
        ),
    )


async def seed_links(conn):
    payload = {
        "by_id": {
            DISCORD_CAPTAIN: "DemoGuard",
            DISCORD_PLAYER: "DemoWing",
        },
        "verified_by_id": {DISCORD_CAPTAIN: "DemoGuard", DISCORD_PLAYER: "DemoWing"},
        "by_name": {
            "Demo Guard": "DemoGuard",
        },
        "seen": {
            "DemoGuard": {"id": DISCORD_NAME_ONLY, "name": "Demo Guard"},
        },
    }
    await conn.execute(
        "INSERT INTO pact_private.bot_state(name, payload) VALUES ('links.json', %s::jsonb) "
        "ON CONFLICT (name) DO UPDATE SET payload = EXCLUDED.payload, revision = pact_private.bot_state.revision + 1",
        (json.dumps(payload),),
    )


async def as_user(conn, user_id, role="authenticated"):
    await conn.execute("RESET ROLE")
    await conn.execute("SELECT set_config('request.jwt.claim.sub', %s, false)", (user_id or "",))
    claims = {"role": role}
    if user_id:
        claims["sub"] = user_id
    await conn.execute("SELECT set_config('request.jwt.claims', %s, false)", (json.dumps(claims),))
    await conn.execute(f"SET ROLE {role}")


async def session_for(conn, user_id, role="authenticated"):
    await as_user(conn, user_id, role)
    try:
        cur = await conn.execute("SELECT public.my_pact_session()")
        payload = (await cur.fetchone())[0]
    finally:
        await conn.execute("RESET ROLE")
    return payload


def assert_private(payload):
    blob = json.dumps(payload)
    for marker in PRIVATE_MARKERS:
        assert marker not in blob
    leaked = set(payload) & FORBIDDEN_SESSION_KEYS
    assert not leaked
    public_session(payload)


def test_migration_requires_auth_and_leaves_bot_state_alone():
    assert "CREATE TABLE IF NOT EXISTS pact_private.bot_state" not in MIG_004
    assert "links.json" in MIG_004
    assert "by_id" in MIG_004
    assert "by_name" not in MIG_004.split("CREATE OR REPLACE FUNCTION pact_private.my_pact_account_gamertag")[1].split("CREATE OR REPLACE FUNCTION")[0]
    assert "ENABLE ROW LEVEL SECURITY" in MIG_004
    with LocalPostgres() as cluster:
        asyncio.run(require_auth(cluster.uri))


async def require_auth(uri):
    async with await connect(uri) as conn:
        await conn.execute(MIG_001)
        with pytest.raises(psycopg.errors.RaiseException, match="Supabase Auth"):
            await conn.execute(MIG_004)


def test_my_pact_auth_contract():
    with LocalPostgres() as cluster:
        asyncio.run(exercise(cluster.uri))


async def exercise(uri):
    async with await connect(uri) as conn:
        await apply_auth_stack(conn)
        await seed_synthetic(conn)
        await conn.execute(
            "INSERT INTO pact_private.players(player_id, gamertag, display_name) "
            "VALUES ('u-unverified', 'MysteryWing', 'Mystery Wing')"
        )
        await conn.execute(
            "INSERT INTO pact_private.contracts("
            "contract_id, season, player_id, team_id, years_left, status, roster_status"
            ") VALUES ('c2', 's4', 'p2', 't1', 1, 'active', 'roster')"
        )
        await conn.execute("SELECT pact_private.publish_league_snapshot('s4')")
        await seed_auth_users(conn)
        await seed_links(conn)

        signed_out = await session_for(conn, None, "anon")
        assert_private(signed_out)
        assert signed_out == SIGNED_OUT

        captain = await session_for(conn, USER_CAPTAIN)
        assert_private(captain)
        comparable = {key: captain[key] for key in LINKED}
        comparable["preferences"] = captain["preferences"]
        assert captain["user_id"] == USER_CAPTAIN
        assert {k: captain[k] for k in LINKED if k != "preferences"} == {
            k: LINKED[k] for k in LINKED if k != "preferences"
        }
        assert captain["preferences"]["favorite_player_id"] is None
        assert captain["is_captain"] is True
        assert captain["is_admin"] is False

        await conn.execute(
            "INSERT INTO pact_private.site_admins(discord_id) VALUES (%s)",
            (DISCORD_PLAYER,),
        )
        admin = await session_for(conn, USER_PLAYER)
        assert_private(admin)
        assert admin["is_admin"] is True
        assert admin["is_captain"] is False
        assert admin["gamertag"] == "DemoWing"
        await conn.execute("DELETE FROM pact_private.site_admins WHERE discord_id = %s", (DISCORD_PLAYER,))

        await as_user(conn, USER_CAPTAIN)
        try:
            cur = await conn.execute(
                "SELECT public.save_my_pact_preferences(%s::jsonb)",
                (json.dumps(LINKED["preferences"]),),
            )
            saved = (await cur.fetchone())[0]
        finally:
            await conn.execute("RESET ROLE")
        assert_private(saved)
        assert saved["preferences"] == normalize_preferences(LINKED["preferences"])
        assert saved["is_captain"] is True

        player = await session_for(conn, USER_PLAYER)
        assert_private(player)
        assert player["linked"] is True
        assert player["gamertag"] == "DemoWing"
        assert player["player_id"] == "p2"
        assert player["is_captain"] is False
        assert player["is_admin"] is False
        assert player["captain_team_id"] is None
        assert player["team_id"] == "t1"
        assert player["preferences"]["favorite_player_id"] is None

        name_only = await session_for(conn, USER_NAME_ONLY)
        assert_private(name_only)
        assert name_only["link_status"] == "unlinked"
        assert name_only["linked"] is False
        assert name_only["gamertag"] is None
        assert name_only["is_captain"] is False

        unlinked = await session_for(conn, USER_UNLINKED)
        assert unlinked["link_status"] == "unlinked"
        assert unlinked["gamertag"] is None

        await as_user(conn, USER_CAPTAIN)
        try:
            cur = await conn.execute("SELECT public.save_my_pact_preferences(%s::jsonb)",
                                     (json.dumps({"sections": {"logs": False}}),))
            patched = (await cur.fetchone())[0]["preferences"]
        finally:
            await conn.execute("RESET ROLE")
        assert patched["favorite_player_id"] == LINKED["preferences"]["favorite_player_id"]
        assert patched["sections"] == {"logs": False, "ranks": False, "contracts": True}

        await conn.execute("INSERT INTO pact_private.identity_links(player_id, discord_id) VALUES ('p1', %s)",
                           (DISCORD_CAPTAIN,))
        await conn.execute("UPDATE pact_private.bot_state SET payload = payload #- %s::text[] WHERE name='links.json'",
                           (["verified_by_id", DISCORD_CAPTAIN],))
        revoked = await session_for(conn, USER_CAPTAIN)
        assert revoked["link_status"] == "unlinked"
        assert revoked["is_captain"] is False
        await seed_links(conn)

        await permission_checks(conn)

        await conn.execute(MIG_007_DOWN)
        await conn.execute(MIG_004_DOWN)
        cur = await conn.execute("SELECT to_regclass('public.my_pact_preferences')")
        assert (await cur.fetchone())[0] is None
        cur = await conn.execute("SELECT payload FROM pact_private.bot_state WHERE name='links.json'")
        stored = (await cur.fetchone())[0]
        assert stored["by_id"][DISCORD_CAPTAIN] == "DemoGuard"
        cur = await conn.execute("SELECT payload FROM pact_private.bot_state WHERE name='memory.json'")
        assert (await cur.fetchone())[0]["note"]


async def permission_checks(conn):
    await as_user(conn, USER_CAPTAIN)
    try:
        own = await fetch_dicts(conn, "SELECT user_id, preferences FROM public.my_pact_preferences")
        assert len(own) == 1
        assert str(own[0]["user_id"]) == USER_CAPTAIN
        await conn.execute(
            "UPDATE public.my_pact_preferences SET preferences = %s::jsonb WHERE user_id = %s",
            (json.dumps({"favorite_player_id": "p2"}), USER_CAPTAIN),
        )
        stolen = await fetch_dicts(
            conn,
            "SELECT user_id FROM public.my_pact_preferences WHERE user_id = %s",
            (USER_PLAYER,),
        )
        assert stolen == []
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute("SELECT * FROM pact_private.bot_state")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute("SELECT * FROM pact_private.identity_links")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute("SELECT pact_private.my_pact_discord_id()")
        with pytest.raises(psycopg.errors.Error):
            await conn.execute(
                "INSERT INTO public.my_pact_preferences(user_id, preferences) VALUES (%s, '{}'::jsonb)",
                (USER_PLAYER,),
            )
        with pytest.raises(psycopg.errors.RaiseException):
            await conn.execute(
                "SELECT public.save_my_pact_preferences(%s::jsonb)",
                (json.dumps({"favorite_player_id": "p1", "theme": "dark"}),),
            )
    finally:
        await conn.execute("RESET ROLE")

    await as_user(conn, USER_PLAYER)
    try:
        rows = await fetch_dicts(conn, "SELECT user_id, preferences FROM public.my_pact_preferences")
        assert rows == []
        await conn.execute(
            "SELECT public.save_my_pact_preferences(%s::jsonb)",
            (json.dumps({"sections": {"logs": False}}),),
        )
        rows = await fetch_dicts(conn, "SELECT user_id FROM public.my_pact_preferences")
        assert len(rows) == 1 and str(rows[0]["user_id"]) == USER_PLAYER
        captain_rows = await fetch_dicts(
            conn,
            "SELECT preferences FROM public.my_pact_preferences WHERE user_id = %s",
            (USER_CAPTAIN,),
        )
        assert captain_rows == []
    finally:
        await conn.execute("RESET ROLE")

    await as_user(conn, None, "anon")
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute("SELECT * FROM public.my_pact_preferences")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute(
                "INSERT INTO public.my_pact_preferences(user_id, preferences) VALUES (%s, '{}'::jsonb)",
                (USER_CAPTAIN,),
            )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute("SELECT public.save_my_pact_preferences('{}'::jsonb)")
        cur = await conn.execute("SELECT public.my_pact_session()")
        assert (await cur.fetchone())[0]["signed_in"] is False
    finally:
        await conn.execute("RESET ROLE")

    await conn.execute("SET ROLE service_role")
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute("SELECT * FROM public.my_pact_preferences")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute("SELECT * FROM pact_private.bot_state")
    finally:
        await conn.execute("RESET ROLE")

    captain = await session_for(conn, USER_CAPTAIN)
    assert captain["preferences"]["favorite_player_id"] == "p2"
    player = await session_for(conn, USER_PLAYER)
    assert player["preferences"]["sections"]["logs"] is False
    assert captain["preferences"]["favorite_player_id"] != player["preferences"]["favorite_player_id"]


def test_name_links_and_unverified_roster_do_not_grant_captain():
    with LocalPostgres() as cluster:
        asyncio.run(unverified_cases(cluster.uri))


async def unverified_cases(uri):
    async with await connect(uri) as conn:
        await apply_auth_stack(conn)
        await seed_synthetic(conn)
        await conn.execute(
            "INSERT INTO pact_private.players(player_id, gamertag, display_name) "
            "VALUES ('u-mystery', 'MysteryWing', 'Mystery Wing')"
        )
        await conn.execute("SELECT pact_private.publish_league_snapshot('s4')")
        await seed_auth_users(conn)
        await seed_links(conn)
        await conn.execute(
            "UPDATE pact_private.bot_state SET payload = jsonb_set(payload, '{by_id," + DISCORD_CAPTAIN + "}', '\"MysteryWing\"') "
            "WHERE name = 'links.json'"
        )
        await conn.execute("UPDATE pact_private.bot_state SET payload = jsonb_set(payload, %s::text[], to_jsonb(%s::text)) WHERE name='links.json'",
                           (["verified_by_id", DISCORD_CAPTAIN], "MysteryWing"))
        captain = await session_for(conn, USER_CAPTAIN)
        assert captain["link_status"] == "unverified"
        assert captain["linked"] is False
        assert captain["gamertag"] == "MysteryWing"
        assert captain["player_id"] is None
        assert captain["is_captain"] is False


def test_auth_without_league_schema_still_links_by_discord_id():
    with LocalPostgres() as cluster:
        asyncio.run(without_league(cluster.uri))


async def without_league(uri):
    async with await connect(uri) as conn:
        await apply_auth_stack(conn, league=False)
        await seed_auth_users(conn)
        await seed_links(conn)
        captain = await session_for(conn, USER_CAPTAIN)
        assert_private(captain)
        assert captain["linked"] is True
        assert captain["gamertag"] == "DemoGuard"
        assert captain["player_id"] is None
        assert captain["season"] is None
        assert captain["is_captain"] is False
        name_only = await session_for(conn, USER_NAME_ONLY)
        assert name_only["linked"] is False
        assert name_only["gamertag"] is None


def test_imported_roster_captain_comes_from_verified_team_row():
    with LocalPostgres() as cluster:
        first = run_import(IMPORT_SOURCE, "synthetic-b2-fixture", cluster.uri, apply=True)
        assert first["result"]["imported"] is True
        asyncio.run(imported_captain(cluster.uri))


async def imported_captain(uri):
    async with await connect(uri) as conn:
        await conn.execute("CREATE ROLE anon")
        await conn.execute("CREATE ROLE authenticated")
        await conn.execute("CREATE ROLE service_role")
        await conn.execute(AUTH_STUB)
        await conn.execute(MIG_003)
        await conn.execute(MIG_004)
        await conn.execute(MIG_007)
        captain_row = await fetch_dicts(
            conn,
            "SELECT ts.captain_player_id, ts.captain_gamertag, p.gamertag "
            "FROM pact_private.team_seasons ts "
            "JOIN pact_private.players p ON p.player_id = ts.captain_player_id "
            "WHERE ts.season = 's4' AND ts.name = 'Team Demo'",
        )
        assert captain_row[0]["gamertag"] == "DemoCap"
        assert not str(captain_row[0]["captain_player_id"]).startswith("u")
        await conn.execute("INSERT INTO auth.users(id) VALUES (%s), (%s)", (USER_CAPTAIN, USER_PLAYER))
        await conn.execute(
            "INSERT INTO auth.identities(id, user_id, provider, provider_id, identity_data) VALUES "
            "('id-cap', %s, 'discord', %s, '{}'::jsonb), "
            "('id-player', %s, 'discord', %s, '{}'::jsonb)",
            (USER_CAPTAIN, DISCORD_CAPTAIN, USER_PLAYER, DISCORD_PLAYER),
        )
        await seed_links_for_import(conn)
        captain = await session_for(conn, USER_CAPTAIN)
        assert_private(captain)
        assert captain["linked"] is True
        assert captain["gamertag"] == "DemoCap"
        assert captain["is_captain"] is True
        assert captain["captain_team_name"] == "Team Demo"
        wing = await session_for(conn, USER_PLAYER)
        assert wing["gamertag"] == "DemoGuard"
        assert wing["is_captain"] is False
        assert wing["team_id"]


async def seed_links_for_import(conn):
    payload = {
        "by_id": {
            DISCORD_CAPTAIN: "DemoCap",
            DISCORD_PLAYER: "DemoGuard",
        },
        "verified_by_id": {DISCORD_CAPTAIN: "DemoCap", DISCORD_PLAYER: "DemoGuard"},
        "by_name": {"Demo Guard": "DemoCap"},
        "seen": {},
    }
    await conn.execute(
        "INSERT INTO pact_private.bot_state(name, payload) VALUES ('links.json', %s::jsonb)",
        (json.dumps(payload),),
    )


def test_preference_helper_matches_public_shape():
    assert normalize_preferences(None)["sections"]["logs"] is True
    with pytest.raises(Exception):
        normalize_preferences({"theme": "dark"})
    public_session(SIGNED_OUT)
    UUID(USER_CAPTAIN)

