"""Game Center rules on a disposable local Postgres. Synthetic teams and accounts only."""
import asyncio
import base64
import datetime as dt
import json
from pathlib import Path

import psycopg
import pytest

from pactbot.game_center import GameCenter, Official, Refused, played_on, read_official
from pactbot.postgres_state import PostgresState
from tests.test_league_schema import LocalPostgres, connect
from tests.test_my_pact_auth import apply_auth_stack

ROOT = Path(__file__).resolve().parents[1]
UP = (ROOT / "migrations/009_game_center.sql").read_text()
UP = UP + (ROOT / "migrations/010_game_center_password.sql").read_text()
DOWN = (ROOT / "migrations/009_game_center_rollback.sql").read_text()
TEAMS = ["Alpha", "Bravo", "Cedar", "Delta"]
CAP = {t: str(900_000_000_000_000_000 + i) for i, t in enumerate(TEAMS)}  # synthetic Discord accounts, long enough that a timestamp can't contain one
NOT_CAPTAIN, NAME_ONLY = "950", "951"
SITE = "https://example.com/"


@pytest.fixture(scope="module")
def cluster():
    with LocalPostgres() as c:
        async def build():
            async with await connect(c.uri) as db:
                await apply_auth_stack(db)
                await db.execute(UP)
        asyncio.run(build())
        yield c


async def reset(db, *, per_pair=2, enabled=True):
    await db.execute("TRUNCATE pact_private.game_center_settings, pact_private.game_center_events, pact_private.players, pact_private.seasons, "
                     "pact_private.teams, pact_private.bot_state CASCADE")
    await db.execute("INSERT INTO pact_private.seasons(season,published) VALUES ('s3',true),('s4',true)")
    links = {"by_id": {}, "verified_by_id": {}, "by_name": {}}
    for t in TEAMS:
        await db.execute("INSERT INTO pact_private.players(player_id,gamertag) VALUES (%s,%s)", (f"p-{t}", f"{t}Cap"))
        await db.execute("INSERT INTO pact_private.teams VALUES (%s,%s)", (f"team-{t.lower()}", f"Team {t}"))
        await db.execute("INSERT INTO pact_private.team_seasons(season,team_id,name,captain_player_id,captain_gamertag) VALUES ('s4',%s,%s,%s,%s)",
                         (f"team-{t.lower()}", f"Team {t}", f"p-{t}", f"{t}Cap"))
        links["by_id"][CAP[t]] = links["verified_by_id"][CAP[t]] = f"{t}Cap"
    await db.execute("INSERT INTO pact_private.players(player_id,gamertag) VALUES ('p-bench','BenchGuy')")
    links["by_id"][NOT_CAPTAIN] = links["verified_by_id"][NOT_CAPTAIN] = "BenchGuy"
    links["by_id"][NAME_ONLY] = "AlphaCap"  # linked in chat, never confirmed by an admin
    await db.execute("INSERT INTO pact_private.bot_state(name,payload) VALUES ('links.json',%s)", (json.dumps(links),))


def play(uri, scenario, **kw):
    """Run scenario(gc, db) on a clean league."""
    async def go():
        async with await connect(uri) as db:
            await reset(db)
            gc = GameCenter(PostgresState(uri), SITE)
            await gc.configure("900", season="s4", games_per_pair=kw.get("per_pair", 2), board_channel_id=1, results_channel_id=2,
                               board_url="https://discord.com/channels/1/1", enabled=True)
            await scenario(gc, db)
    asyncio.run(go())


def game(gid, a="Alpha", b="Bravo", pts=(60, 50), date=""):
    return {"id": gid, "date": date, "sides": [(f"Team {a}", pts[0]), (f"Team {b}", pts[1])]}


def feed(*games, season="s4", final=False):
    return Official(season, final, list(games))


def now(minutes=0):
    return dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=minutes)


async def scalar(db, sql, args=()):
    return (await (await db.execute(sql, args)).fetchone())[0]


async def refused(coro, words):
    with pytest.raises(Refused) as e:
        await coro
    assert words in str(e.value), str(e.value)


async def book(gc, off, home="Alpha", away="Bravo", games=2):
    r = await gc.ready(CAP[home], 60, off)
    c = await gc.challenge(CAP[away], r["ready_id"], games, off)
    k = await gc.accept(CAP[home], c["challenge_id"], off)
    return r["ready_id"], c["challenge_id"], k["booking_id"]


