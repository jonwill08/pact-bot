"""Game Center through a pretend Discord: real buttons, real database, no network."""
import asyncio
import json
import os
import re
from types import SimpleNamespace

import discord
import pytest
from discord import app_commands

from pactbot import game_center_ui as ui
from pactbot.agent import Agent, ApplyResult
from pactbot.postgres_state import PostgresState
from tests.test_game_center import CAP, NAME_ONLY, NOT_CAPTAIN, SITE, feed, game, now, reset, scalar
from tests.test_game_center import cluster  # noqa: F401  (fixture)
from tests.test_league_schema import connect

ADMIN, BOARD, SCORES, GUILD = "800", 11, 22, 1
MATCH = ui.GameButton.__discord_ui_compiled_template__


class Message:
    def __init__(self, channel, mid, **kw):
        self.channel, self.id = channel, mid
        self.content, self.embed, self.view, self.edits = kw.get("content") or "", kw.get("embed"), kw.get("view"), 0

    async def edit(self, **kw):
        if self.channel.down:
            raise discord.HTTPException(SimpleNamespace(status=500, reason="down"), "down")
        self.embed, self.view = kw.get("embed", self.embed), kw.get("view", self.view)
        self.edits += 1

    async def delete(self):
        self.channel.messages.pop(self.id)


class Channel:
    def __init__(self, cid):
        self.id, self.messages, self.next, self.nonces, self.down = cid, {}, 1000, {}, False
        self.pings = []
        self.mention = f"<#{cid}>"
        self.perms = discord.Permissions(view_channel=True, send_messages=True, embed_links=True, read_message_history=True)

    async def send(self, content=None, nonce=None, allowed_mentions=None, reference=None, mention_author=None, **kw):
        if self.down:
            raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")
        if nonce and nonce in self.nonces:
            return self.nonces[nonce]
        self.next += 1
        m = self.messages[self.next] = Message(self, self.next, content=content, **kw)
        if nonce:
            assert len(nonce) <= 25
            self.nonces[nonce] = m
        if content:
            self.pings.append((content, sorted(u.id for u in allowed_mentions.users)))
        return m

    def get_partial_message(self, mid):
        return self.messages[mid]

    def permissions_for(self, me):
        return self.perms


class Interaction:
    """What a person sees in private ends up in `said`."""
    def __init__(self, user):
        self.user = SimpleNamespace(id=int(user), name="admin" if user == ADMIN else f"user{user}")
        self.guild = SimpleNamespace(me=object())
        self.said, self.view, self.modal = [], None, None
        self.response = SimpleNamespace(defer=self._ok, edit_message=self._ok, send_message=self._say, send_modal=self._modal)
        self.followup = SimpleNamespace(send=self._say)

    async def _ok(self, **kw):
        pass

    async def _say(self, text, view=None, ephemeral=False, **kw):
        assert ephemeral and len(text) <= 2000
        self.said.append(text)
        self.view = view

    async def _modal(self, modal):
        self.modal = modal


def labels(view):
    return [i.item.label if isinstance(i, ui.GameButton) else i.label for i in view.children] if view else []


async def press(user, where, label):
    """Press a button by what it says. Rebuilds it from its id alone, the way Discord does after a restart."""
    raw = next(c for row in where.view.to_components() for c in row["components"] if c["label"] == label)
    inter = Interaction(user)
    m = MATCH.fullmatch(raw["custom_id"])
    button = await ui.GameButton.from_custom_id(inter, discord.ui.Button(label=raw["label"], custom_id=raw["custom_id"]), m)
    await button.callback(inter)
    return inter


async def submit(user, opened, password=""):
    """Fill in the password form that a press opened."""
    form, done = opened.modal, Interaction(user)
    assert isinstance(form, ui.PasswordForm)
    form.password._value = password
    await form.on_submit(done)
    return done


