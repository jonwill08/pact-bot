"""Game Center rules: ready posts, challenges, bookings and matching approved games. No Discord code here.

Every change runs in one database transaction that first takes a single league-wide lock, so two captains, a double
click or a second copy of the bot can never book the same team twice. The tables (migrations/009_game_center.sql)
refuse it as well. Who is a captain is looked up in the database on every action, never from names.

Approved games come from the site's games file, read fresh from GitHub. Nothing here writes to it.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .playoffs import is_playoffs
from .recap import short

log = logging.getLogger("pactbot.game_center")

WINDOWS = (30, 60, 90)       # minutes a team can say it's ready for
ANSWER_MINUTES = 5           # how long the ready captain has to answer a challenge
SOURCE_WAIT = "3 minutes"    # how long a new game waits for its screenshot times before an admin is asked
LOCK = 7_042_009             # any fixed number: the one lock every change takes

PROBLEMS = {
    "not_checked": "I haven't checked the season's approved games yet. Try again in a minute.",
    "feed_unreadable": "I can't read the approved games right now, so I can't tell how many you have left. Try again in a few minutes.",
    "season_mismatch": "The league data doesn't agree on which season is being played, so booking is off until an admin checks it.",
    "season_over": "The regular season is final, so there are no games left to book.",
    "unknown_team": "An approved game has a team I don't recognize, so the counts can't be trusted. An admin needs to check it.",
}


class Refused(Exception):
    """The action isn't allowed. The text is shown to the person who tried it."""


@dataclass
class Official:
    """What the site's files say: the season being recorded and its approved regular-season games."""
    season: str
    final: bool
    games: list[dict] = field(default_factory=list)
    boxes: dict[int, dict] = field(default_factory=dict)  # the same games by id, as published, with every player's line


def plural(n: int) -> str:
    return f"{n} game" + ("" if n == 1 else "s")


def played_on(text, today: dt.date) -> dt.date | None:
    """'Dec 24' -> a date in the year that puts it closest to today. None when it isn't written that way."""
    for fmt in ("%b %d %Y", "%B %d %Y"):
        try:
            days = [dt.datetime.strptime(f"{str(text).strip()} {y}", fmt).date() for y in (today.year - 1, today.year, today.year + 1)]
        except ValueError:
            continue
        return min(days, key=lambda d: abs(d - today))
    return None


async def read_official(gh) -> Official | None:
    """`gh` is Agent._gh. None when anything about the files can't be read or trusted."""
    async def load(path):
        return json.loads(base64.b64decode((await gh("GET", path))["content"]))
    try:
        meta = await load("season_meta.json")
        season = f"s{int(meta['recording_season'])}"
        info = meta.get(season) or {}
        playoff = {int(i) for i in info.get("playoff_ids") or []}
        rows, boxes = [], {}
        for g in await load("games.json" if season == "s1" else f"games_{season}.json"):
            if int(g["id"]) in playoff:
                continue
            a, b = g["sides"]
            rows.append({"id": int(g["id"]), "date": g.get("date") or "", "sides": [(a["team"], int(a["pts"])), (b["team"], int(b["pts"]))]})
            boxes[int(g["id"])] = g
        if len({r["id"] for r in rows}) != len(rows):
            raise ValueError("a game id appears twice")
        return Official(season, is_playoffs(info), rows, boxes)
    except Exception:
        log.exception("couldn't read the approved games")
        return None