async def approve(gc, off, ids, minutes=1):
    """What the bot does after an admin approves box scores posted `minutes` from now."""
    await gc.sync(off)
    await gc.note_sources("s4", ids, now(minutes), now(minutes))


async def board(db):
    return await scalar(db, "SELECT public.game_center_board()")


def test_before_the_first_game_two_captains_book_two(cluster):
    async def go(gc, db):
        ready, _, _ = await book(gc, feed())
        v = await gc.view(ready)
        assert (v["status"], v["booking"]["games"], v["booking"]["results"]) == ("booked", 2, [])
        b = await board(db)
        assert b["season"] == "s4" and b["problem"] == ""
        assert b["confirmed"][0]["teams"] == ["Team Alpha", "Team Bravo"]
        assert {"teams": ["Team Alpha", "Team Bravo"], "left": 2, "reserved": 2} in b["remaining"]
        assert len(b["remaining"]) == 6  # each pair once
        # The chat's bookings lookup reads the same public board.
        from pactbot.lookup import bookings_text
        said = bookings_text(await gc.board())
        assert "Booked, not played yet: Team Alpha vs Team Bravo (2 games)" in said and CAP["Alpha"] not in said
    play(cluster.uri, go)


def test_only_confirmed_current_captains_get_in(cluster):
    async def go(gc, db):
        for who, words in ((NAME_ONLY, "can't confirm who you are"), ("12345", "request your gamertag"), (NOT_CAPTAIN, "isn't listed as one")):
            await refused(gc.ready(who, 30, feed()), words)
        r = await gc.ready(CAP["Alpha"], 30, feed())
        c = await gc.challenge(CAP["Bravo"], r["ready_id"], 1, feed())
        await refused(gc.accept(CAP["Bravo"], c["challenge_id"], feed()), "Only Alpha's captain")
        await refused(gc.challenge(CAP["Alpha"], r["ready_id"], 1, feed()), "your own team")
        await refused(gc.cancel(CAP["Bravo"], r["ready_id"]), "Only Alpha's captain")
        # A replaced captain loses the buttons at once, and a challenge they sent can't be accepted.
        await db.execute("UPDATE pact_private.team_seasons SET captain_player_id='p-bench' WHERE team_id='team-bravo'")
        await refused(gc.accept(CAP["Alpha"], c["challenge_id"], feed()), "isn't Bravo's captain anymore")
        await refused(gc.ready(CAP["Bravo"], 30, feed()), "isn't listed as one")
        assert (await gc.ready(NOT_CAPTAIN, 30, feed()))["team"] == "Bravo"
    play(cluster.uri, go)


@pytest.mark.parametrize("off,words", [
    (None, "can't read the approved games"),
    (feed(season="s3"), "doesn't agree on which season"),
    (feed(final=True), "regular season is final"),
    (feed(game(401, "Alpha", "Mystery")), "a team I don't recognize"),
])
def test_booking_explains_why_it_is_unavailable(cluster, off, words):
    async def go(gc, db):
        r = await gc.ready(CAP["Alpha"], 60, feed())
        c = await gc.challenge(CAP["Bravo"], r["ready_id"], 1, feed())
        for coro in (gc.ready(CAP["Cedar"], 30, off), gc.offer(CAP["Cedar"], r["ready_id"], off), gc.accept(CAP["Alpha"], c["challenge_id"], off)):
            await refused(coro, words)
        assert await scalar(db, "SELECT count(*) FROM pact_private.game_center_bookings") == 0
        b = await board(db)
        assert b["problem"] and b["ready"] == []  # nobody is shown as ready while booking is off
        assert CAP["Alpha"] not in json.dumps(b)
    play(cluster.uri, go)


