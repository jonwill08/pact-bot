"""Game Night on the same throwaway Postgres and pretend Discord as Game Center. Made-up teams, players and scores."""
import asyncio
import base64
import datetime as dt
import json
import os
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest

from pactbot import game_night as gn
from pactbot.agent import ApplyResult
from pactbot.data import League
from pactbot.game_center import Official, read_official
from tests.test_game_center import CAP, now, reset, scalar
from tests.test_game_center import cluster as gc_cluster  # noqa: F401  (fixture)
from tests.test_game_center_discord import ADMIN, SCORES, SITE, Channel, Interaction, World, press
from tests.test_league_schema import connect

ROOT = Path(__file__).resolve().parents[1]
CITY, BOT = 33, 4242
A, B = "Team Alpha", "Team Bravo"


@pytest.fixture(scope="module")
def cluster(gc_cluster):  # noqa: F811
    async def build():
        async with await connect(gc_cluster.uri) as db:
            await db.execute((ROOT / "migrations/011_game_night.sql").read_text())
    asyncio.run(build())
    return gc_cluster


def man(name, pts, reb=2, ast=2, stl=1, to=1, fg=None, tp="1/3", **kw):
    return {"p": name, "pts": pts, "reb": reb, "ast": ast, "stl": stl, "blk": 0, "to": to, "fg": fg or f"{pts // 2}/{pts // 2 + 5}", "tp": tp, "ft": "0/0", **kw}


def side(team, pts, star=None):
    """Five players who add up to the score. `star` replaces the first one's line."""
    first = man(f"{team[5:]}1", 20, **(star or {}))
    each, last = divmod(pts - first["pts"], 4)
    return {"team": team, "pts": pts, "players": [first] + [man(f"{team[5:]}{i}", each + (last if i == 5 else 0)) for i in range(2, 6)]}


def box(gid, a=60, b=50, star=None, flip=False, **kw):
    sides = [side(A, a, star if a > b else None), side(B, b, star if b > a else None)]
    return {"id": gid, "date": "", "full": True, "sides": sides[::-1] if flip else sides, **kw}


def season(*games, **kw):
    return {"games": [{"playoff": False, "label": f"Game {g['id']}", **g} for g in games], **kw}


def a_league(current=(), last=(), **raw):
    league = League.__new__(League)
    league.sheet = None
    league.raw = {"current_season": "3", "recording_season": "4", "hidden": {}, "transactions": [], "contracts_s4": [],
                  "seasons": {"3": season(*last, champion=A), "4": season(*current)}, **raw}
    league.maybe_refresh = lambda: None
    return league



class City(Channel):
    """The main chat. `lose` = Discord takes the post, but the bot never hears back."""
    lose = blind = False
    sends = 0

    async def send(self, content=None, nonce=None, **kw):
        assert not content and not kw["allowed_mentions"].users and not kw["allowed_mentions"].everyone  # it never pings
        self.sends += 1
        kw.pop("allowed_mentions")
        m = await super().send(nonce=None if self.lose else nonce, **kw)
        m.author, m.embeds, m.at = SimpleNamespace(id=BOT), [m.embed], dt.datetime.now(dt.timezone.utc)
        if self.lose:
            raise discord.DiscordServerError(SimpleNamespace(status=503, reason="down"), "down")
        return m

    async def history(self, after, limit, oldest_first):
        if self.blind:
            raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")
        for m in list(self.messages.values()):
            if m.at >= after:
                yield m

    def get_partial_message(self, mid):
        if mid not in self.messages:
            raise discord.NotFound(SimpleNamespace(status=404, reason="gone"), "gone")
        return self.messages[mid]