class GameCenter:
    def __init__(self, state, site: str = ""):
        self.state, self.site = state, site

    # ---------------- transactions ----------------
    @asynccontextmanager
    async def _db(self, op="write"):
        async with self.state.connection("game_center", op) as db:
            db.row_factory = dict_row
            yield db

    @staticmethod
    async def _one(db, sql, args=()):
        return await (await db.execute(sql, args)).fetchone()

    @staticmethod
    async def _all(db, sql, args=()):
        return await (await db.execute(sql, args)).fetchall()

    async def _run(self, action, official=False):
        """Lock, read in approved games, close what has expired, then run `action(db, settings)`.

        `official` is False for actions that don't depend on game counts. A refusal undoes only the action itself."""
        refused = result = None
        async with self._db() as db:
            await db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            s = await self._one(db, "SELECT * FROM pact_private.game_center_settings WHERE enabled")
            if s and official is not False:
                s["problem"] = await self._sync(db, s, official)
            if s:
                await self._sweep(db)
            try:
                async with db.transaction():
                    if not s:
                        raise Refused("Game Center isn't open right now.")
                    if official is not False and s["problem"]:
                        raise Refused(PROBLEMS[s["problem"]])
                    result = await action(db, s)
            except Refused as e:
                refused = e
        if refused:
            raise refused
        return result

    async def _event(self, db, season, kind, actor, ready_id=None, booking_id=None, **detail):
        await db.execute("INSERT INTO pact_private.game_center_events(season,kind,actor,ready_id,booking_id,detail) VALUES (%s,%s,%s,%s,%s,%s)",
                         (season, kind, str(actor), ready_id, booking_id, Jsonb(detail)))

    async def _touch(self, db, ready_id):
        await db.execute("UPDATE pact_private.game_center_ready SET rev=rev+1 WHERE ready_id=%s", (ready_id,))

    async def _notice(self, db, key, ready_id, to, body, challenge_id=None):
        if to:
            await db.execute("INSERT INTO pact_private.game_center_notices(dedupe_key,ready_id,challenge_id,to_discord_ids,body) "
                             "VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", (key, ready_id, challenge_id, sorted(set(to)), body))

    # ---------------- who is a captain ----------------
    async def _captain(self, db, season, user_id) -> dict:
        """The team this Discord account captains this season. Needs an admin-confirmed account link.

        During a test it's the team an admin picked for them, and nobody else gets in, real captains included."""
        if await self._testing(db, season):
            row = await self._one(db, "SELECT team_id, t.name FROM pact_private.game_center_testers JOIN pact_private.team_seasons t USING (season, team_id) "
                                      "WHERE season=%s AND discord_id=%s", (season, str(user_id)))
            if not row:
                raise Refused("Game Center is being tested right now, so only the people in the test can use it.")
            return row
        tag = (await self._one(db, "SELECT pact_private.my_pact_account_gamertag(%s) AS tag", (str(user_id),)))["tag"]
        if not tag:
            where = f" at {self.site}#my-pact" if self.site else ""
            raise Refused(f"I can't confirm who you are yet. Sign in to My Pact{where} with this Discord account and request your gamertag. "
                          "Once a league admin confirms it, try again.")
        rows = await self._all(db, "SELECT t.team_id, t.name FROM pact_private.team_seasons t JOIN pact_private.players p "
                                   "ON p.player_id = t.captain_player_id WHERE t.season=%s AND p.gamertag=%s", (season, tag))
        if len(rows) != 1:
            raise Refused(f"Only a current team captain can do this, and {tag} isn't listed as one this season. If that's wrong, tell a league admin.")
        return rows[0]

    async def _captain_ids(self, db, season, team_id) -> list[str]:
        """Confirmed Discord accounts of the team's current captain, for pings."""
        if await self._testing(db, season):
            return [r["discord_id"] for r in await self._all(db, "SELECT discord_id FROM pact_private.game_center_testers WHERE season=%s AND team_id=%s", (season, team_id))]
        return [r["id"] for r in await self._all(
            db, "SELECT e.key AS id FROM pact_private.team_seasons t JOIN pact_private.players p ON p.player_id = t.captain_player_id "
                "JOIN pact_private.bot_state b ON b.name = 'links.json' "
                "CROSS JOIN LATERAL jsonb_each_text(coalesce(b.payload->'verified_by_id','{}'::jsonb)) e "
                "WHERE t.season=%s AND t.team_id=%s AND e.value = p.gamertag AND b.payload->'by_id'->>e.key = e.value", (season, team_id))]

    async def _testing(self, db, season) -> bool:
        return bool(await self._one(db, "SELECT 1 FROM pact_private.game_center_settings WHERE season=%s AND testing", (season,)))

    async def _team(self, db, season, team_id) -> str:
        return short((await self._one(db, "SELECT name FROM pact_private.team_seasons WHERE season=%s AND team_id=%s", (season, team_id)))["name"])

    async def _free(self, db, season, x, y) -> int:
        """Games this pair has left that no booking has reserved."""
        a, b = sorted((x, y))
        row = await self._one(db, "SELECT remaining - reserved AS n FROM pact_private.game_center_pairs(%s) WHERE team_a=%s AND team_b=%s", (season, a, b))
        return row["n"] if row else 0

    async def _not_booked(self, db, season, team_id, you: bool):
        row = await self._one(db, "SELECT b.* FROM pact_private.game_center_live_teams l JOIN pact_private.game_center_bookings b USING (booking_id) "
                                  "WHERE l.season=%s AND l.team_id=%s", (season, team_id))
        if row:
            other = await self._team(db, season, row["team_b"] if row["team_a"] == team_id else row["team_a"])
            if you:
                raise Refused(f"Your team is already booked with {other}. Press **Games played** or **Release games** on that post first.")
            raise Refused(f"{await self._team(db, season, team_id)} is already booked with {other}.")

    # ---------------- approved games ----------------
    async def _sync(self, db, s, official) -> str:
        """Copy approved games into the database, match them to bookings, and say why booking is unavailable ('' = it isn't)."""
        season, problem = s["season"], ""
        published = await self._one(db, "SELECT 1 FROM pact_private.seasons WHERE season=%s AND published", (season,))
        if official is None:
            problem = "feed_unreadable"
        elif official.season != season or not published:
            problem = "season_mismatch"
        else:
            problem = await self._copy_games(db, season, official)
            await self._match(db, season)
            if official.final:
                problem = "season_over"
        read = official is not None and problem != "season_mismatch"
        await db.execute("UPDATE pact_private.game_center_settings SET problem=%s, games_read_at=CASE WHEN %s THEN now() ELSE games_read_at END "
                         "WHERE season=%s", (problem, read, season))
        if problem == "season_over":
            await self._close_ready(db, "The regular season is final.", "TRUE", ())
        return problem

    async def _copy_games(self, db, season, official) -> str:
        teams = {r["name"]: r["team_id"] for r in await self._all(db, "SELECT name, team_id FROM pact_private.team_seasons WHERE season=%s", (season,))}
        have = {r["game_id"]: r for r in await self._all(db, "SELECT * FROM pact_private.game_center_games WHERE season=%s", (season,))}
        today, problem, seen = dt.datetime.now(dt.timezone.utc).date(), "", set()
        for g in official.games:
            sides = sorted((teams.get(t, ""), pts) for t, pts in g["sides"])
            (a, pa), (b, pb) = sides
            if not a or a == b:
                log.warning("approved game %s has an unknown or repeated team", g["id"])
                problem = "unknown_team"
                continue
            seen.add(g["id"])
            old, day = have.get(g["id"]), played_on(g["date"], today)
            if old and (old["team_a"], old["team_b"], old["score_a"], old["score_b"], old["played_on"], old["gone"]) == (a, b, pa, pb, day, False):
                continue
            await db.execute(
                "INSERT INTO pact_private.game_center_games(season,game_id,team_a,team_b,score_a,score_b,played_on) VALUES (%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (season,game_id) DO UPDATE SET team_a=excluded.team_a, team_b=excluded.team_b, score_a=excluded.score_a, "
                "score_b=excluded.score_b, played_on=excluded.played_on, gone=false", (season, g["id"], a, b, pa, pb, day))
            if old and old["booking_id"]:
                if (old["team_a"], old["team_b"]) != (a, b):
                    await self._flag(db, [old["booking_id"]], f"Game {g['id']} was corrected and is now between different teams.")
                await self._touch_booking(db, old["booking_id"])
        for gid, old in have.items():
            if gid not in seen and not old["gone"]:
                await db.execute("UPDATE pact_private.game_center_games SET gone=true WHERE season=%s AND game_id=%s", (season, gid))
                if old["booking_id"]:
                    await self._flag(db, [old["booking_id"]], f"Game {gid} is no longer an approved regular-season game.")
        return problem

    async def _outstanding(self, db, season, a, b) -> list[dict]:
        """This pair's bookings that still wait for results, oldest first, with how many each is short."""
        return await self._all(
            db, "SELECT * FROM (SELECT k.*, k.games - k.released - (SELECT count(*) FROM pact_private.game_center_games g WHERE g.booking_id=k.booking_id)::integer AS short "
                "FROM pact_private.game_center_bookings k WHERE k.season=%s AND k.team_a=%s AND k.team_b=%s AND k.status IN ('confirmed','pending')) x "
                "WHERE short > 0 ORDER BY confirmed_at", (season, a, b))

    async def _match(self, db, season) -> None:
        """Give each new approved game to the booking it belongs to. Anything unclear goes to an admin."""
        fresh = await self._all(db, "SELECT *, first_seen_at > now() - %s::interval AS young FROM pact_private.game_center_games "
                                    "WHERE season=%s AND decision IS NULL AND NOT gone ORDER BY game_id", (SOURCE_WAIT, season))
        pairs: dict[tuple, list] = {}
        for g in fresh:
            pairs.setdefault((g["team_a"], g["team_b"]), []).append(g)
        for (a, b), games in pairs.items():
            waiting = await self._outstanding(db, season, a, b)
            if not waiting:
                await self._decide(db, games, "outside")
                continue
            if any(g["posted_from"] is None and g["young"] for g in games):
                continue  # the approval is still telling us when its screenshots were posted
            why = ""
            if len(games) > sum(k["short"] for k in waiting):
                why = "more games were approved than were agreed"
            plan = []
            for g in games:
                if why:
                    break
                if g["posted_from"] is None:
                    why = "I don't know when the screenshot was posted"
                    break
                fits = [k for k in waiting if k["short"] > 0 and k["confirmed_at"] <= g["posted_from"]]
                straddles = [k for k in waiting if g["posted_from"] < k["confirmed_at"] <= g["posted_to"]]
                if not fits or straddles:
                    why = "the screenshot was posted before the captains agreed"
                elif len(fits) > 1:
                    why = "these teams have two open bookings"
                elif g["played_on"] and g["played_on"] < (fits[0]["confirmed_at"] - dt.timedelta(hours=12)).date():
                    why = "the game is dated before the captains agreed"
                elif g["game_id"] in fits[0]["prior_game_ids"]:
                    why = "it was already approved when the captains agreed"
                else:
                    fits[0]["short"] -= 1
                    plan.append((g, fits[0]))
            if why:
                await self._decide(db, games, "review")
                ids = ", ".join(str(g["game_id"]) for g in games)
                await self._flag(db, [k["booking_id"] for k in waiting], f"Game {ids} needs an admin: {why}.")
                continue
            for g, k in plan:
                await self._link(db, season, g["game_id"], k["booking_id"], "bot")

    async def _decide(self, db, games, decision, by="bot"):
        await db.execute("UPDATE pact_private.game_center_games SET decision=%s, booking_id=NULL, decided_by=%s WHERE season=%s AND game_id=ANY(%s)",
                         (decision, str(by), games[0]["season"], [g["game_id"] for g in games]))

    async def _link(self, db, season, game_id, booking_id, by):
        await db.execute("UPDATE pact_private.game_center_games SET decision='linked', booking_id=%s, decided_by=%s WHERE season=%s AND game_id=%s",
                         (booking_id, str(by), season, game_id))
        await self._event(db, season, "game_recorded", by, booking_id=booking_id, game_id=game_id)
        await self._finish(db, booking_id)

    async def _finish(self, db, booking_id):
        """Close a booking once every agreed game is recorded or released."""
        k = await self._one(db, "SELECT k.*, (SELECT count(*) FROM pact_private.game_center_games g WHERE g.booking_id=k.booking_id) AS done "
                                "FROM pact_private.game_center_bookings k WHERE booking_id=%s", (booking_id,))
        if k["done"] + k["released"] >= k["games"]:
            await db.execute("UPDATE pact_private.game_center_bookings SET status=%s WHERE booking_id=%s", ("complete" if k["done"] else "released", booking_id))
            await db.execute("DELETE FROM pact_private.game_center_live_teams WHERE booking_id=%s", (booking_id,))
            await self._forget_password(db, booking_id)
        await self._touch_booking(db, booking_id)

    async def _touch_booking(self, db, booking_id):
        await db.execute("UPDATE pact_private.game_center_bookings SET updated_at=now() WHERE booking_id=%s", (booking_id,))
        await db.execute("UPDATE pact_private.game_center_ready SET rev=rev+1 WHERE ready_id=(SELECT ready_id FROM pact_private.game_center_bookings WHERE booking_id=%s)", (booking_id,))

    async def _flag(self, db, booking_ids, note):
        for bid in booking_ids:
            await db.execute("UPDATE pact_private.game_center_bookings SET review_note=left(trim(review_note || ' ' || %s), 1000) WHERE booking_id=%s", (note, bid))
            await self._touch_booking(db, bid)

    async def sync(self, official) -> str:
        """The background check. Returns the problem code."""
        async def action(db, s):
            return ""
        try:
            return await self._run(action, official)
        except Refused as e:
            return str(e)

    async def sweep(self) -> None:
        """Close expired posts and challenges."""
        async def action(db, s):
            return None
        try:
            await self._run(action)
        except Refused:
            pass  # not open: there is nothing to close

    async def note_sources(self, season: str, game_ids: list[int], first: dt.datetime, last: dt.datetime) -> None:
        """Remember when the screenshots behind an approval were posted. The games may not have been copied in yet."""
        async def action(db, s):
            if s["season"] == season:
                await db.execute("UPDATE pact_private.game_center_games SET posted_from=%s, posted_to=%s WHERE season=%s AND game_id=ANY(%s) AND posted_from IS NULL "
                                 "AND decision IS NULL", (first, last, season, game_ids))
                await self._match(db, season)
        await self._run(action)

    # ---------------- expiry ----------------
    async def _close_ready(self, db, note, where, args, status="expired"):
        rows = await self._all(db, f"UPDATE pact_private.game_center_ready SET status=%s, closed_note=%s, password='', rev=rev+1 WHERE status='open' AND {where} RETURNING ready_id",
                               (status, note, *args))
        await db.execute("UPDATE pact_private.game_center_challenges SET status='closed' WHERE status='open' AND ready_id=ANY(%s)", ([r["ready_id"] for r in rows],))

    async def _sweep(self, db):
        await self._close_ready(db, "The time ran out.", "expires_at <= now()", ())
        late = await self._all(db, "UPDATE pact_private.game_center_challenges SET status='expired' WHERE status='open' AND expires_at <= now() RETURNING ready_id")
        for ready_id in {r["ready_id"] for r in late}:
            await self._touch(db, ready_id)

    # ---------------- ready posts ----------------
    async def check_captain(self, user_id, official) -> dict:
        """Can this person post that their team is ready? Returns the team, or refuses with the reason."""
        async def action(db, s):
            team = await self._captain(db, s["season"], user_id)
            await self._can_play(db, s["season"], team["team_id"])
            return {"team": short(team["name"])}
        return await self._run(action, official)

    async def _can_play(self, db, season, team_id):
        await self._not_booked(db, season, team_id, you=True)
        row = await self._one(db, "SELECT coalesce(sum(remaining - reserved), 0) AS n FROM pact_private.game_center_pairs(%s) WHERE %s IN (team_a, team_b)", (season, team_id))
        if not row["n"]:
            raise Refused("Your team has no unbooked regular-season games left.")

    async def ready(self, user_id, minutes: int, official, password="") -> dict:
        """Open the team's ready post, or give the open one a new end time. A blank password keeps the one already there."""
        password = self._password(password)
        if minutes not in WINDOWS:
            raise Refused("Pick 30, 60 or 90 minutes.")

        async def action(db, s):
            team = await self._captain(db, s["season"], user_id)
            await self._can_play(db, s["season"], team["team_id"])
            row = await self._one(db, "UPDATE pact_private.game_center_ready SET expires_at=now()+make_interval(mins => %s), password=coalesce(nullif(%s,''),password), rev=rev+1 "
                                      "WHERE season=%s AND team_id=%s AND status='open' RETURNING *", (minutes, password, s["season"], team["team_id"]))
            extended = bool(row)
            if extended:
                await db.execute("UPDATE pact_private.game_center_challenges SET expires_at=least(expires_at,%s) WHERE ready_id=%s AND status='open'", (row["expires_at"], row["ready_id"]))
            else:
                row = await self._one(db, "INSERT INTO pact_private.game_center_ready(season,team_id,opened_by,expires_at,channel_id,password) "
                                          "VALUES (%s,%s,%s,now()+make_interval(mins => %s),%s,%s) RETURNING *",
                                      (s["season"], team["team_id"], str(user_id), minutes, s["board_channel_id"], password))
            await self._event(db, s["season"], "ready_extended" if extended else "ready", user_id, row["ready_id"], minutes=minutes)
            return {"ready_id": row["ready_id"], "extended": extended, "expires_at": row["expires_at"], "team": short(team["name"])}
        return await self._run(action, official)

    async def _open_ready(self, db, ready_id) -> dict:
        r = await self._one(db, "SELECT * FROM pact_private.game_center_ready WHERE ready_id=%s", (ready_id,))
        if not r or r["status"] != "open":
            raise Refused("That ready post is closed. " + (r["closed_note"] if r else ""))
        return r

    async def cancel(self, user_id, ready_id) -> str:
        async def action(db, s):
            r = await self._open_ready(db, ready_id)
            team = await self._captain(db, r["season"], user_id)
            if team["team_id"] != r["team_id"]:
                raise Refused(f"Only {await self._team(db, r['season'], r['team_id'])}'s captain can cancel this.")
            await self._close_ready(db, f"{short(team['name'])} cancelled.", "ready_id=%s", (ready_id,), "cancelled")
            await self._event(db, r["season"], "ready_cancelled", user_id, ready_id)
            return "Cancelled. Your team is no longer listed as ready."
        return await self._run(action)

    # ---------------- challenges ----------------
    async def _may_challenge(self, db, s, user_id, ready_id) -> tuple[dict, dict, int]:
        r = await self._open_ready(db, ready_id)
        team = await self._captain(db, r["season"], user_id)
        if team["team_id"] == r["team_id"]:
            raise Refused("That's your own team's post. Other captains use this button.")
        await self._not_booked(db, r["season"], team["team_id"], you=True)
        free = await self._free(db, r["season"], r["team_id"], team["team_id"])
        host = await self._team(db, r["season"], r["team_id"])
        if free < 1:
            raise Refused(f"You and {host} have no unbooked regular-season games left.")
        if await self._one(db, "SELECT 1 FROM pact_private.game_center_challenges WHERE ready_id=%s AND team_id=%s AND status='open'", (ready_id, team["team_id"])):
            raise Refused(f"You've already challenged {host}. Their captain has a few minutes to answer.")
        return r, team, free

    async def offer(self, user_id, ready_id, official) -> dict:
        """What this captain may ask for: one game, or two when two are left. Changes nothing."""
        async def action(db, s):
            r, _, free = await self._may_challenge(db, s, user_id, ready_id)
            return {"host": await self._team(db, r["season"], r["team_id"]), "free": free}
        return await self._run(action, official)

    async def challenge(self, user_id, ready_id, games: int, official) -> dict:
        async def action(db, s):
            r, team, free = await self._may_challenge(db, s, user_id, ready_id)
            host = await self._team(db, r["season"], r["team_id"])
            if games not in (1, 2) or games > free:
                raise Refused(f"You and {host} have {plural(free)} left to book.")
            c = await self._one(db, "INSERT INTO pact_private.game_center_challenges(ready_id,season,team_id,games,asked_by,expires_at) "
                                    "VALUES (%s,%s,%s,%s,%s,least(now()+make_interval(mins => %s),%s)) RETURNING *",
                                (ready_id, r["season"], team["team_id"], games, str(user_id), ANSWER_MINUTES, r["expires_at"]))
            await self._touch(db, ready_id)
            await self._notice(db, f"challenge:{c['challenge_id']}", ready_id, await self._captain_ids(db, r["season"], r["team_id"]),
                               f"{short(team['name'])} challenged you to {plural(games)}. Answer on the post by <t:{int(c['expires_at'].timestamp())}:t>.", c["challenge_id"])
            await self._event(db, r["season"], "challenge", user_id, ready_id, team=team["team_id"], games=games)
            return {"host": host, "games": games, "expires_at": c["expires_at"], "challenge_id": c["challenge_id"]}
        return await self._run(action, official)

    async def _open_challenge(self, db, user_id, challenge_id) -> tuple[dict, dict]:
        c = await self._one(db, "SELECT * FROM pact_private.game_center_challenges WHERE challenge_id=%s", (challenge_id,))
        if not c:
            raise Refused("That challenge is gone.")
        r = await self._one(db, "SELECT * FROM pact_private.game_center_ready WHERE ready_id=%s", (c["ready_id"],))
        team = await self._captain(db, r["season"], user_id)
        if team["team_id"] != r["team_id"]:
            raise Refused(f"Only {await self._team(db, r['season'], r['team_id'])}'s captain can answer this.")
        if c["status"] != "open":
            raise Refused({"accepted": "You already accepted this one. The games are booked.", "declined": "You already declined this one.",
                           "expired": "That challenge ran out of time. They can send another."}.get(c["status"], "That challenge is closed."))
        return c, r

    async def decline(self, user_id, challenge_id) -> str:
        async def action(db, s):
            c, r = await self._open_challenge(db, user_id, challenge_id)
            await db.execute("UPDATE pact_private.game_center_challenges SET status='declined' WHERE challenge_id=%s", (challenge_id,))
            await self._touch(db, r["ready_id"])
            host = await self._team(db, r["season"], r["team_id"])
            await self._notice(db, f"declined:{challenge_id}", r["ready_id"], await self._captain_ids(db, r["season"], c["team_id"]), f"{host} declined your challenge.", challenge_id)
            await self._event(db, r["season"], "declined", user_id, r["ready_id"], team=c["team_id"])
            return "Declined. You're still listed as ready."
        return await self._run(action)

    async def accept(self, user_id, challenge_id, official) -> dict:
        """Book both teams in one step, after checking everything again."""
        async def action(db, s):
            c, r = await self._open_challenge(db, user_id, challenge_id)
            season, home, away = r["season"], r["team_id"], c["team_id"]
            await self._open_ready(db, r["ready_id"])
            host, guest = await self._team(db, season, home), await self._team(db, season, away)
            try:
                current = (await self._captain(db, season, c["asked_by"]))["team_id"] == away
            except Refused:
                current = False
            if not current:
                raise Refused(f"The person who sent this isn't {guest}'s captain anymore, so it can't be accepted.")
            await self._not_booked(db, season, home, you=True)
            await self._not_booked(db, season, away, you=False)
            free = await self._free(db, season, home, away)
            if c["games"] > free:
                raise Refused(f"You and {guest} only have {plural(free)} left to book now, so this can't be accepted.")
            a, b = sorted((home, away))
            prior = [x["game_id"] for x in await self._all(db, "SELECT game_id FROM pact_private.game_center_games WHERE season=%s AND team_a=%s AND team_b=%s AND NOT gone ORDER BY 1", (season, a, b))]
            k = await self._one(db, "INSERT INTO pact_private.game_center_bookings(ready_id,challenge_id,season,team_a,team_b,games,prior_game_ids) "
                                    "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *", (r["ready_id"], challenge_id, season, a, b, c["games"], prior))
            await db.execute("INSERT INTO pact_private.game_center_live_teams(season,team_id,booking_id) VALUES (%s,%s,%s),(%s,%s,%s)",
                             (season, a, k["booking_id"], season, b, k["booking_id"]))
            await db.execute("UPDATE pact_private.game_center_challenges SET status='accepted' WHERE challenge_id=%s", (challenge_id,))
            await db.execute("UPDATE pact_private.game_center_ready SET status='booked', rev=rev+1 WHERE ready_id=%s", (r["ready_id"],))
            # Everything else either team had open closes in the same step, and anyone left waiting is told why.
            lost = await self._all(db, "SELECT c.*, r.team_id AS host_id FROM pact_private.game_center_challenges c JOIN pact_private.game_center_ready r USING (ready_id) "
                                       "WHERE c.status='open' AND c.season=%s AND (r.team_id=ANY(%s) OR c.team_id=ANY(%s))", (season, [home, away], [home, away]))
            for x in lost:
                await db.execute("UPDATE pact_private.game_center_challenges SET status='closed' WHERE challenge_id=%s", (x["challenge_id"],))
                await self._touch(db, x["ready_id"])
                if x["team_id"] not in (home, away):
                    taken = await self._team(db, season, x["host_id"])
                    await self._notice(db, f"closed:{x['challenge_id']}", x["ready_id"], await self._captain_ids(db, season, x["team_id"]),
                                       f"{taken} just booked another matchup, so your challenge is closed.", x["challenge_id"])
            await self._close_ready(db, f"{guest} booked {plural(c['games'])} with {host}.", "season=%s AND team_id=%s", (season, away), "cancelled")
            await self._notice(db, f"accepted:{challenge_id}", r["ready_id"], await self._captain_ids(db, season, away), f"{host} accepted. You're booked for {plural(c['games'])}. "
                               + ("Press **Game password** on the post to get in." if r["password"] else f"{host} hasn't added a game password yet. You'll get a ping here when they do."), challenge_id)
            await self._event(db, season, "accepted", user_id, r["ready_id"], k["booking_id"], games=c["games"])
            return {"booking_id": k["booking_id"], "guest": guest, "games": c["games"], "password": bool(r["password"])}
        return await self._run(action, official)

    # ---------------- after booking ----------------
    async def _booking(self, db, booking_id) -> dict:
        k = await self._one(db, "SELECT k.*, (SELECT count(*) FROM pact_private.game_center_games g WHERE g.booking_id=k.booking_id)::integer AS done "
                                "FROM pact_private.game_center_bookings k WHERE booking_id=%s", (booking_id,))
        if not k:
            raise Refused("I can't find that booking.")
        return k

    async def _my_booking(self, db, user_id, booking_id) -> tuple[dict, dict]:
        k = await self._booking(db, booking_id)
        team = await self._captain(db, k["season"], user_id)
        if team["team_id"] not in (k["team_a"], k["team_b"]):
            raise Refused("Only the two captains in this matchup can do this.")
        return k, team

    @staticmethod
    def _password(text) -> str:
        password = str(text or "").strip()
        if len(password) > 50:
            raise Refused("Keep the game password to 50 characters.")
        return password

    async def _password_for(self, db, user_id, booking_id) -> tuple[dict, dict, bool]:
        """The matchup's ready post, the other team's captain and whether this person is the one who sets the password."""
        k, team = await self._my_booking(db, user_id, booking_id)
        if k["status"] != "confirmed":
            raise Refused("These games aren't being played anymore, so the password is gone.")
        r = await self._one(db, "SELECT * FROM pact_private.game_center_ready WHERE ready_id=%s", (k["ready_id"],))
        other = k["team_b"] if r["team_id"] == k["team_a"] else k["team_a"]
        return r, {"team_id": other, "name": await self._team(db, k["season"], other), "host": await self._team(db, k["season"], r["team_id"])}, team["team_id"] == r["team_id"]

    async def password(self, user_id, booking_id) -> dict:
        """The game password, for the two booked captains only."""
        async def action(db, s):
            r, guest, mine = await self._password_for(db, user_id, booking_id)
            return {"password": r["password"], "mine": mine, "host": guest["host"], "guest": guest["name"]}
        return await self._run(action)

    async def set_password(self, user_id, booking_id, password) -> str:
        """The captain who posted the ready sets or changes it. The other captain is told to look, never sent the password itself."""
        async def action(db, s):
            new = self._password(password)
            r, guest, mine = await self._password_for(db, user_id, booking_id)
            if not mine:
                raise Refused(f"Only {guest['host']}'s captain can set the game password.")
            if not new:
                raise Refused("Type the game password.")
            if new != r["password"]:
                await db.execute("UPDATE pact_private.game_center_ready SET password=%s WHERE ready_id=%s", (new, r["ready_id"]))
                await self._event(db, r["season"], "password_set", user_id, r["ready_id"], booking_id)
                stamp = (await self._one(db, "SELECT max(event_id) AS n FROM pact_private.game_center_events WHERE ready_id=%s", (r["ready_id"],)))["n"]
                await self._notice(db, f"password:{r['ready_id']}:{stamp}", r["ready_id"], await self._captain_ids(db, r["season"], guest["team_id"]),
                                   f"{guest['host']} {'changed' if r['password'] else 'added'} the game password. Press **Game password** on the post to see it.")
            return f"Saved. Only you and {guest['name']}'s captain can see it."
        return await self._run(action)

    async def _forget_password(self, db, booking_id):
        await db.execute("UPDATE pact_private.game_center_ready SET password='' WHERE ready_id=(SELECT ready_id FROM pact_private.game_center_bookings WHERE booking_id=%s)", (booking_id,))

    async def played(self, user_id, booking_id) -> str:
        """A captain says the games are done. This frees both teams; it never counts as a result."""
        async def action(db, s):
            k, _ = await self._my_booking(db, user_id, booking_id)
            if k["status"] != "confirmed":
                raise Refused("This matchup is already marked as played." if k["status"] == "pending" else "This matchup is already closed.")
            await db.execute("UPDATE pact_private.game_center_bookings SET status='pending', played_at=now() WHERE booking_id=%s", (booking_id,))
            await db.execute("DELETE FROM pact_private.game_center_live_teams WHERE booking_id=%s", (booking_id,))
            await self._forget_password(db, booking_id)
            await self._touch_booking(db, booking_id)
            await self._event(db, k["season"], "played", user_id, k["ready_id"], booking_id)
            return "Marked as played. The results count once an admin approves the box scores. Both teams can ready up again."
        return await self._run(action)

    async def _release(self, db, k, actor, reason, who):
        left = k["games"] - k["released"] - k["done"]
        if left < 1 or k["status"] not in ("confirmed", "pending"):
            raise Refused("There's nothing left to release here.")
        await db.execute("UPDATE pact_private.game_center_bookings SET released=released+%s, review_note='' WHERE booking_id=%s", (left, k["booking_id"]))
        await self._finish(db, k["booking_id"])
        await self._event(db, k["season"], "released", actor, k["ready_id"], k["booking_id"], games=left, reason=reason)
        ids = await self._captain_ids(db, k["season"], k["team_a"]) + await self._captain_ids(db, k["season"], k["team_b"])
        names = f"{await self._team(db, k['season'], k['team_a'])} vs {await self._team(db, k['season'], k['team_b'])}"
        await self._notice(db, f"released:{k['booking_id']}:{k['released'] + left}", k["ready_id"], ids, f"{who} released {plural(left)} from {names}. Reason: {reason}")
        return left

    @staticmethod
    def _reason(text) -> str:
        reason = " ".join(str(text or "").split())[:200]
        if len(reason) < 3:
            raise Refused("Give a short reason.")
        return reason

    async def release(self, user_id, booking_id, reason) -> str:
        """Either captain gives back games that weren't played. Recorded results stay."""
        async def action(db, s):
            why = self._reason(reason)
            k, team = await self._my_booking(db, user_id, booking_id)
            if k["status"] == "pending" or k["review_note"]:
                raise Refused("These games are marked as played or need a check, so only a league admin can release them now.")
            left = await self._release(db, k, user_id, why, short(team["name"]))
            return f"Released {plural(left)}. Both captains have been told."
        return await self._run(action)

    # ---------------- admin ----------------
    async def configure(self, admin, *, season, games_per_pair, board_channel_id, results_channel_id, board_url, enabled, deadline=None) -> None:
        async with self._db() as db:
            await db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            if not await self._one(db, "SELECT 1 FROM pact_private.seasons WHERE season=%s AND published", (season,)):
                raise Refused(f"{season.upper()} isn't set up in the league database.")
            if await self._one(db, "SELECT 1 FROM pact_private.game_center_settings WHERE testing"):
                raise Refused("A test is running. End it with /game-center-test-end first. That clears the test posts and bookings.")
            await db.execute("UPDATE pact_private.game_center_settings SET enabled=false WHERE enabled AND season<>%s", (season,))
            await db.execute(
                "INSERT INTO pact_private.game_center_settings(season,games_per_pair,deadline,board_channel_id,results_channel_id,board_url,enabled,updated_by) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (season) DO UPDATE SET games_per_pair=excluded.games_per_pair, deadline=excluded.deadline, "
                "board_channel_id=excluded.board_channel_id, results_channel_id=excluded.results_channel_id, board_url=excluded.board_url, "
                "enabled=excluded.enabled, problem='not_checked', updated_at=now(), updated_by=excluded.updated_by",
                (season, games_per_pair, deadline, str(board_channel_id), str(results_channel_id), board_url, enabled, str(admin)))
            await self._close_ready(db, "Game Center was turned off.", "NOT EXISTS (SELECT 1 FROM pact_private.game_center_settings s WHERE s.enabled AND s.season=game_center_ready.season)", ())
            await self._event(db, season, "settings", admin, games_per_pair=games_per_pair, enabled=enabled)

    async def board(self) -> dict:
        """The same public board the site shows: no passwords, no Discord ids, no tests."""
        async with self._db("read") as db:
            return (await self._one(db, "SELECT public.game_center_board() AS board"))["board"]

    async def teams(self) -> list[str]:
        """Team names in the newest season, for picking from a list."""
        async with self._db("read") as db:
            return [short(r["name"]) for r in await self._all(db, "SELECT name FROM pact_private.team_seasons WHERE season=(SELECT season FROM pact_private.seasons WHERE published "
                                                                  "ORDER BY length(season) DESC, season DESC LIMIT 1) ORDER BY name")]

    async def start_test(self, admin, *, season, games_per_pair, channel_id, board_url, captains: dict[str, object]) -> list[str]:
        """Open the board for `captains` ({team name: Discord id}) only. Running it again replaces the test."""
        async with self._db() as db:
            await db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            if not await self._one(db, "SELECT 1 FROM pact_private.seasons WHERE season=%s AND published", (season,)):
                raise Refused(f"{season.upper()} isn't set up in the league database.")
            if await self._one(db, "SELECT 1 FROM pact_private.game_center_settings WHERE NOT testing"):
                raise Refused("Game Center is already set up for real, so a test can't run on top of it.")
            if await self._one(db, "SELECT 1 FROM pact_private.game_center_settings"):
                raise Refused("A test is already running. End it with /game-center-test-end first.")
            names = {short(r["name"]).lower(): r for r in await self._all(db, "SELECT team_id, name FROM pact_private.team_seasons WHERE season=%s", (season,))}
            picked = [(names.get(short(t.strip()).lower()), t, str(who)) for t, who in captains.items()]
            for row, t, _ in picked:
                if not row:
                    raise Refused(f"I don't know a team called {t}. Pick one from the list.")
            if len({r["team_id"] for r, _, _ in picked}) < 2 or len({who for *_, who in picked}) < 2:
                raise Refused("A test needs two different teams and two different people.")
            await db.execute("INSERT INTO pact_private.game_center_settings(season,games_per_pair,board_channel_id,results_channel_id,board_url,enabled,testing,updated_by) "
                             "VALUES (%s,%s,%s,%s,%s,true,true,%s)", (season, games_per_pair, str(channel_id), str(channel_id), board_url, str(admin)))
            for row, _, who in picked:
                await db.execute("INSERT INTO pact_private.game_center_testers(season,team_id,discord_id) VALUES (%s,%s,%s)", (season, row["team_id"], who))
            return [short(r["name"]) for r, *_ in picked]

    async def end_test(self) -> list[tuple[str, str]]:
        """Erase everything the test made. Returns its Discord messages as (channel id, message id), to delete.

        Only a test can be erased: a real board's bookings and history have no way through here."""
        async with self._db() as db:
            await db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            s = await self._one(db, "SELECT season FROM pact_private.game_center_settings WHERE testing")
            if not s:
                raise Refused("No test is running.")
            season = s["season"]
            posts = await self._all(db, "SELECT channel_id, message_id FROM pact_private.game_center_ready WHERE season=%s AND message_id IS NOT NULL "
                                        "UNION ALL SELECT r.channel_id, n.message_id FROM pact_private.game_center_notices n JOIN pact_private.game_center_ready r USING (ready_id) "
                                        "WHERE r.season=%s AND n.message_id IS NOT NULL AND n.removed_at IS NULL", (season, season))
            await db.execute("DELETE FROM pact_private.game_center_notices WHERE ready_id IN (SELECT ready_id FROM pact_private.game_center_ready WHERE season=%s)", (season,))
            for table in ("games", "live_teams", "bookings", "challenges", "ready", "events", "testers", "settings"):
                await db.execute(f"DELETE FROM pact_private.game_center_{table} WHERE season=%s", (season,))
            return [(p["channel_id"], p["message_id"]) for p in posts]

    async def status(self) -> dict:
        async with self._db("read") as db:
            s = await self._one(db, "SELECT * FROM pact_private.game_center_settings ORDER BY enabled DESC, updated_at DESC LIMIT 1")
            rows = await self._all(db, "SELECT k.*, ta.name AS a, tb.name AS b, (SELECT count(*) FROM pact_private.game_center_games g WHERE g.booking_id=k.booking_id)::integer AS done, "
                                       "ARRAY(SELECT g.game_id FROM pact_private.game_center_games g WHERE g.season=k.season AND g.team_a=k.team_a AND g.team_b=k.team_b AND g.decision='review') AS unclear "
                                       "FROM pact_private.game_center_bookings k JOIN pact_private.team_seasons ta ON (ta.season,ta.team_id)=(k.season,k.team_a) "
                                       "JOIN pact_private.team_seasons tb ON (tb.season,tb.team_id)=(k.season,k.team_b) "
                                       "WHERE k.status IN ('confirmed','pending') OR k.review_note<>'' ORDER BY k.confirmed_at") if s else []
            return {"settings": s, "bookings": rows}

    async def resolve(self, admin, booking_id, action_name: str, reason, game_id: int | None = None) -> str:
        """An admin fixes a stuck booking: attach or detach a game, dismiss the warning, or release what's left. Always with a reason."""
        async def action(db, s):
            why = self._reason(reason)
            k = await self._booking(db, booking_id)
            season = k["season"]
            if action_name == "release":
                left = await self._release(db, k, admin, why, "A league admin")
                await self._settle(db, k)
                return f"Released {plural(left)}."
            if action_name == "dismiss":
                rows = await self._all(db, "SELECT * FROM pact_private.game_center_games WHERE season=%s AND team_a=%s AND team_b=%s AND decision='review'", (season, k["team_a"], k["team_b"]))
                if rows:
                    await self._decide(db, rows, "outside", admin)
                await self._settle(db, k)
                await self._event(db, season, "dismissed", admin, k["ready_id"], booking_id, reason=why, games=[r["game_id"] for r in rows])
                return "Cleared. The booking keeps waiting for its own results."
            g = await self._one(db, "SELECT * FROM pact_private.game_center_games WHERE season=%s AND game_id=%s", (season, game_id)) if game_id else None
            if not g:
                raise Refused("Give the number of an approved regular-season game from this season.")
            if action_name == "detach":
                if g["booking_id"] != k["booking_id"]:
                    raise Refused(f"Game {game_id} isn't attached to this booking.")
                await self._decide(db, [g], "outside", admin)
                await db.execute("UPDATE pact_private.game_center_bookings SET status='pending', review_note='' WHERE booking_id=%s AND status='complete'", (booking_id,))
                await self._touch_booking(db, booking_id)
                await self._event(db, season, "detached", admin, k["ready_id"], booking_id, reason=why, game_id=game_id)
                return f"Detached game {game_id}. The approved result itself hasn't changed."
            if g["gone"] or (g["team_a"], g["team_b"]) != (k["team_a"], k["team_b"]):
                raise Refused(f"Game {game_id} isn't an approved game between these two teams.")
            if g["booking_id"]:
                raise Refused(f"Game {game_id} already counts toward a booking.")
            if k["status"] not in ("confirmed", "pending") or k["done"] + k["released"] >= k["games"]:
                raise Refused("This booking already has all its results.")
            await self._link(db, season, game_id, booking_id, admin)
            await self._settle(db, k)
            await self._event(db, season, "attached", admin, k["ready_id"], booking_id, reason=why, game_id=game_id)
            return f"Attached game {game_id}."
        return await self._run(action)

    async def _settle(self, db, k):
        """After an admin fix: once the pair has nothing unclear left, take the warning off its bookings."""
        pair = (k["season"], k["team_a"], k["team_b"])
        if not await self._outstanding(db, *pair):
            await db.execute("UPDATE pact_private.game_center_games SET decision='outside' WHERE season=%s AND team_a=%s AND team_b=%s AND decision='review'", pair)
        if not await self._one(db, "SELECT 1 FROM pact_private.game_center_games WHERE season=%s AND team_a=%s AND team_b=%s AND decision='review'", pair):
            for row in await self._all(db, "UPDATE pact_private.game_center_bookings SET review_note='' WHERE season=%s AND team_a=%s AND team_b=%s AND review_note<>'' RETURNING booking_id", pair):
                await self._touch_booking(db, row["booking_id"])

    # ---------------- what Discord should show ----------------
    async def stale_posts(self) -> list:
        """Ready posts whose Discord message is behind. A post that never went up is skipped once it's closed."""
        async with self._db("read") as db:
            return [r["ready_id"] for r in await self._all(db, "SELECT ready_id FROM pact_private.game_center_ready WHERE posted_rev < rev "
                                                              "AND (message_id IS NOT NULL OR status IN ('open','booked')) ORDER BY created_at LIMIT 20")]

    async def recent_results(self) -> list:
        """Posts with a result from the last two days, to check their links after a restart."""
        async with self._db("read") as db:
            return [r["ready_id"] for r in await self._all(db, "SELECT DISTINCT k.ready_id FROM pact_private.game_center_bookings k JOIN pact_private.game_center_games g USING (booking_id) "
                                                              "JOIN pact_private.game_center_ready r ON r.ready_id=k.ready_id WHERE g.first_seen_at > now()-interval '2 days' AND r.message_id IS NOT NULL")]

    async def view(self, ready_id) -> dict | None:
        """Everything one post shows."""
        async with self._db("read") as db:
            r = await self._one(db, "SELECT r.*, t.name AS team, s.results_channel_id, s.board_url, s.testing FROM pact_private.game_center_ready r "
                                    "JOIN pact_private.team_seasons t USING (season, team_id) JOIN pact_private.game_center_settings s USING (season) WHERE ready_id=%s", (ready_id,))
            if not r:
                return None
            del r["password"]  # nothing that draws the public post ever holds it
            r["team"] = short(r["team"])
            r["opponents"] = [dict(x, name=short(x["name"])) for x in await self._all(
                db, "SELECT t.name, p.remaining, p.reserved FROM pact_private.game_center_pairs(%s) p JOIN pact_private.team_seasons t "
                    "ON t.season=%s AND t.team_id=CASE WHEN p.team_a=%s THEN p.team_b ELSE p.team_a END "
                    "WHERE %s IN (p.team_a,p.team_b) AND p.remaining > 0 ORDER BY p.remaining - p.reserved DESC, t.name", (r["season"], r["season"], r["team_id"], r["team_id"]))]
            r["challenges"] = [dict(x, team=short(x["team"])) for x in await self._all(
                db, "SELECT c.*, t.name AS team FROM pact_private.game_center_challenges c JOIN pact_private.team_seasons t USING (season, team_id) WHERE ready_id=%s ORDER BY c.created_at", (ready_id,))]
            k = r["booking"] = await self._one(
                db, "SELECT k.*, ta.name AS a, tb.name AS b FROM pact_private.game_center_bookings k JOIN pact_private.team_seasons ta ON (ta.season,ta.team_id)=(k.season,k.team_a) "
                    "JOIN pact_private.team_seasons tb ON (tb.season,tb.team_id)=(k.season,k.team_b) WHERE ready_id=%s", (ready_id,))
            if k:
                k["a"], k["b"] = short(k["a"]), short(k["b"])
                k["results"] = await self._all(db, "SELECT * FROM pact_private.game_center_games WHERE booking_id=%s ORDER BY game_id", (k["booking_id"],))
            return r

    async def posted(self, ready_id, rev, message_id) -> None:
        async with self._db() as db:
            await db.execute("UPDATE pact_private.game_center_ready SET posted_rev=greatest(posted_rev,%s), message_id=coalesce(message_id,%s) WHERE ready_id=%s", (rev, str(message_id), ready_id))

    async def claim_notices(self) -> list[dict]:
        """Pings to send now. Claimed before sending: a crash can lose one, but can't send it twice."""
        async with self._db() as db:
            return await self._all(db, "UPDATE pact_private.game_center_notices n SET sent_at=now() FROM pact_private.game_center_ready r "
                                       "WHERE r.ready_id=n.ready_id AND n.sent_at IS NULL AND n.created_at > now()-interval '10 minutes' AND r.message_id IS NOT NULL "
                                       "AND (n.dedupe_key NOT LIKE 'challenge:%%' OR EXISTS (SELECT 1 FROM pact_private.game_center_challenges c WHERE c.challenge_id=n.challenge_id AND c.status='open' AND c.expires_at > now())) "
                                       "RETURNING n.*, r.channel_id, r.message_id AS post_id", ())

    async def notice_sent(self, key, message_id) -> None:
        async with self._db() as db:
            await db.execute("UPDATE pact_private.game_center_notices SET message_id=%s WHERE dedupe_key=%s", (str(message_id), key))

    async def old_notices(self) -> list[dict]:
        """'You've been challenged' pings to delete because the challenge has been answered or has run out."""
        async with self._db() as db:
            return await self._all(db, "UPDATE pact_private.game_center_notices n SET removed_at=now() FROM pact_private.game_center_challenges c, pact_private.game_center_ready r "
                                       "WHERE c.challenge_id=n.challenge_id AND r.ready_id=n.ready_id AND n.dedupe_key LIKE 'challenge:%%' AND n.message_id IS NOT NULL "
                                       "AND n.removed_at IS NULL AND c.status<>'open' RETURNING n.message_id, r.channel_id", ())