def test_counts_go_one_then_two_and_the_same_approval_counts_once(cluster):
    async def go(gc, db):
        ready, _, booking = await book(gc, feed())
        one = feed(game(401))
        for _ in range(2):
            await approve(gc, one, [401])
        v = await gc.view(ready)
        assert [g["game_id"] for g in v["booking"]["results"]] == [401] and v["booking"]["status"] == "confirmed"
        assert (await board(db))["confirmed"][0]["game_ids"] == [401]
        await refused(gc.ready(CAP["Alpha"], 30, one), "already booked with Bravo")
        two = feed(game(401), game(402, pts=(48, 55)))
        await approve(gc, two, [402])
        v = await gc.view(ready)
        assert [g["game_id"] for g in v["booking"]["results"]] == [401, 402] and v["booking"]["status"] == "complete"
        # Both teams are free, but this pair has nothing left.
        r = await gc.ready(CAP["Alpha"], 30, two)
        await refused(gc.challenge(CAP["Bravo"], r["ready_id"], 1, two), "no unbooked regular-season games left")
        assert (await gc.offer(CAP["Cedar"], r["ready_id"], two))["free"] == 2
        await refused(gc.played(CAP["Alpha"], booking), "already closed")
    play(cluster.uri, go)


def test_one_game_left_never_offers_two(cluster):
    async def go(gc, db):
        off = feed(game(401))
        r = await gc.ready(CAP["Alpha"], 60, off)
        assert (await gc.offer(CAP["Bravo"], r["ready_id"], off))["free"] == 1
        await refused(gc.challenge(CAP["Bravo"], r["ready_id"], 2, off), "1 game left to book")
        # Another game is approved between the challenge and the answer.
        c = await gc.challenge(CAP["Bravo"], r["ready_id"], 1, off)
        await refused(gc.accept(CAP["Alpha"], c["challenge_id"], feed(game(401), game(402))), "0 games left")
    play(cluster.uri, go)


def test_racing_accepts_make_exactly_one_booking(cluster):
    async def go(gc, db):
        off = feed()
        # Bravo is wanted from both sides: Alpha and Cedar are both ready, and Bravo has challenged both.
        ra, rc = await gc.ready(CAP["Alpha"], 60, off), await gc.ready(CAP["Cedar"], 60, off)
        ca, cc = await gc.challenge(CAP["Bravo"], ra["ready_id"], 2, off), await gc.challenge(CAP["Bravo"], rc["ready_id"], 2, off)
        cd = await gc.challenge(CAP["Delta"], ra["ready_id"], 1, off)
        bots = [GameCenter(PostgresState(cluster.uri), SITE) for _ in range(2)]  # two running copies
        tries = [bots[i % 2].accept(who, ch, off) for i, (who, ch) in enumerate(
            [(CAP["Alpha"], ca["challenge_id"]), (CAP["Cedar"], cc["challenge_id"]), (CAP["Alpha"], cd["challenge_id"])] * 4)]
        out = await asyncio.gather(*tries, return_exceptions=True)
        won = [x for x in out if isinstance(x, dict)]
        assert all(isinstance(x, (dict, Refused)) for x in out), out
        n = await scalar(db, "SELECT count(*) FROM pact_private.game_center_bookings")
        assert len(won) == n
        assert n in (1, 2)  # Bravo-Cedar and Alpha-Delta can both stand; nobody is in two
        assert await scalar(db, "SELECT count(*) FROM pact_private.game_center_live_teams") == 2 * n
        assert await scalar(db, "SELECT count(*) FROM pact_private.game_center_notices WHERE dedupe_key LIKE 'accepted:%%'", ()) == n
        assert await scalar(db, "SELECT count(*) FROM pact_private.game_center_challenges WHERE status='open'") == 0
    for _ in range(3):
        play(cluster.uri, go)


def test_losing_challenger_is_told_and_repeat_clicks_change_nothing(cluster):
    async def go(gc, db):
        off = feed()
        r = await gc.ready(CAP["Alpha"], 60, off)
        await gc.posted(r["ready_id"], 1, 77)
        b, c = await gc.challenge(CAP["Bravo"], r["ready_id"], 2, off), await gc.challenge(CAP["Cedar"], r["ready_id"], 1, off)
        await refused(gc.challenge(CAP["Bravo"], r["ready_id"], 2, off), "already challenged")
        assert {n["to_discord_ids"][0] for n in await gc.claim_notices()} == {CAP["Alpha"]}
        await gc.accept(CAP["Alpha"], b["challenge_id"], off)
        await refused(gc.accept(CAP["Alpha"], b["challenge_id"], off), "already accepted")
        await refused(gc.accept(CAP["Alpha"], c["challenge_id"], off), "closed")
        told = {n["to_discord_ids"][0]: n["body"] for n in await gc.claim_notices()}
        assert "accepted" in told[CAP["Bravo"]] and "booked another matchup" in told[CAP["Cedar"]]
        assert await GameCenter(PostgresState(cluster.uri)).claim_notices() == []  # a restarted bot sends nothing twice
    play(cluster.uri, go)