class World:
    def __init__(self, uri, db):
        self.uri, self.db, self.off = uri, db, feed()
        self.board, self.scores = Channel(BOARD), Channel(SCORES)
        self.published = []  # games the site has published
        self.start()

    def start(self):
        """Start the bot, or start it again: nothing is carried over but the database and Discord."""
        chans = {BOARD: self.board, SCORES: self.scores}
        client = discord.Client(intents=discord.Intents.none())
        client.get_channel = chans.get
        self.tree = app_commands.CommandTree(client)
        agent = SimpleNamespace(state=PostgresState(self.uri), game_center=None)
        asker = SimpleNamespace(agent=agent, ok=lambda u: u.name == "admin")
        league = SimpleNamespace(games=lambda s: self.published, maybe_refresh=lambda: None)
        os.environ["GAME_CENTER"] = "1"
        try:
            self.desk = ui.setup(self.tree, client, discord.Object(id=GUILD), asker, league, SITE)
        finally:
            del os.environ["GAME_CENTER"]
        self.desk.official = self.official

    async def official(self):
        return self.off

    async def command(self, name, user, *args, **kw):
        inter = Interaction(user)
        await self.tree.get_command(name, guild=discord.Object(id=GUILD)).callback(inter, *args, **kw)
        return inter

    async def setup(self, on=True, **kw):
        return await self.command("game-center-setup", ADMIN, **{"season": 4, "games_per_pair": 2, "board": self.board, "box_scores": self.scores, "on": on, **kw})

    async def ready(self, team, minutes=90, password=""):
        inter = await self.command("ready", CAP[team], minutes)
        assert labels(inter.view) == ["Yes, we have five"], inter.said
        return await submit(CAP[team], await press(CAP[team], inter, "Yes, we have five"), password)

    def post(self, n=0):
        return [m for m in self.board.messages.values() if m.embed][n]

    async def approve(self, *games, posted=1):
        """An admin's ✅, as Agent._decide hands it over."""
        self.off = feed(*self.off.games, *games)
        mid = discord.utils.time_snowflake(now(posted))
        self.desk.approved({"kind": "add_games", "sources": [(SCORES, mid)]}, ApplyResult("ok", games=[{"id": g["id"], "playoff": False} for g in games], committed=True))
        await asyncio.gather(*self.desk.tasks)


def play(uri, scenario):
    async def go():
        async with await connect(uri) as db:
            await reset(db)
            w = World(uri, db)
            await scenario(w)
    asyncio.run(go())


def text(m):
    return f"{m.embed.title}\n{m.embed.description}"


def test_a_doubleheader_from_ready_to_final(cluster):
    async def go(w):
        assert "It's on." in (await w.setup()).said[0]
        out = await w.ready("Alpha")
        assert "Alpha is listed as ready until <t:" in out.said[0]
        post = w.post()
        assert re.match(r"Alpha has five · Ready until <t:\d+:t>", post.embed.title)
        assert "Bravo · 2 games left" in post.embed.description
        assert labels(post.view) == ["Challenge Alpha", "Cancel readiness"]

        offer = await press(CAP["Bravo"], post, "Challenge Alpha")
        assert "You and Alpha have 2 games left. Do you have five ready now?" in offer.said[0]
        assert labels(offer.view) == ["Yes, play both", "Yes, play 1"]
        await press(CAP["Bravo"], offer, "Yes, play both")
        assert "**Bravo** wants to play 2 games. Alpha, answer by" in post.embed.description
        assert labels(post.view) == ["Accept 2 games", "Decline", "Challenge Alpha", "Cancel readiness"]
        assert w.board.pings[0][1] == [int(CAP["Alpha"])]  # exactly one captain, once

        await press(CAP["Alpha"], post, "Accept 2 games")
        assert text(post) == "Alpha vs Bravo · 2 games confirmed\n0 of 2 results recorded"
        assert labels(post.view) == ["Post box scores", "Game password", "Games played", "Release games"]
        assert post.view.children[0].url == f"https://discord.com/channels/{GUILD}/{SCORES}"
        assert len([m for m in w.board.messages.values() if m.embed]) == 1  # still the same one post
        assert not any("challenged you" in m.content for m in w.board.messages.values())  # the answered ping is cleaned up

        await w.approve(game(401, pts=(61, 55)))
        assert text(post) == "Alpha vs Bravo · 2 games confirmed\n1 of 2 results recorded\nAlpha 61, Bravo 55"
        await w.approve(posted=2)  # the same approval again adds nothing
        assert "1 of 2" in post.embed.description
        await w.approve(game(402, pts=(52, 58)))
        w.published = [{"id": 401, "key": "g1"}, {"id": 402, "key": "g2"}]
        await w.desk.tick()
        assert text(post) == (f"Alpha vs Bravo · Final\n2 of 2 results recorded\nAlpha 61, Bravo 55 · [Box score]({SITE}#s4-game-g1)\n"
                              f"Bravo 58, Alpha 52 · [Box score]({SITE}#s4-game-g2)")
        assert not post.view
        assert len(w.board.pings) == 2
    play(cluster.uri, go)