class Night(World):
    channel, league = str(CITY), None

    def start(self):
        self.city = getattr(self, "city", None) or City(CITY)
        self.league = self.league or a_league()
        if self.channel:
            os.environ["GAME_NIGHT_CHANNEL"] = self.channel
        try:
            super().start()
        finally:
            os.environ.pop("GAME_NIGHT_CHANNEL", None)
        client = self.desk.client
        client._connection.user = SimpleNamespace(id=BOT)
        old = client.get_channel
        client.get_channel = lambda cid: self.city if cid == CITY else old(cid)
        self.desk.league = self.league
        if self.desk.night:
            self.desk.night.league = self.league
        self.desk.last_official = None

    async def official(self):
        self.desk.last_official = self.off or self.desk.last_official
        return self.off

    def results(self, *boxes, gone=()):
        """The approved games file, with these box scores added or replaced."""
        have = {**(self.off.boxes if self.off else {}), **{g["id"]: g for g in boxes}}
        have = {i: g for i, g in have.items() if i not in gone}
        self.off = Official("s4", False, [{"id": i, "date": "", "sides": [(s["team"], s["pts"]) for s in g["sides"]]} for i, g in sorted(have.items())], have)

    async def approve(self, *boxes, posted=1):
        self.results(*boxes)
        mid = discord.utils.time_snowflake(now(posted))
        self.desk.approved({"kind": "add_games", "sources": [(SCORES, mid)]}, ApplyResult("ok", games=[{"id": g["id"], "playoff": False} for g in boxes], committed=True))
        await asyncio.gather(*self.desk.tasks)

    async def book(self, games=2):
        await self.ready("Alpha")
        offer = await press(CAP["Bravo"], self.post(-1), "Challenge Alpha")
        await press(CAP["Bravo"], offer, "Yes, play both" if games == 2 else "Yes, play 1")
        return await press(CAP["Alpha"], self.post(-1), f"Accept {games} game{'s' if games > 1 else ''}")

    async def resolve(self, action, game=None):
        bid = str(await scalar(self.db, "SELECT booking_id FROM pact_private.game_center_bookings ORDER BY confirmed_at DESC LIMIT 1"))
        return await self.command("game-center-resolve", ADMIN, bid, action, "checking", game)

    def chat(self):
        return [show(m) for m in self.city.messages.values()]


def show(m):
    foot = f"\n[{m.embed.footer.text}]" if m.embed.footer.text else ""
    return f"{m.embed.title}\n{m.embed.description}{foot}".replace("\u2060", "")


def play(cluster, scenario, league=None, channel=str(CITY)):
    async def go():
        async with await connect(cluster.uri) as db:
            await reset(db)
            w = type("W", (Night,), {"league": league, "channel": channel})(cluster.uri, db)
            await w.setup()
            await scenario(w)
    asyncio.run(go())


BIG = {"reb": 30}  # more than the other team's ten


# ---------------- the flow ----------------
def test_a_preview_then_a_review_for_each_game(cluster):
    async def go(w):
        await w.ready("Alpha")
        offer = await press(CAP["Bravo"], w.post(), "Challenge Alpha")
        await press(CAP["Bravo"], offer, "Yes, play both")
        assert not w.city.messages  # ready posts and challenges stay on the board
        await press(CAP["Alpha"], w.post(), "Accept 2 games")
        assert [c.split("\n")[0] for c in w.chat()] == ["Alpha vs Bravo · 2 games, up next"]

        await press(CAP["Alpha"], w.post(), "Games played")
        assert len(w.chat()) == 1  # nobody has won anything yet

        await w.approve(box(401, 60, 50, BIG))
        first = w.chat()[1]
        assert first.startswith("Alpha 60, Bravo 50 · 1 of 2 results in\n```\n")
        assert "**Standout:** Alpha1 had 20 points and 30 rebounds. Bravo's whole team had 10 rebounds." in first
        assert "**The difference:** Alpha won the rebounding 38–10." in first
        assert "sweep" not in first

        w.league.raw["seasons"]["4"] = season({**box(401), "key": "g1"}, {**box(402), "key": "g2"})
        await w.approve(box(402, 55, 52, BIG))
        assert len(w.chat()) == 3 and w.city.sends == 3
        assert w.chat()[1] == first.replace("in\n", f"in\n[Box score]({SITE}#s4-game-g1)\n", 1)  # the same post, now with its link
        last = w.chat()[2]
        assert last.startswith(f"Alpha 55, Bravo 52 · 2 of 2 results in\n[Box score]({SITE}#s4-game-g2)\n```")
        assert last.endswith("\n\n**Alpha sweeps Bravo 2–0.** Alpha1 had 40 points and 60 rebounds across the two games. Bravo's whole team had 20 rebounds.")

        edits = [m.edits for m in w.city.messages.values()]
        for _ in range(3):
            await w.desk.tick(force=True)
        assert w.city.sends == 3 and [m.edits for m in w.city.messages.values()] == edits  # nothing new, nothing touched
    play(cluster, go)


