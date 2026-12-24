"""Gamertag requests: one private queue, stable Discord IDs, consented review."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import discord
import psycopg
import pytest
from discord import app_commands

from pactbot import link_requests
from pactbot.data import League
from pactbot.postgres_state import PostgresState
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


# ---------------- the list with buttons, through a pretend Discord ----------------
ADMIN = SimpleNamespace(id=900, name="admin")


class Press:
    """One command or button press. `sent` is what the admin was shown in private."""
    def __init__(self, user=ADMIN, gone=()):
        async def fetch_member(uid):
            if uid in gone:
                raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Member")
        self.user, self.guild = user, SimpleNamespace(fetch_member=fetch_member)
        self.sent, self.edited = [], None
        self.response = SimpleNamespace(defer=self._defer, send_message=self._send)
        self.followup = SimpleNamespace(send=self._send)

    async def _defer(self, **kw):
        pass

    async def _send(self, text, view=None, ephemeral=False, **kw):
        assert ephemeral and len(text) <= 2000
        self.sent.append((text, view))

    async def edit_original_response(self, *, content, view, allowed_mentions):
        assert len(content) <= 2000 and not allowed_mentions.users
        self.edited = content


def uid(n):
    return f"{n:08d}-0000-4000-8000-000000000000"


def button(view, tag, approve=True):
    return next(b for b in view.children if b.request["tag"] == tag and b.approve is approve)


def run_list(scenario, tags):
    """Queue one request per gamertag (Discord ids 1001, 1002, ...), then run scenario(command, db)."""
    async def go(uri):
        async with await connect(uri) as db:
            await apply_auth_stack(db, league=False)
            await seed_links(db)
            await db.execute((ROOT / "migrations/005_my_pact_link_requests.sql").read_text())
            for n, tag in enumerate(tags, 1):
                await db.execute("INSERT INTO auth.users(id) VALUES (%s)", (uid(n),))
                await db.execute("INSERT INTO auth.identities(id,user_id,provider,provider_id,identity_data) VALUES (%s,%s,'discord',%s,'{}')",
                                 (f"id-{n}", uid(n), str(1000 + n)))
                await db.execute("INSERT INTO pact_private.my_pact_link_requests(user_id,discord_id,gamertag,requested_at) "
                                 "VALUES (%s,%s,%s,now()+%s*interval '1 second')", (uid(n), str(1000 + n), tag, n))
            lg = League()
            lg.load()
            lg.maybe_refresh = lambda: None
            tree = app_commands.CommandTree(discord.Client(intents=discord.Intents.none()))
            guild = discord.Object(id=1)
            asker = SimpleNamespace(agent=SimpleNamespace(state=PostgresState(uri)), ok=lambda user: user.id == ADMIN.id)
            link_requests.setup(tree, guild, asker, lg)
            await scenario(tree.get_command("my-pact-requests", guild=guild).callback, db)
    with LocalPostgres() as cluster:
        asyncio.run(go(cluster.uri))


async def saved(db, n):
    return await (await db.execute("SELECT status,reviewed_by,gamertag FROM pact_private.my_pact_link_requests WHERE user_id=%s", (uid(n),))).fetchone()


async def verified(db):
    return (await (await db.execute("SELECT payload->'verified_by_id' FROM pact_private.bot_state WHERE name='links.json'")).fetchone())[0]


def test_every_request_is_listed_with_its_own_buttons():
    tags = [f"New_Player{n}" for n in range(1, 23)]

    async def scenario(command, db):
        inter = Press()
        await command(inter)
        (head, _), *lists = inter.sent
        assert "22 gamertag requests are waiting" in head
        assert [len(view.children) for _, view in lists] == [10, 10, 10, 10, 4]
        assert [b.request["tag"] for _, view in lists for b in view.children if b.approve] == tags
        for text, view in lists:
            for row in view.to_components():
                assert [c["label"].split()[0] for c in row["components"]] == ["Approve", "Reject"]
        assert "**22.** <@1022> wants **New\\_Player22** (not in the league data yet)" in lists[-1][0]

        outsider = Press(SimpleNamespace(id=5, name="someone"))
        await command(outsider)
        assert outsider.sent == [("League admins only.", None)]
        await button(lists[0][1], "New_Player1").callback(outsider)
        assert outsider.sent[1:] == [("League admins only.", None)]
        assert await saved(db, 1) == ("pending", None, "New_Player1")
    run_list(scenario, tags)


def test_approve_and_reject_buttons_save_the_answer():
    known = League()
    known.load()
    player = known.all_players()[0]

    async def scenario(command, db):
        inter = Press()
        await command(inter)
        text, view = inter.sent[1]
        assert f"wants **{discord.utils.escape_markdown(player.upper())}**\n" in text  # known whatever the capitals
        approve, reject = button(view, player.upper()), button(view, "Second", False)
        # Two quick presses on one message, plus a double tap: both answers stick and neither undoes the other.
        first, second, again = Press(), Press(), Press()
        await asyncio.gather(approve.callback(first), reject.callback(second), approve.callback(again))
        assert await saved(db, 1) == ("approved", "900", player)
        assert (await saved(db, 2))[:2] == ("declined", "900")
        assert "✅ Approved" in second.edited and "❌ Rejected" in second.edited
        assert again.edited is None
        links = await verified(db)
        assert links["1001"] == player and "1002" not in links

        # Already someone else's gamertag, or not in the server: nothing changes and the buttons stay.
        taken, gone = Press(), Press(gone={1004})
        await button(view, "demoguard").callback(taken)
        await button(view, "Left").callback(gone)
        assert "already linked to someone else" in taken.edited and "isn't in the server" in gone.edited
        assert (await saved(db, 3))[0] == (await saved(db, 4))[0] == "pending"
        assert await verified(db) == links
        assert {b.request["tag"] for b in view.children} == {"demoguard", "Left", "Changed"}
        await button(view, "Left", False).callback(Press())
        assert (await saved(db, 4))[0] == "declined"

        # The player sent a different gamertag after the list was opened: the old button can't approve the new one.
        await db.execute("UPDATE pact_private.my_pact_link_requests SET gamertag='Other',request_id=gen_random_uuid() WHERE user_id=%s", (uid(5),))
        late = Press()
        await button(view, "Changed").callback(late)
        assert "changed or was already reviewed" in late.edited
        assert await saved(db, 5) == ("pending", None, "Other")

        # Storage down: say so, and keep the button.
        inter = Press()
        await command(inter)
        view = inter.sent[1][1]
        view.state = PostgresState("")
        down = Press()
        await button(view, "Other").callback(down)
        assert down.sent == [(link_requests.STORAGE_DOWN, None)] and down.edited is None
        assert button(view, "Other")
    run_list(scenario, [player.upper(), "Second", "demoguard", "Left", "Changed"])