def test_a_single_game_never_offers_two(cluster):
    async def go(w):
        w.off = feed(game(401))
        await w.setup()
        await w.ready("Alpha", 30)
        assert "Bravo · 1 game left" in w.post().embed.description
        offer = await press(CAP["Bravo"], w.post(), "Challenge Alpha")
        assert labels(offer.view) == ["Yes, play 1"]
        await press(CAP["Bravo"], offer, "Yes, play 1")
        await press(CAP["Alpha"], w.post(), "Accept 1 game")
        await w.approve(game(402))
        assert w.post().embed.title == "Alpha vs Bravo · Final"
    play(cluster.uri, go)


def test_wrong_people_and_stale_buttons_get_a_private_reason(cluster):
    async def go(w):
        await w.setup()
        for who, words in ((NAME_ONLY, "request your gamertag"), (NOT_CAPTAIN, "isn't listed as one")):
            out = await w.command("ready", who, 60)
            assert words in out.said[0] and out.view is None
        await w.ready("Alpha")
        post = w.post()
        old = SimpleNamespace(view=post.view)
        assert "Only Alpha's captain can cancel" in (await press(CAP["Bravo"], post, "Cancel readiness")).said[0]
        assert "isn't listed as one" in (await press(NOT_CAPTAIN, post, "Challenge Alpha")).said[0]
        await press(CAP["Alpha"], post, "Cancel readiness")
        assert text(post) == "Alpha is no longer ready\nAlpha cancelled." and not post.view
        assert "closed" in (await press(CAP["Bravo"], old, "Challenge Alpha")).said[0]
        assert (await w.command("game-center-status", CAP["Alpha"])).said == ["League admins only."]
        assert (await w.command("game-center-resolve", CAP["Alpha"], booking="x", action="release", reason="x")).said == ["League admins only."]
        assert w.board.pings == []
    play(cluster.uri, go)


def test_buttons_work_after_a_restart_and_nothing_is_posted_twice(cluster):
    async def go(w):
        await w.setup()
        await w.ready("Alpha")
        offer = await press(CAP["Bravo"], w.post(), "Challenge Alpha")
        await press(CAP["Bravo"], offer, "Yes, play both")
        w.start()
        await w.desk.tick()
        assert len(w.board.messages) == 2 and len(w.board.pings) == 1
        both = await asyncio.gather(press(CAP["Alpha"], w.post(), "Accept 2 games"), press(CAP["Alpha"], w.post(), "Accept 2 games"), return_exceptions=True)
        said = sorted(i.said[0][:7] for i in both)
        assert said == ["Booked:", "You alr"], said
        w.start()
        await w.desk.tick()
        assert len([p for p in w.board.pings if "accepted" in p[0]]) == 1
        assert await scalar(w.db, "SELECT count(*) FROM pact_private.game_center_bookings") == 1
        # The bot died after posting but before saving the message id: the same post is found again.
        await w.db.execute("UPDATE pact_private.game_center_ready SET message_id=NULL, posted_rev=0")
        await w.desk.refresh()
        assert len([m for m in w.board.messages.values() if m.embed]) == 1
    play(cluster.uri, go)


def test_a_missed_edit_is_retried(cluster):
    async def go(w):
        await w.setup()
        await w.ready("Alpha")
        w.board.down = True
        await press(CAP["Alpha"], w.post(), "Cancel readiness")
        assert "has five" in w.post().embed.title
        w.board.down = False
        await w.desk.tick()
        assert w.post().embed.title == "Alpha is no longer ready"
        w.board.down = True
        out = await w.command("ready", CAP["Bravo"], 60)
        assert "couldn't post it" in (await submit(CAP["Bravo"], await press(CAP["Bravo"], out, "Yes, we have five"))).said[0]
    play(cluster.uri, go)