def test_a_post_can_be_traced_back_to_its_matchup(cluster):
    async def go(w):
        await w.book()
        await w.approve(box(401))
        preview, review = list(w.city.messages)
        about = w.desk.night.about
        assert {k: (await about(preview, CITY))[k] for k in ("season", "game_id")} == {"season": "s4", "game_id": 0}
        got = await about(review, CITY)
        assert {got["a"], got["b"]} == {A, B} and got["game_id"] == 401
        assert await about(12345, CITY) is None and await about(preview, CITY + 1) is None
    play(cluster, go)


def test_both_results_in_one_approval_make_two_reviews(cluster):
    async def go(w):
        await w.book()
        await w.approve(box(401, 60, 50), box(402, 48, 57))
        titles = [c.split("\n")[0] for c in w.chat()]
        assert titles[1:] == ["Alpha 60, Bravo 50 · 1 of 2 results in", "Bravo 57, Alpha 48 · 2 of 2 results in"]
        assert "**They split 1–1.**" in w.chat()[2] and "split" not in w.chat()[1]
    play(cluster, go)


def test_a_single_game_and_reversed_teams(cluster):
    async def go(w):
        await w.book(1)
        assert w.chat()[0].startswith("Alpha vs Bravo · 1 game, up next") and "**Who takes it?**" in w.chat()[0]
        await w.approve(box(401, 44, 61, BIG, flip=True))
        assert w.chat()[1].startswith("Bravo 61, Alpha 44 · Final\n```\n           Alpha  Bravo\n")
        assert "Bravo1 had 20 points and 30 rebounds. Alpha's whole team had 10 rebounds." in w.chat()[1]
        assert "sweep" not in w.chat()[1] and "One game" not in w.chat()[1]
    play(cluster, go)


async def release(w):
    opened = await press(CAP["Alpha"], w.post(), "Release games")
    done = Interaction(CAP["Alpha"])
    opened.modal.reason._value = "had to go"
    await opened.modal.on_submit(done)


def test_one_played_and_one_released_is_never_a_sweep(cluster):
    async def go(w):
        await w.book()
        await w.approve(box(401))
        await release(w)
        assert len(w.chat()) == 2
        assert w.chat()[1].startswith("Alpha 60, Bravo 50 · Final\n") and w.chat()[1].endswith("One game was played. The other was called off.")
        assert "sweep" not in w.chat()[1]
    play(cluster, go)


def test_a_fully_released_matchup_cancels_its_preview(cluster):
    async def go(w):
        await w.book()
        await release(w)
        assert w.chat() == ["Alpha vs Bravo · Called off\nThis matchup was released, so nothing was played."]
    play(cluster, go)


# ---------------- corrections ----------------
def test_a_corrected_winner_edits_the_same_posts(cluster):
    async def go(w):
        await w.book()
        await w.approve(box(401, 60, 50))
        await w.approve(box(402, 55, 52))
        w.results(box(402, 52, 55))
        await w.desk.tick(force=True)
        assert w.city.sends == 3
        assert w.chat()[2].startswith("Bravo 55, Alpha 52 · 2 of 2 results in") and "**They split 1–1.**" in w.chat()[2]
        assert w.chat()[2].endswith("[Corrected]") and "Corrected" not in w.chat()[1]
    play(cluster, go)


def test_a_corrected_stat_line_is_noticed_too(cluster):
    async def go(w):
        await w.book(1)
        await w.approve(box(401, 60, 50))
        assert "30 rebounds" not in w.chat()[1]
        w.results(box(401, 60, 50, BIG))
        await w.desk.tick(force=True)
        assert "30 rebounds" in w.chat()[1] and w.chat()[1].endswith("[Corrected]") and w.city.sends == 2
    play(cluster, go)