def test_the_database_itself_refuses_a_second_live_booking(cluster):
    async def go(gc, db):
        _, _, booking = await book(gc, feed())
        with pytest.raises(psycopg.errors.UniqueViolation):
            await db.execute("INSERT INTO pact_private.game_center_live_teams VALUES ('s4','team-alpha',%s)", (booking,))
    play(cluster.uri, go)


def test_timeouts_decline_and_cancel(cluster):
    async def go(gc, db):
        off = feed()
        r = await gc.ready(CAP["Alpha"], 30, off)
        c = await gc.challenge(CAP["Bravo"], r["ready_id"], 1, off)
        await db.execute("UPDATE pact_private.game_center_challenges SET expires_at=now()-interval '1 second'")
        await refused(gc.accept(CAP["Alpha"], c["challenge_id"], off), "ran out of time")
        c = await gc.challenge(CAP["Bravo"], r["ready_id"], 1, off)  # they can ask again
        await gc.decline(CAP["Alpha"], c["challenge_id"])
        await refused(gc.accept(CAP["Alpha"], c["challenge_id"], off), "already declined")
        # A short window caps the answer time.
        await db.execute("UPDATE pact_private.game_center_ready SET expires_at=now()+interval '1 minute'")
        c = await gc.challenge(CAP["Bravo"], r["ready_id"], 1, off)
        assert c["expires_at"] < now(2)
        await db.execute("UPDATE pact_private.game_center_ready SET expires_at=now()-interval '1 second'")
        assert (await board(db))["ready"] == []  # hidden before the bot has even swept it
        await refused(gc.accept(CAP["Alpha"], c["challenge_id"], off), "closed")
        await refused(gc.offer(CAP["Bravo"], r["ready_id"], off), "The time ran out")
        r = await gc.ready(CAP["Alpha"], 30, off)
        assert (await gc.ready(CAP["Alpha"], 90, off)) | {"expires_at": 0} == r | {"extended": True, "expires_at": 0}
        await gc.cancel(CAP["Alpha"], r["ready_id"])
        await refused(gc.challenge(CAP["Bravo"], r["ready_id"], 1, off), "Alpha cancelled")
    play(cluster.uri, go)


def test_confirmed_games_outlive_the_ready_timer(cluster):
    async def go(gc, db):
        ready, _, _ = await book(gc, feed())
        await db.execute("UPDATE pact_private.game_center_ready SET expires_at=now()-interval '1 hour'")
        await gc.sync(feed())
        assert (await gc.view(ready))["status"] == "booked"
        assert len((await board(db))["confirmed"]) == 1
    play(cluster.uri, go)


def test_release_after_game_one_keeps_the_result(cluster):
    async def go(gc, db):
        ready, _, booking = await book(gc, feed())
        await approve(gc, feed(game(401)), [401])
        await refused(gc.release(CAP["Bravo"], booking, "  "), "short reason")
        await refused(gc.release(CAP["Cedar"], booking, "not mine"), "Only the two captains")
        await gc.release(CAP["Bravo"], booking, "lost a player")
        k = (await gc.view(ready))["booking"]
        assert (k["status"], k["released"], [g["game_id"] for g in k["results"]]) == ("complete", 1, [401])
        assert await scalar(db, "SELECT to_discord_ids FROM pact_private.game_center_notices WHERE dedupe_key LIKE 'released:%%'", ()) == sorted([CAP["Alpha"], CAP["Bravo"]])
        r = await gc.ready(CAP["Alpha"], 30, feed(game(401)))
        assert (await gc.offer(CAP["Bravo"], r["ready_id"], feed(game(401))))["free"] == 1  # it can be booked again
    play(cluster.uri, go)


def test_played_frees_the_teams_but_keeps_the_games_reserved(cluster):
    async def go(gc, db):
        ready, _, booking = await book(gc, feed())
        await gc.played(CAP["Bravo"], booking)
        await refused(gc.played(CAP["Alpha"], booking), "already marked")
        await refused(gc.release(CAP["Alpha"], booking, "changed my mind"), "only a league admin")
        b = await board(db)
        assert b["confirmed"] == [] and b["awaiting"][0]["games"] == 2
        r = await gc.ready(CAP["Alpha"], 30, feed())
        await refused(gc.challenge(CAP["Bravo"], r["ready_id"], 1, feed()), "no unbooked")
        assert await gc.challenge(CAP["Cedar"], r["ready_id"], 2, feed())
        await approve(gc, feed(game(401), game(402)), [401, 402])
        assert (await gc.view(ready))["booking"]["status"] == "complete"
    play(cluster.uri, go)