def test_two_challengers_expiry_and_decline(cluster):
    async def go(w):
        await w.setup()
        await w.ready("Alpha")
        for t in ("Bravo", "Cedar", "Delta"):
            await press(CAP[t], await press(CAP[t], w.post(), "Challenge Alpha"), "Yes, play 1")
        assert labels(w.post().view)[:4] == ["Accept Bravo · 1 game", "Decline Bravo", "Accept Cedar · 1 game", "Decline Cedar"]
        await press(CAP["Alpha"], w.post(), "Decline Bravo")
        assert ("declined" in w.board.pings[-1][0], w.board.pings[-1][1]) == (True, [int(CAP["Bravo"])])
        await w.db.execute("UPDATE pact_private.game_center_challenges SET expires_at=now() WHERE team_id='team-cedar'")
        await w.desk.tick()
        assert "Cedar's challenge wasn't answered in time." in w.post().embed.description
        await press(CAP["Alpha"], w.post(), "Accept 1 game")
        assert w.post().embed.title.startswith("Alpha vs Delta")
        await w.db.execute("UPDATE pact_private.game_center_ready SET expires_at=now()")
        await w.desk.tick()
        assert w.post().embed.title.startswith("Alpha vs Delta")
    play(cluster.uri, go)


def test_release_form_and_played(cluster):
    async def go(w):
        await w.setup()
        await w.ready("Alpha")
        await press(CAP["Bravo"], await press(CAP["Bravo"], w.post(), "Challenge Alpha"), "Yes, play both")
        await press(CAP["Alpha"], w.post(), "Accept 2 games")
        await w.approve(game(401, pts=(61, 55)))
        form = (await press(CAP["Bravo"], w.post(), "Release games")).modal
        form.reason._value = "somebody's internet died"
        done = Interaction(CAP["Bravo"])
        await form.on_submit(done)
        assert "Released 1 game" in done.said[0]
        assert text(w.post()) == "Alpha vs Bravo · Final\n1 of 1 results recorded\nAlpha 61, Bravo 55\n1 game released"
        assert "Bravo released 1 game from Alpha vs Bravo. Reason: somebody's internet died" in w.board.pings[-1][0]
        assert w.board.pings[-1][1] == sorted([int(CAP["Alpha"]), int(CAP["Bravo"])])
    play(cluster.uri, go)


def test_an_admin_sees_and_fixes_an_unclear_result(cluster):
    async def go(w):
        await w.setup()
        await w.ready("Alpha")
        await press(CAP["Bravo"], await press(CAP["Bravo"], w.post(), "Challenge Alpha"), "Yes, play both")
        await press(CAP["Alpha"], w.post(), "Accept 2 games")
        await press(CAP["Alpha"], w.post(), "Games played")
        assert w.post().embed.title == "Alpha vs Bravo · Awaiting results"
        await w.approve(game(401), posted=-60)
        assert "A league admin needs to check this one." in w.post().embed.description
        assert "before the captains agreed" in (await w.command("game-center-status", ADMIN)).said[0]
        bid = str(await scalar(w.db, "SELECT booking_id FROM pact_private.game_center_bookings"))
        out = await w.command("game-center-resolve", ADMIN, booking=bid, action="attach", reason="played it early", game=401)
        assert out.said == ["Attached game 401."]
        assert "1 of 2 results recorded" in w.post().embed.description and "admin needs" not in w.post().embed.description
    play(cluster.uri, go)


def test_setup_names_the_missing_channel_permissions(cluster):
    async def go(w):
        w.board.perms = discord.Permissions(view_channel=True, read_message_history=True)
        out = await w.setup()
        assert "give PactBot: Send Messages, Embed Links. Nothing changed." in out.said[0]
        assert "hasn't been set up" in (await w.command("game-center-status", ADMIN)).said[0]
        w.board.perms = discord.Permissions.all()
        assert "isn't a real date" in (await w.setup(deadline="2027-02-31")).said[0]
        w.off = feed(season="s3")
        assert "doesn't agree on which season" in (await w.setup()).said[0]
        assert "isn't open right now" not in (await w.command("ready", CAP["Alpha"], 60)).said[0]
    play(cluster.uri, go)


def test_off_by_default_and_the_approval_hook_is_optional(monkeypatch):
    monkeypatch.delenv("GAME_CENTER", raising=False)
    tree = app_commands.CommandTree(discord.Client(intents=discord.Intents.none()))
    assert ui.setup(tree, None, discord.Object(id=GUILD), None, None, "") is None
    assert tree.get_commands(guild=discord.Object(id=GUILD)) == []
    assert Agent(None, SimpleNamespace(raw={})).game_center is None