def test_a_removed_result_stops_claiming_anything_until_it_is_settled(cluster):
    async def go(w):
        await w.book()
        await w.approve(box(401, 60, 50))
        await w.approve(box(402, 55, 52))
        w.results(gone=[402])
        await w.desk.tick(force=True)
        assert w.chat()[2] == "Alpha vs Bravo · Result being checked\nA league admin is checking this result."
        assert w.chat()[1].startswith("Alpha 60, Bravo 50\n") and "sweep" not in "".join(w.chat())
        await w.resolve("detach", 402)
        assert w.chat()[2] == "Alpha vs Bravo · Result removed\nThis result no longer counts toward this matchup."
        assert w.chat()[1].startswith("Alpha 60, Bravo 50 · 1 of 2 results in\n")
        await w.approve(box(403, 40, 70))
        assert w.city.sends == 4 and w.chat()[3].startswith("Bravo 70, Alpha 40 · 2 of 2 results in") and "They split 1–1" in w.chat()[3]
    play(cluster, go)


def test_an_unclear_result_waits_for_an_admin(cluster):
    async def go(w):
        await w.book()
        await w.approve(box(401), posted=-60)  # the screenshot is older than the booking
        assert len(w.chat()) == 1
        await w.resolve("attach", 401)
        assert len(w.chat()) == 2 and w.chat()[1].startswith("Alpha 60, Bravo 50 · 1 of 2")
    play(cluster, go)


# ---------------- trouble ----------------
def test_a_post_that_may_have_gone_up_is_found_not_repeated(cluster):
    async def go(w):
        w.city.lose = True
        out = await w.book()
        assert "Booked: 2 games with Bravo" in out.said[0] and len(w.city.messages) == 1  # Discord has it, the bot doesn't know
        w.city.lose, w.city.blind = False, True
        await w.desk.tick()
        assert w.city.sends == 1  # it can't look, so it doesn't risk a second one
        w.city.blind = False
        w.start()
        await w.desk.tick(force=True)
        assert w.city.sends == 1 and len(w.city.messages) == 1
        w.city.lose = True
        await w.approve(box(401))
        w.city.lose = False
        w.start()
        await w.desk.tick(force=True)
        await w.desk.tick(force=True)
        assert w.city.sends == 2 and len(w.city.messages) == 2 and "1 of 2" in w.chat()[1]
    play(cluster, go)


def test_a_lost_preview_of_a_cancelled_matchup_is_still_cancelled(cluster):
    async def go(w):
        w.city.lose = True
        await w.book()
        w.city.lose = False
        await release(w)
        await w.desk.tick()
        assert w.city.sends == 1 and w.chat()[0].startswith("Alpha vs Bravo · Called off")
    play(cluster, go)


def test_no_permission_never_blocks_a_booking_or_a_result(cluster):
    async def go(w):
        w.city.down = True
        w.city.perms = discord.Permissions(view_channel=True)
        out = await w.book()
        assert "Booked: 2 games with Bravo" in out.said[0]
        assert w.post().embed.title == "Alpha vs Bravo · 2 games confirmed"
        await w.approve(box(401))
        assert "1 of 2 results recorded" in w.post().embed.description
        said = (await w.command("game-center-status", ADMIN)).said[0]
        assert "Send Messages" in said and "⚠️ Forbidden" in said
        w.city.down = False
        await w.desk.tick()
        assert [c.split("\n")[0] for c in w.chat()] == ["Alpha 60, Bravo 50 · 1 of 2 results in"]  # too late for a preview, not for the review
    play(cluster, go)


def test_a_missing_table_leaves_game_center_working(cluster):
    async def go(w):
        await w.db.execute("ALTER TABLE pact_private.game_night_posts RENAME TO game_night_elsewhere")
        try:
            assert "Booked: 2 games" in (await w.book()).said[0]
            await w.approve(box(401))
            assert "1 of 2 results recorded" in w.post().embed.description and not w.city.messages
        finally:
            await w.db.execute("ALTER TABLE pact_private.game_night_elsewhere RENAME TO game_night_posts")
    play(cluster, go)


