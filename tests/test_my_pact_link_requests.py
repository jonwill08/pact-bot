"""Gamertag requests: one private queue, stable Discord IDs, consented review."""
import asyncio
from pathlib import Path

import psycopg
import pytest

from tests.test_league_schema import LocalPostgres, connect
from tests.test_my_pact_auth import (
    apply_auth_stack, seed_auth_users, seed_links, as_user, session_for,
    USER_NAME_ONLY, USER_UNLINKED, DISCORD_NAME_ONLY,
)

ROOT = Path(__file__).resolve().parents[1]


def test_request_requires_review_and_survives_discord_rename():
    with LocalPostgres() as cluster:
        asyncio.run(exercise(cluster.uri))


async def exercise(uri):
    async with await connect(uri) as conn:
        async def scalar(sql, args=()):
            return (await (await conn.execute(sql, args)).fetchone())[0]

        await apply_auth_stack(conn, league=False)
        await seed_auth_users(conn)
        await seed_links(conn)
        await conn.execute((ROOT / "migrations/005_my_pact_link_requests.sql").read_text())
        await as_user(conn, None, "anon")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await scalar("SELECT public.request_my_pact_link('NewTag')")

        await as_user(conn, USER_NAME_ONLY)
        request = await scalar("SELECT public.request_my_pact_link('NewTag')")
        assert request["status"] == "pending"
        assert request["gamertag"] == "NewTag"
        assert set(request) == {"status", "gamertag", "requested_at"}
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute("SELECT * FROM pact_private.my_pact_link_requests")
        assert not (await session_for(conn, USER_NAME_ONLY))["linked"]

        rid = await scalar("SELECT request_id FROM pact_private.my_pact_link_requests WHERE user_id=%s", (USER_NAME_ONLY,))
        await as_user(conn, USER_UNLINKED)
        assert await scalar("SELECT public.my_pact_link_request()") is None
        await scalar("SELECT public.request_my_pact_link('NewTag')")
        await conn.execute("RESET ROLE")
        other = await scalar("SELECT request_id FROM pact_private.my_pact_link_requests WHERE user_id=%s", (USER_UNLINKED,))

        # Renaming the Discord profile cannot affect the Discord provider ID.
        await conn.execute("UPDATE auth.identities SET identity_data='{\"user_name\":\"changed nickname\"}' WHERE provider_id=%s", (DISCORD_NAME_ONLY,))
        assert await scalar("SELECT pact_private.review_my_pact_link(%s,true,'admin','NewTag')", (rid,)) == "approved"
        assert await scalar("SELECT pact_private.review_my_pact_link(%s,true,'admin','NewTag')", (rid,)) == "not_pending"
        assert await scalar("SELECT pact_private.review_my_pact_link(%s,true,'admin','NewTag')", (other,)) == "conflict"
        assert (await session_for(conn, USER_NAME_ONLY))["gamertag"] == "NewTag"
        assert not (await session_for(conn, USER_UNLINKED))["linked"]
        await conn.execute((ROOT / "migrations/005_my_pact_link_requests_rollback.sql").read_text())
        assert await scalar("SELECT to_regclass('pact_private.my_pact_link_requests')") is None
        assert (await session_for(conn, USER_NAME_ONLY))["gamertag"] == "NewTag"