def test_a_late_earlier_result_goes_to_an_admin(cluster):
    async def go(gc, db):
        ready, _, booking = await book(gc, feed())
        await approve(gc, feed(game(401)), [401], minutes=-30)  # its screenshot was posted before they agreed
        k = (await gc.view(ready))["booking"]
        assert k["results"] == [] and "before the captains agreed" in k["review_note"]
        await refused(gc.release(CAP["Alpha"], booking, "whatever"), "only a league admin")
        assert (await board(db))["confirmed"][0]["needs_admin"] is True
        await gc.resolve("900", booking, "dismiss", "that was last week's game")
        two = feed(game(401), game(402))
        await approve(gc, two, [402])
        k = (await gc.view(ready))["booking"]
        assert [g["game_id"] for g in k["results"]] == [402] and k["review_note"] == ""
        assert await scalar(db, "SELECT detail->>'reason' FROM pact_private.game_center_events WHERE kind='dismissed'") == "that was last week's game"
    play(cluster.uri, go)


@pytest.mark.parametrize("case,words", [("unknown", "when the screenshot was posted"), ("extra", "more games were approved"), ("dated", "dated before"), ("straddle", "before the captains agreed")])
def test_unclear_results_are_never_guessed(cluster, case, words):
    async def go(gc, db):
        ready, _, booking = await book(gc, feed(), games=1)
        games = [game(401, date=(now() - dt.timedelta(days=4)).strftime("%b %d") if case == "dated" else "")] + ([game(402)] if case == "extra" else [])
        off, ids = feed(*games), [g["id"] for g in games]
        await gc.sync(off)
        assert (await gc.view(ready))["booking"]["review_note"] == ""  # gives the approval a moment first
        if case == "unknown":
            await db.execute("UPDATE pact_private.game_center_games SET first_seen_at=now()-interval '5 minutes'")
            await gc.sync(off)
        else:
            await gc.note_sources("s4", ids, now(-20 if case == "straddle" else 1), now(1))
        k = (await gc.view(ready))["booking"]
        assert k["results"] == [] and words in k["review_note"]
        assert [b["unclear"] for b in (await gc.status())["bookings"]] == [ids]
        await refused(gc.resolve("900", booking, "attach", "checked it", 499), "Give the number")
        await gc.resolve("900", booking, "attach", "checked the screenshot", 401)
        k = (await gc.view(ready))["booking"]
        assert k["status"] == "complete" and k["review_note"] == ""
    play(cluster.uri, go)


def test_a_result_only_counts_for_its_own_pair(cluster):
    async def go(gc, db):
        ready, _, booking = await book(gc, feed())
        await approve(gc, feed(game(401, "Alpha", "Cedar")), [401])
        k = (await gc.view(ready))["booking"]
        assert k["results"] == [] and k["review_note"] == ""
        await refused(gc.resolve("900", booking, "attach", "oops wrong one", 401), "isn't an approved game between")
    play(cluster.uri, go)


def test_corrections_are_flagged_and_results_are_never_undone(cluster):
    async def go(gc, db):
        ready, _, booking = await book(gc, feed(), games=1)
        await approve(gc, feed(game(401)), [401])
        await gc.sync(feed(game(401, pts=(61, 50))))  # a score fix just updates
        k = (await gc.view(ready))["booking"]
        assert k["results"][0]["score_a"] == 61 and k["review_note"] == ""
        await gc.sync(feed())  # the game was taken off the site
        k = (await gc.view(ready))["booking"]
        assert k["results"] and "no longer an approved" in k["review_note"]
        await gc.resolve("900", booking, "detach", "removed from the site", 401)
        k = (await gc.view(ready))["booking"]
        assert k["results"] == [] and k["status"] == "pending"
    play(cluster.uri, go)