def test_a_post_deleted_in_discord_stays_deleted(cluster):
    async def go(w):
        await w.book()
        w.city.messages.clear()
        await release(w)
        await w.desk.tick()
        assert not w.city.messages and w.city.sends == 1
    play(cluster, go)


def test_off_by_default_and_old_bookings_are_left_alone(cluster):
    async def go(w):
        await w.book()
        assert w.desk.night is None and not w.city.messages
        assert "Game Night: off" in (await w.command("game-center-status", ADMIN)).said[0]
        type(w).channel = str(CITY)
        await w.db.execute("UPDATE pact_private.game_center_bookings SET confirmed_at=confirmed_at-interval '2 hours'")
        w.start()
        await w.approve(box(401))
        assert not w.city.messages  # booked before it was turned on
    play(cluster, go, channel="")


def test_a_test_stays_in_its_channel_and_is_cleaned_up(cluster):
    async def go():
        async with await connect(cluster.uri) as db:
            await reset(db)
            w = Night(cluster.uri, db)
            lab = w.board = City(11)
            w.start()
            people = [SimpleNamespace(id=int(CAP[t]), mention=t) for t in ("Alpha", "Bravo")]
            # Both kinds of post share this channel, and only Game Center's carry pings.
            send = City.send
            async def either(self, content=None, **kw):
                return await (Channel.send(self, content, **kw) if content or "view" in kw else send(self, content, **kw))
            lab.send = either.__get__(lab)
            await w.command("game-center-test", ADMIN, lab, A, people[0], B, people[1])
            await w.ready("Alpha")
            offer = await press(CAP["Bravo"], w.post(), "Challenge Alpha")
            await press(CAP["Bravo"], offer, "Yes, play 1")
            await press(CAP["Alpha"], w.post(), "Accept 1 game")
            assert not w.city.messages
            post = w.post(1)
            assert post.embed.title == "TEST · Alpha vs Bravo · 1 game, up next" and "This is a test" in post.embed.footer.text
            await w.command("game-center-test-end", ADMIN)
            assert not lab.messages and await scalar(db, "SELECT count(*) FROM pact_private.game_night_posts") == 0
    asyncio.run(go())


def test_nothing_reaches_the_site_and_the_rollback_is_clean(cluster):
    async def go(w):
        await w.book()
        assert "night" not in str(await scalar(w.db, "SELECT public.game_center_board()"))
        down = (ROOT / "migrations/011_game_night_rollback.sql").read_text()
        await w.db.execute(down)
        await w.approve(box(401))
        assert "1 of 2 results recorded" in w.post().embed.description
        await w.db.execute((ROOT / "migrations/011_game_night.sql").read_text())
    play(cluster, go)


# ---------------- the words ----------------
def says(league, games=2, a=A, b=B):
    title, body = gn.preview(league, {"a": a, "b": b, "games": games, "released": 0})
    return title + "\n" + body.replace("\u2060", "")


def test_the_preview_uses_last_season_until_both_teams_have_played_enough():
    last = [box(i, 60, 50) for i in range(1, 3)]
    three = says(a_league([box(i, 70, 40) for i in range(401, 404)], last))
    assert "Season 3 Alpha Bravo Record 2-0 0-2 Points 60.0 50.0 Allowed 50.0 60.0" in " ".join(three.split())
    four = says(a_league([box(i, 70, 40) for i in range(401, 405)], last))
    assert "Season 4 Alpha Bravo Record 4-0 0-4" in " ".join(four.split())


def test_meetings_are_told_apart_and_counted():
    last = [box(1, 60, 50), box(2, 41, 48), box(3, 50, 55, playoff=True, label="Semifinals G1"), box(4, 50, 58, playoff=True, label="Semifinals G2")]
    said = says(a_league(last=last))
    assert "**Bravo beat Alpha 2–0 in the Season 3 semifinals.**" in said and "**Can Alpha get one back?**" in said
    assert "Season 3 semifinals: Bravo 55–50 and 58–50\nSeason 3 regular season: Alpha 60–50; Bravo 48–41" in said
    assert "Bravo leads 3–1 all time, playoffs included." in said