@pytest.mark.parametrize("kind,committed", [("moves", True), ("add_games", False)])
def test_only_published_games_are_read_in(kind, committed):
    desk = ui.Desk(None, GUILD, SimpleNamespace(agent=SimpleNamespace(state=None)), None, SITE)
    desk.approved({"kind": kind}, ApplyResult("x", games=[{"id": 1}], committed=committed))
    assert not desk.tasks


def test_a_storage_failure_changes_nothing_and_says_so():
    async def go():
        desk = ui.Desk(None, GUILD, SimpleNamespace(agent=SimpleNamespace(state=PostgresState(""))), None, SITE)
        inter = Interaction(CAP["Alpha"])
        await desk.answer(inter, desk.gc.cancel(1, "x"))
        assert inter.said == [ui.DOWN]
    asyncio.run(go())


def test_a_test_run_lets_in_only_the_stand_ins_and_leaves_nothing_behind(cluster):
    async def go(w):
        async def rows():
            names = [r[0] for r in await (await w.db.execute("SELECT relname FROM pg_class WHERE relkind='r' AND relname LIKE 'game_center_%'")).fetchall()]
            assert len(names) == 9
            return sum([await scalar(w.db, f"SELECT count(*) FROM pact_private.{n}") for n in names])
        captains = "SELECT json_agg(t ORDER BY team_id)::text FROM pact_private.team_seasons t"
        real = await scalar(w.db, captains)
        me, vee = "970", "971"  # neither is a real captain or has a confirmed link
        person = lambda i: SimpleNamespace(id=int(i), mention=f"<@{i}>")
        start = lambda user=ADMIN, **kw: w.command("game-center-test", user, **{"channel": w.board, "team_1": "Alpha", "captain_1": person(me), "team_2": "bravo", "captain_2": person(vee), **kw})

        assert (await start(user=CAP["Alpha"])).said == ["League admins only."]
        assert "two different" in (await start(captain_2=person(me))).said[0]
        assert "two different" in (await start(team_2=" ALPHA")).said[0]
        assert "don't know a team called Nope" in (await start(team_2="Nope")).said[0]
        assert "No test is running" in (await w.command("game-center-test-end", ADMIN)).said[0]
        assert await rows() == 0
        assert "The test is on" in (await start()).said[0]
        assert "already running" in (await start()).said[0]
        assert "test is running" in (await w.setup()).said[0]
        assert set(await scalar(w.db, "SELECT public.game_center_board()")) == {"schema_version", "server_time", "enabled"}

        for outsider in (CAP["Alpha"], CAP["Bravo"], NOT_CAPTAIN):
            assert "being tested" in (await w.command("ready", outsider, 60)).said[0]
        await submit(me, await press(me, await w.command("ready", me, 60), "Yes, we have five"), "test pw")
        assert w.post().embed.title.startswith("TEST · Alpha has five")
        assert "being tested" in (await press(CAP["Cedar"], w.post(), "Challenge Alpha")).said[0]
        await press(vee, await press(vee, w.post(), "Challenge Alpha"), "Yes, play both")
        assert w.board.pings[-1][1] == [int(me)]
        w.start()
        await press(me, w.post(), "Accept 2 games")
        assert w.post().embed.title == "TEST · Alpha vs Bravo · 2 games confirmed" and labels(w.post().view) == ["Game password", "Games played", "Release games"]
        await press(vee, w.post(), "Games played")
        assert w.post().embed.title == "TEST · Alpha vs Bravo · Awaiting results" and not w.post().view
        assert "· test" in (await w.command("game-center-status", ADMIN)).said[0]

        old = w.post()
        assert (await w.command("game-center-test-end", ADMIN)).said == ["The test is over. Its posts and bookings are gone."]
        assert w.board.messages == {} and await rows() == 0
        await w.desk.tick(force=True)
        assert w.board.messages == {} and old.embed
        assert await scalar(w.db, captains) == real

        assert "It's on." in (await w.setup()).said[0]
        await w.ready("Alpha")
        assert not w.post().embed.title.startswith("TEST")
        assert "already set up for real" in (await start()).said[0]
        assert "No test is running" in (await w.command("game-center-test-end", ADMIN)).said[0]
        assert w.post().embed.title.startswith("Alpha has five")
    play(cluster.uri, go)