def test_two_open_bookings_for_a_pair(cluster):
    async def go(gc, db):
        first, _, one = await book(gc, feed(), games=1)
        await gc.played(CAP["Alpha"], one)
        await db.execute("UPDATE pact_private.game_center_bookings SET confirmed_at=now()-interval '2 hours'")
        second, _, _ = await book(gc, feed(), games=1)
        await approve(gc, feed(game(401)), [401], minutes=-60)  # posted between the two bookings
        assert [g["game_id"] for g in (await gc.view(first))["booking"]["results"]] == [401]
        assert (await gc.view(second))["booking"]["results"] == []
    play(cluster.uri, go)


def test_board_is_public_and_private_data_is_not(cluster):
    async def go(gc, db):
        ready, _, booking = await book(gc, feed())
        await gc.ready(CAP["Cedar"], 60, feed())
        await db.execute("UPDATE pact_private.game_center_bookings SET review_note='private words'")
        for role in ("anon", "authenticated"):
            await db.execute(f"SET ROLE {role}")
            b = await board(db)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                await db.execute("SELECT * FROM pact_private.game_center_bookings")
            await db.execute("RESET ROLE")
            text = json.dumps(b)
            assert set(b) == {"schema_version", "server_time", "enabled", "season", "problem", "games_read_at", "deadline", "board_url", "ready", "confirmed", "awaiting", "remaining"}
            assert set(b["ready"][0]) == {"team", "until"} and set(b["confirmed"][0]) == {"teams", "games", "game_ids", "needs_admin", "updated_at"}
            assert not any(x in text for x in [*CAP.values(), "private words", "Cap", str(booking), str(ready)])
    play(cluster.uri, go)


def test_turning_it_off_closes_the_board(cluster):
    async def go(gc, db):
        r = await gc.ready(CAP["Alpha"], 60, feed())
        await gc.configure("900", season="s4", games_per_pair=2, board_channel_id=1, results_channel_id=2, board_url="https://discord.com/channels/1/1", enabled=False)
        assert set(await board(db)) == {"schema_version", "server_time", "enabled"}
        assert (await gc.view(r["ready_id"]))["status"] == "expired"
        await refused(gc.ready(CAP["Alpha"], 60, feed()), "isn't open")
        await refused(gc.configure("900", season="s9", games_per_pair=2, board_channel_id=1, results_channel_id=2, board_url="https://discord.com/channels/1/1", enabled=True), "isn't set up")
    play(cluster.uri, go)


def test_rollback_removes_only_game_center():
    with LocalPostgres() as c:
        async def go():
            async with await connect(c.uri) as db:
                await apply_auth_stack(db)
                objects = "SELECT array_agg(x ORDER BY x) FROM (SELECT oid::regclass::text x FROM pg_class WHERE relnamespace IN ('pact_private'::regnamespace,'public'::regnamespace) " \
                          "UNION SELECT oid::regprocedure::text FROM pg_proc WHERE pronamespace IN ('pact_private'::regnamespace,'public'::regnamespace)) y"
                before = await scalar(db, objects)
                await db.execute(UP)
                assert await scalar(db, objects) != before
                await db.execute(DOWN)
                assert await scalar(db, objects) == before
                await db.execute(UP)  # and it can go back on
        asyncio.run(go())


def test_reading_the_sites_files():
    files = {"season_meta.json": {"recording_season": "4", "s4": {"playoff_ids": [403]}},
             "games_s4.json": [{"id": i, "date": "Dec 24", "sides": [{"team": "Team Alpha", "pts": 60}, {"team": "Team Bravo", "pts": 50}]} for i in (401, 403)]}

    async def gh(method, path):
        return {"content": base64.b64encode(json.dumps(files[path]).encode()).decode()}
    off = asyncio.run(read_official(gh))
    assert (off.season, off.final, [g["id"] for g in off.games]) == ("s4", False, [401])  # playoff games stay out
    files["season_meta.json"]["s4"]["regular_season_final"] = True
    assert asyncio.run(read_official(gh)).final
    files["games_s4.json"].append(files["games_s4.json"][0])
    assert asyncio.run(read_official(gh)) is None
    files.pop("season_meta.json")
    assert asyncio.run(read_official(gh)) is None


def test_game_dates_land_in_the_nearest_year():
    assert played_on("Dec 30", dt.date(2027, 1, 2)) == dt.date(2026, 12, 30)
    assert played_on("Jan 2", dt.date(2026, 12, 31)) == dt.date(2027, 1, 2)
    assert played_on("", dt.date(2026, 12, 31)) is None