def contracts(**teams):
    return [{"team": f"Team {t}", "rows": [[n, n, "2 yrs", 1, 2] for n in names]} for t, names in teams.items()]


def test_traded_players_lead_the_preview():
    trade = {"d": "Dec 17 · 9:00 AM", "team": A, "type": "Trade", "who": ["Bravo2", "Alpha1", "Alpha2"], "note": ""}
    league = a_league(last=[box(1)], transactions=[trade], contracts_s4=contracts(Alpha=["Bravo2", "Alpha3"], Bravo=["Alpha1", "Alpha2"]))
    said = says(league)
    assert "**Alpha1 and Alpha2 face their old team.** Alpha traded both to Bravo for Bravo2 on Dec 17." in said
    assert "**Who got the better end of the trade?**" in said
    league.raw["transactions"] = [{**trade, "d": "Since Dec 10"}]
    assert "for Bravo2.\n" in says(league)  # a vague date is left out
    league.raw["transactions"] = [{**trade, "who": trade["who"] + ["Someone Else"]}]
    assert "**Alpha1 and Alpha2 finished Season 3 with Alpha.**" in says(league)  # not the whole trade, so no trade claim
    league.raw["hidden"] = {"Alpha1": "X"}
    assert "Alpha1" not in says(league)


def test_plain_when_there_is_nothing_on_record():
    said = says(a_league(), games=1)
    assert said == "Alpha vs Bravo · 1 game, up next\nThey've never played each other. **Who takes it?**"
    assert "**Bravo has never beaten Alpha.** Alpha has won both games." in says(a_league(last=[box(1), box(2)]))
    assert "**Bravo gets another shot.** Alpha won the first meeting this season." in says(a_league([box(401)], [box(1)]))


def test_a_review_skips_what_the_box_score_cannot_support():
    gap = box(1, 60, 50, BIG)
    gap["sides"][1]["players"][4].update(note="Graded out", pts=0, reb=0)
    said = gn.review(gap, A, B)
    assert said == "**Standout:** Alpha1 had 20 points and 30 rebounds."  # no table, and nothing about Bravo's total
    short_one = box(1, 60, 50)
    short_one["sides"][0]["pts"] = 61
    assert "```" not in gn.review(short_one, A, B)
    assert gn.review({**gap, "full": False}, A, B) == ""
    unknown = box(1)
    unknown["sides"][0]["players"][0]["fg"] = "10/?"
    assert "Shooting" not in gn.review(unknown, A, B) and "Rebounds" in gn.review(unknown, A, B)
    assert "Alpha1" not in gn.review(box(1, 60, 50, BIG), A, B, hidden={"Alpha1"})
    k = {"a": A, "b": B, "games": 2}
    assert gn.finish([gap, box(2)], k).replace("\u2060", "") == "**Alpha sweeps Bravo 2–0.**"  # the result stands, the combined stats don't


def test_small_numbers_are_not_padded_out_over_two_games():
    said = gn.finish([box(1, star={"reb": 27, "ast": 4}), box(2, star={"reb": 20, "ast": 2})], {"a": A, "b": B, "games": 2})
    assert "Alpha1 had 40 points and 47 rebounds across the two games." in said and "assists" not in said


def test_reading_the_games_file_keeps_every_line():
    files = {"season_meta.json": {"recording_season": 4, "s4": {}}, "games_s4.json": [box(401)]}

    async def gh(method, path):
        return {"content": base64.b64encode(json.dumps(files[path]).encode()).decode()}
    off = asyncio.run(read_official(gh))
    assert off.boxes == {401: box(401)} and off.games[0]["id"] == 401


def test_a_bad_channel_setting_is_off(caplog):
    assert gn.channel_id({}) is None and gn.channel_id({"GAME_NIGHT_CHANNEL": " 12 "}) == 12
    assert gn.channel_id({"GAME_NIGHT_CHANNEL": "#the-city"}) is None and "isn't a channel id" in caplog.text