def test_only_the_two_booked_captains_see_the_game_password(cluster):
    async def go(w):
        secret, newer = "wolf`Den 7", "newer-one-9"
        stored = "SELECT count(*) FROM pact_private.game_center_ready WHERE password<>''"
        await w.setup()
        out = await w.ready("Alpha", password=f"  {secret} ")
        assert secret not in out.said[0]
        assert "Keep the game password" in (await w.ready("Alpha", password="x" * 51)).said[0]
        await w.ready("Alpha", 60)  # listing again with the box left blank keeps it
        await press(CAP["Bravo"], await press(CAP["Bravo"], w.post(), "Challenge Alpha"), "Yes, play both")
        done = await press(CAP["Alpha"], w.post(), "Accept 2 games")
        assert "add it" not in done.said[0] and "Press **Game password** on the post to get in." in w.board.pings[-1][0]
        w.start()

        guest = await press(CAP["Bravo"], w.post(), "Game password")
        assert guest.said == [f"Alpha's game password: `` {secret} ``"] and not guest.view
        for outsider in (CAP["Cedar"], NOT_CAPTAIN, NAME_ONLY):
            assert secret not in (await press(outsider, w.post(), "Game password")).said[0]
        host = await press(CAP["Alpha"], w.post(), "Game password")
        assert secret in host.said[0] and labels(host.view) == ["Change it"]
        # Someone else's copy of the button can open the form, but not save it.
        assert "Only Alpha's captain" in (await submit(CAP["Bravo"], await press(CAP["Bravo"], host, "Change it"), "mine now")).said[0]
        pings = len(w.board.pings)
        assert "Saved." in (await submit(CAP["Alpha"], await press(CAP["Alpha"], host, "Change it"), newer)).said[0]
        await submit(CAP["Alpha"], await press(CAP["Alpha"], host, "Change it"), newer)  # no change, no second ping
        assert [p[1] for p in w.board.pings[pings:]] == [[int(CAP["Bravo"])]] and "changed the game password" in w.board.pings[-1][0]
        assert newer in (await press(CAP["Bravo"], w.post(), "Game password")).said[0]

        everything = " ".join([text(m) for m in w.board.messages.values() if m.embed] + [p[0] for p in w.board.pings])
        everything += json.dumps(await scalar(w.db, "SELECT public.game_center_board()")) + str(await scalar(w.db, "SELECT json_agg(e)::text FROM pact_private.game_center_events e"))
        assert secret not in everything and newer not in everything
        booked = SimpleNamespace(view=w.post().view)
        await press(CAP["Bravo"], w.post(), "Games played")
        assert await scalar(w.db, stored) == 0
        assert "password is gone" in (await press(CAP["Bravo"], booked, "Game password")).said[0]
    play(cluster.uri, go)


def test_a_password_can_be_added_after_booking_and_goes_when_the_games_do(cluster):
    async def go(w):
        stored = "SELECT count(*) FROM pact_private.game_center_ready WHERE password<>''"
        await w.setup()
        await w.ready("Alpha", password="one")
        await press(CAP["Alpha"], w.post(), "Cancel readiness")
        assert await scalar(w.db, stored) == 0
        await w.ready("Alpha")
        post = w.post(1)
        await press(CAP["Bravo"], await press(CAP["Bravo"], post, "Challenge Alpha"), "Yes, play 1")
        assert "add it, so Bravo can join" in (await press(CAP["Alpha"], post, "Accept 1 game")).said[0]
        assert "hasn't added a game password yet" in w.board.pings[-1][0]
        assert "hasn't added the game password yet" in (await press(CAP["Bravo"], post, "Game password")).said[0]
        host = await press(CAP["Alpha"], post, "Game password")
        await submit(CAP["Alpha"], await press(CAP["Alpha"], host, "Add it"), "two")
        assert "added the game password" in w.board.pings[-1][0] and await scalar(w.db, stored) == 1
        await w.approve(game(401))
        assert post.embed.title == "Alpha vs Bravo · Final" and await scalar(w.db, stored) == 0
    play(cluster.uri, go)
