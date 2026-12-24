"""Game Night: a preview when captains book a matchup, and a review of each game once its result is approved.

Off unless GAME_NIGHT_CHANNEL holds a channel id. It hangs off Game Center's own refresh and only reads: bookings and
approved results belong to game_center.py, and a post that fails here can't undo either. Every word comes from a template
and published numbers. If a number is missing, the line it would be in is left out.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from uuid import UUID

import discord
from psycopg.rows import dict_row

from .recap import game_score, short
from .storylines import _last_season, _last_team, _names, _roster

log = logging.getLogger("pactbot.game_night")

GOLD, GREEN, GREY = 0xE0B060, 0x3BA55D, 0x7A8594
ENOUGH = 4                  # games each team needs before this season's averages replace last season's
FRESH = "1 hour"            # a preview that couldn't go up by then is no longer news
KEEP_TRYING = "1 day"       # the same for a review
STATS = ("reb", "ast", "stl", "to")
BOTH = " across the two games"


def channel_id(env=None) -> int | None:
    text = ((env or os.environ).get("GAME_NIGHT_CHANNEL") or "").strip()
    if text and not text.isdigit():
        log.warning("GAME_NIGHT_CHANNEL isn't a channel id, so Game Night is off")
    return int(text) if text.isdigit() else None


def score(x, y) -> str:
    return f"{x}\u2060–\u2060{y}"  # word joiners keep a score on one line


def table(rows) -> str:
    """Two teams side by side, narrow enough for a phone."""
    wide = max(5, *(len(str(c)) for r in rows for c in r[1:])) + 2
    return "```\n" + "\n".join(f"{r[0]:<9}{r[1]!s:>{wide}}{r[2]!s:>{wide}}" for r in rows) + "\n```"


# ---------------- reading box scores ----------------
def _shots(x) -> tuple[int, int | None]:
    """'5/12' -> (5, 12). The oldest box scores have '5/?', which has no known attempts."""
    a, _, b = str(x or "0/0").partition("/")
    return int(a) if a.isdigit() else 0, int(b) if b.isdigit() else None


def totals(side: dict) -> dict:
    """The same sums as the site's team stats page. Points are the team's score."""
    out = {"pts": side["pts"], **{k: sum(p.get(k) or 0 for p in side["players"]) for k in STATS}}
    for k in ("fg", "tp"):
        shots = [_shots(p.get(k)) for p in side["players"]]
        out[k] = sum(m for m, _ in shots)
        out[k + "a"] = None if any(a is None for _, a in shots) else sum(a for _, a in shots)
    return out


def _live(side: dict) -> list[dict]:
    return [p for p in side["players"] if p.get("p") and p.get("note") != "Graded out"]


def whole(game: dict) -> bool:
    """Can this box score's team totals be quoted? Not when a line is missing or doesn't add up to the score."""
    return bool(game.get("full")) and all(
        len(_live(s)) == len(s["players"]) > 0 and sum(p.get("pts") or 0 for p in s["players"]) == s["pts"] for s in game["sides"])


def _sides(game: dict, a: str, b: str) -> tuple[dict, dict] | None:
    by = {s["team"]: s for s in game["sides"]}
    return (by[a], by[b]) if set(by) == {a, b} else None


# ---------------- the preview ----------------
def _averages(league, season: str, team: str) -> tuple[int, dict]:
    mine = [(s, o) for g in league.games(season) if not g.get("playoff") for s, o in (g["sides"], g["sides"][::-1]) if s["team"] == team]
    n = len(mine)
    if not n:
        return 0, {}
    lines = [totals(s) for s, _ in mine]
    avg = {k: f"{sum(x[k] for x in lines) / n:.1f}" for k in ("pts", "reb", "tp", "stl")}
    won = sum(s["pts"] > o["pts"] for s, o in mine)
    return n, {**avg, "allowed": f"{sum(o['pts'] for _, o in mine) / n:.1f}", "record": f"{won}-{n - won}"}


def team_table(league, a: str, b: str) -> str:
    """This season once both teams have played enough, otherwise the newest one they both finished."""
    now = league.recording
    for s in [now] + [s for s in reversed(league.seasons()) if s != now]:
        (na, x), (nb, y) = _averages(league, s, a), _averages(league, s, b)
        if min(na, nb) >= (ENOUGH if s == now else 1):
            return table([(f"Season {s}", short(a), short(b))] + [(label, x[k], y[k]) for label, k in (
                ("Record", "record"), ("Points", "pts"), ("Allowed", "allowed"), ("Rebounds", "reb"), ("Threes", "tp"), ("Steals", "stl"))])
    return ""


def _stage(game: dict) -> str:
    """'Semifinals G2' -> 'semifinals'. '' for the regular season."""
    return str(game.get("label") or "").rsplit(" G", 1)[0] if game.get("playoff") else ""


def meetings(league, a: str, b: str) -> list[dict]:
    """Every time they've played, newest first, a season's playoffs apart from its regular season."""
    out = []
    for s in reversed(league.seasons()):
        groups: dict[str, list] = {}
        for g in league.games(s):
            sides = _sides(g, a, b)
            if sides and sides[0]["pts"] != sides[1]["pts"]:
                groups.setdefault(_stage(g), []).append((sides[0]["pts"], sides[1]["pts"]))
        for stage in sorted(groups, key=lambda x: x == ""):  # playoffs come after the regular season, so they're newer
            out.append({"season": s, "stage": stage, "scores": groups[stage]})
    return out


def _where(m: dict) -> str:
    stage = m["stage"]
    if stage.startswith("Round"):
        return f"Season {m['season']} playoffs, {stage}"
    return f"Season {m['season']} " + ("regular season" if not stage else stage if stage.startswith("Final") else stage.lower())


def _tally(m: dict, a: str, b: str) -> str:
    won = [(short(a), [score(x, y) for x, y in m["scores"] if x > y]), (short(b), [score(y, x) for x, y in m["scores"] if y > x])]
    return "; ".join(f"{t} {_names(s)}" for t, s in sorted(won, key=lambda w: -len(w[1])) if s)


def _wins(m: dict) -> tuple[int, int]:
    return sum(x > y for x, y in m["scores"]), sum(y > x for x, y in m["scores"])


def _moved(league, a: str, b: str) -> list[tuple[str, str, str]]:
    """(player, old team, new team) for everyone on one team now who finished last season with the other."""
    prev, hidden, out = _last_season(league), set(league.raw.get("hidden") or {}), []
    for new, old in ((a, b), (b, a)) if prev else ():
        out += [(n, old, new) for n in _roster(league, new) if n not in hidden and _last_team(league, prev, n) == old]
    return out


def _trade(league, moved: list[tuple[str, str, str]]) -> tuple[list[str], str] | None:
    """The newest trade made up only of these players: (who the bigger side sent, the sentence)."""
    way = {n: (old, new) for n, old, new in moved}
    for t in reversed(league.raw.get("transactions") or []):
        who = t.get("who") or []
        if t.get("type") != "Trade" or not who or not set(who) <= set(way):
            continue
        old, new = way[who[0]]
        sent, got = [n for n in who if way[n][0] == old], [n for n in who if way[n][0] == new]
        if len(got) > len(sent):
            old, new, sent, got = new, old, got, sent
        day = str(t.get("d") or "").split(" · ")[0]
        day = day if re.fullmatch(r"[A-Z][a-z]{2} \d{1,2}", day) else ""
        what = _names(sent) if len(sent) < 2 else "both" if len(sent) == 2 else f"all {'three' if len(sent) == 3 else len(sent)}"
        return sent, f"{short(old)} traded {what} to {short(new)}" + (f" for {_names(got)}" if got else "") + (f" on {day}." if day else ".")
    return None


def headline(league, a: str, b: str, met: list[dict], games: int) -> tuple[str, str]:
    """(the reason to look, the question to argue about). The reason is '' when nothing on record gives one."""
    A, B = short(a), short(b)
    plain = "Does anyone take both?" if games == 2 else "Who takes it?"
    now = next((m for m in met if m["season"] == league.recording and not m["stage"]), None)
    if now:
        x, y = _wins(now)
        if x == y:
            return "**They've split so far this season.**", "Who settles it?"
        up, down = (A, B) if x > y else (B, A)
        how = "won the first meeting" if x + y == 1 else f"leads {score(max(x, y), min(x, y))}"
        return f"**{down} gets another shot.** {up} {how} this season.", f"Can {down} answer?"
    moved = _moved(league, a, b)
    if moved:
        trade = _trade(league, moved)
        if trade:
            who, how = trade
            return f"**{_names(who)} {'faces an' if len(who) == 1 else 'face their'} old team.** {how}", "Who got the better end of the trade?"
        teams = [(o, n) for _, o, n in moved]
        old, new = max(teams, key=teams.count)
        who = _names([n for n, o, _ in moved if o == old][:3])
        return f"**{who} finished Season {_last_season(league)} with {short(old)}.** This time it's for {short(new)}.", f"Can {who} beat {short(old)}?"
    if not met:
        return "", plain
    x, y = (sum(w) for w in zip(*map(_wins, met)))
    if min(x, y) == 0 and x + y > 1:
        up, down = (A, B) if x else (B, A)
        return f"**{down} has never beaten {up}.** {up} has won {'both games' if x + y == 2 else f'all {x + y}'}.", f"Is this when {down} gets one?"
    last = met[0]
    x, y = _wins(last)
    if x == y:
        by = max(abs(p - q) for p, q in last["scores"])
        both = f"both Season {last['season']} games" if x == 1 else f"their Season {last['season']} games"
        return (f"**{both[0].upper()}{both[1:]} were decided by {by} points or fewer.** Each team won {'one' if x == 1 else x}." if 1 < by <= 5
                else f"**They split {both.replace('both', 'their two')}.**"), "Who settles it?"
    up, down = (A, B) if x > y else (B, A)
    if last["stage"]:
        return f"**{up} beat {down} {score(max(x, y), min(x, y))} in the {_where(last)}.**", f"Can {down} get one back?"
    return f"**{up} won their last season series {score(max(x, y), min(x, y))}.**", f"Can {down} answer?"


def preview(league, k: dict) -> tuple[str, str]:
    """(title, body) for a booking that has just been agreed."""
    a, b, games = k["a"], k["b"], k["games"] - k["released"]
    met = meetings(league, a, b)
    why, ask = headline(league, a, b, met, games)
    x, y = (sum(w) for w in zip(*map(_wins, met))) if met else (0, 0)
    history = "They've never played each other."
    if met:
        lead = f"They're tied {score(x, y)}" if x == y else f"{short(a if x > y else b)} leads {score(max(x, y), min(x, y))}"
        history = "**Last time they met**\n" + "\n".join(f"{_where(m)}: {_tally(m, a, b)}" for m in met[:3]) + f"\n\n{lead} all time{', playoffs included' if any(m['stage'] for m in met) else ''}."
    body = "\n".join(p for p in (why, team_table(league, a, b), f"{history} **{ask}**") if p)
    return f"{short(a)} vs {short(b)} · {games} game{'s' if games > 1 else ''}, up next", body


# ---------------- a review ----------------
def line(p: dict, games=1) -> str:
    """The part of a player's night worth saying: '19 points and 12 assists'. `p` can hold sums over several games."""
    said = [f"{p.get(k) or 0} {word}" for k, word, least in (("pts", "points", 10), ("reb", "rebounds", 8), ("ast", "assists", 6), ("stl", "steals", 4), ("blk", "blocks", 4))
            if (p.get(k) or 0) >= least * games][:3]
    return _names(said) if said else f"{p.get('pts') or 0} points"


def _alone(p: dict, other: str, theirs: dict, games=1) -> str:
    """When one player matched or beat a whole team at something."""
    for k, word, least in (("reb", "rebounds", 10), ("ast", "assists", 10), ("stl", "steals", 5)):
        if (p.get(k) or 0) >= max(theirs[k], least * games):
            said = line(p, games)
            return f"{p['p']} had {said}{BOTH if games > 1 else ''}. {short(other)}'s whole team had {theirs[k]}{'' if said == f'{p[k]} {word}' else ' ' + word}."
    return ""


def _edge(us: str, x: dict, them: str, y: dict) -> str:
    """Where `us` was most clearly better, or ''."""
    A, B = short(us), short(them)
    found = [((x["reb"] - y["reb"]) / 8, f"{A} won the rebounding {score(x['reb'], y['reb'])}"),
             ((x["stl"] - y["stl"]) / 4, f"{A} had more steals, {score(x['stl'], y['stl'])}"),
             ((y["to"] - x["to"]) / 4, f"{A} had fewer turnovers, {score(x['to'], y['to'])}"),
             ((x["tp"] - y["tp"]) / 3, f"{A} hit more threes, {score(x['tp'], y['tp'])}"),
             ((x["ast"] - y["ast"]) / 5, f"{A} had more assists, {score(x['ast'], y['ast'])}")]
    if x["fga"] and y["fga"]:
        p, q = 100 * x["fg"] / x["fga"], 100 * y["fg"] / y["fga"]
        found.append(((p - q) / 8, f"{A} shot {p:.0f}% ({x['fg']}/{x['fga']}) to {B}'s {q:.0f}% ({y['fg']}/{y['fga']})"))
    size, words = max(found, key=lambda f: f[0])
    return words if size >= 1 else ""


def _best(side: dict, hidden=()) -> dict | None:
    return max((p for p in _live(side) if p["p"] not in hidden), key=game_score, default=None)


def review(game: dict, a: str, b: str, hidden=()) -> str:
    """The numbers for one approved game."""
    x, y = _sides(game, a, b)
    out, complete = [], whole(game)
    tx, ty = totals(x), totals(y)
    if complete:
        rows = [("", short(a), short(b))]
        if tx["fga"] and ty["fga"]:
            rows.append(("Shooting", f"{tx['fg']}/{tx['fga']}", f"{ty['fg']}/{ty['fga']}"))
        out.append(table(rows + [(w, tx[k], ty[k]) for w, k in (("Threes", "tp"), ("Rebounds", "reb"), ("Assists", "ast"), ("Steals", "stl"))]))
    if x["pts"] == y["pts"]:
        return "\n".join(out)
    (w, tw), (l, tl) = ((x, tx), (y, ty)) if x["pts"] > y["pts"] else ((y, ty), (x, tx))
    star = _best(w, hidden) if game.get("full") else None
    if star:
        out.append("**Standout:** " + (complete and _alone(star, l["team"], tl) or f"{star['p']} had {line(star)}."))
    if complete:
        won, lost = _edge(w["team"], tw, l["team"], tl), _edge(l["team"], tl, w["team"], tw)
        said = f"{lost}, but {won}" if won and lost else won or (f"{lost}, and still lost" if lost else "")
        if said:
            out.append(f"**The difference:** {said}.")
    return "\n".join(out)


def finish(games: list[dict], k: dict, hidden=()) -> str:
    """How a finished matchup ended. '' when one game was all they agreed to."""
    a, b = k["a"], k["b"]
    if k["games"] == 1:
        return ""
    if len(games) == 1:
        return "One game was played. The other was called off."
    pairs = [_sides(g, a, b) for g in games]
    x, y = sum(p["pts"] > q["pts"] for p, q in pairs), sum(q["pts"] > p["pts"] for p, q in pairs)
    up, down = (a, b) if x > y else (b, a)
    said = f"**{short(up)} sweeps {short(down)} {score(max(x, y), min(x, y))}.**" if max(x, y) == len(games) else f"**They split {score(x, y)}.**" if x == y else ""
    if not all(whole(g) for g in games):
        return said
    # The best player over both games, from the winners after a sweep and from either team after a split.
    sums: dict[tuple, dict] = {}
    for pair in pairs:
        for s in pair if x == y else [p for p in pair if p["team"] == up]:
            for p in _live(s):
                t = sums.setdefault((s["team"], p["p"]), {"p": p["p"], "n": 0})
                t["n"] += 1
                for f in ("pts", "reb", "ast", "stl", "blk", "to"):
                    t[f] = t.get(f, 0) + (p.get(f) or 0)
                for f in ("fg", "ft"):
                    m, n = _shots(p.get(f)), _shots(t.get(f))
                    t[f] = f"{m[0] + n[0]}/{(m[1] or 0) + (n[1] or 0)}"
    both = {key: t for key, t in sums.items() if t["n"] == len(games) and t["p"] not in hidden}
    if not both:
        return said
    team, star = max(((key[0], t) for key, t in both.items()), key=lambda v: game_score(v[1]))
    other = b if team == a else a
    theirs = {f: sum(totals(q if team == a else p)[f] for p, q in pairs) for f in STATS}
    alone = [_alone(t, other, theirs, 2) for key, t in both.items() if key[0] == team]
    return f"{said} " + (next(filter(None, alone), "") or f"{star['p']} had {line(star, 2)}{BOTH}.")


# ---------------- what each post should say now ----------------
def fingerprint(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:32]


def dress(title: str, body: str, color: int, testing: bool, corrected=False) -> discord.Embed:
    e = discord.Embed(title=("TEST · " if testing else "") + title, description=body[:4000], color=color)
    foot = (["Corrected"] if corrected else []) + (["This is a test. No real games are booked."] if testing else [])
    if foot:
        e.set_footer(text=" · ".join(foot))
    return e


def review_embed(k: dict, post: dict, boxes: dict, link, hidden, corrected: bool) -> discord.Embed | None:
    """One game's review as things stand. None while its box score can't be read."""
    A, B, g = short(k["a"]), short(k["b"]), k["linked"].get(post["game_id"])
    if post["game_id"] in k["left"]:
        return dress(f"{A} vs {B} · Result removed", "This result no longer counts toward this matchup.", GREY, k["testing"])
    if g is None or g["gone"] or not g["same_teams"]:
        return dress(f"{A} vs {B} · Result being checked", "A league admin is checking this result.", GOLD, k["testing"])
    box = boxes.get(g["game_id"])
    sides = box and _sides(box, k["a"], k["b"])
    if not sides or (sides[0]["pts"], sides[1]["pts"]) != (g["score_a"], g["score_b"]):
        return None
    order = [p["game_id"] for p in k["reviews"] if p["game_id"] in k["linked"] and p["game_id"] not in k["left"]]
    nth, total = order.index(post["game_id"]) + 1, k["games"] - k["released"]
    settled = not k["review_note"]
    count = "" if not settled else " · Final" if total == 1 else f" · {nth} of {total} results in"
    first, second = sorted(((A, sides[0]["pts"]), (B, sides[1]["pts"])), key=lambda s: -s[1])
    url = link(g["game_id"])
    parts = [f"[Box score]({url})" if url else "", review(box, k["a"], k["b"], hidden)]
    if settled and k["status"] == "complete" and nth == len(order):
        games = [boxes.get(i) for i in order]
        if all(x and _sides(x, k["a"], k["b"]) for x in games):
            end = finish(games, k, hidden)
            parts += ["", end] if end else []
    return dress(f"{first[0]} {first[1]}, {second[0]} {second[1]}{count}", "\n".join(p for i, p in enumerate(parts) if p or i == 2), GREEN, k["testing"], corrected)


class GameNight:
    def __init__(self, state, league, channel: int):
        self.state, self.league, self.home = state, league, channel

    @asynccontextmanager
    async def _db(self, op="write"):
        async with self.state.connection("game_night", op) as db:
            db.row_factory = dict_row
            yield db

    async def _due(self) -> list[dict]:
        """Give new bookings and results a post to fill in, then return every booking that has one."""
        async with self._db() as db:
            await db.execute(
                "INSERT INTO pact_private.game_night_posts(booking_id,season,channel_id) "
                "SELECT k.booking_id, k.season, CASE WHEN s.testing THEN s.board_channel_id ELSE %s END FROM pact_private.game_center_bookings k "
                "JOIN pact_private.game_center_settings s USING (season) WHERE s.enabled AND k.status='confirmed' AND k.confirmed_at > now()-%s::interval "
                "AND NOT EXISTS (SELECT 1 FROM pact_private.game_center_games g WHERE g.booking_id=k.booking_id) ON CONFLICT DO NOTHING", (str(self.home), FRESH))
            # Only a booking Game Night has previewed gets reviews, so turning it on mid-season doesn't post old results.
            await db.execute(
                "INSERT INTO pact_private.game_night_posts(booking_id,game_id,season,channel_id) "
                "SELECT k.booking_id, g.game_id, k.season, p.channel_id FROM pact_private.game_night_posts p JOIN pact_private.game_center_bookings k USING (booking_id) "
                "JOIN pact_private.game_center_games g ON g.booking_id=k.booking_id AND g.team_a=k.team_a AND g.team_b=k.team_b "
                "WHERE p.game_id=0 AND NOT g.gone AND k.review_note='' ORDER BY g.first_seen_at, g.game_id ON CONFLICT DO NOTHING")
            books = await (await db.execute(
                "SELECT k.*, ta.name AS a, tb.name AS b, s.testing, k.confirmed_at > now()-%s::interval AS fresh FROM pact_private.game_center_bookings k "
                "JOIN pact_private.game_center_settings s USING (season) JOIN pact_private.team_seasons ta ON (ta.season,ta.team_id)=(k.season,k.team_a) "
                "JOIN pact_private.team_seasons tb ON (tb.season,tb.team_id)=(k.season,k.team_b) WHERE s.enabled AND EXISTS "
                "(SELECT 1 FROM pact_private.game_night_posts p WHERE p.booking_id=k.booking_id) ORDER BY k.confirmed_at", (FRESH,))).fetchall()
            posts = await (await db.execute("SELECT *, created_at > now()-%s::interval AS fresh FROM pact_private.game_night_posts ORDER BY seq", (KEEP_TRYING,))).fetchall()
            games = await (await db.execute(
                "SELECT g.*, p.booking_id AS post_booking FROM pact_private.game_night_posts p JOIN pact_private.game_center_games g USING (season, game_id)")).fetchall()
        for k in books:
            mine = [p for p in posts if p["booking_id"] == k["booking_id"]]
            k["preview"], k["reviews"] = next((p for p in mine if not p["game_id"]), None), [p for p in mine if p["game_id"]]
            about = [g for g in games if g["post_booking"] == k["booking_id"]]
            k["linked"] = {g["game_id"]: dict(g, same_teams=(g["team_a"], g["team_b"]) == (k["team_a"], k["team_b"])) for g in about if g["booking_id"] == k["booking_id"]}
            k["left"] = {g["game_id"] for g in about if g["booking_id"] != k["booking_id"]}
        return books

    async def _save(self, post: dict, **changes) -> None:
        names = list(changes)
        async with self._db() as db:
            await db.execute(f"UPDATE pact_private.game_night_posts SET {', '.join(n + '=%s' for n in names)} WHERE booking_id=%s AND game_id=%s",
                             (*changes.values(), post["booking_id"], post["game_id"]))

    async def _claim(self, post: dict, title: str) -> bool:
        """Say a send is starting. Only one bot can, if two are running during a deploy."""
        async with self._db() as db:
            row = await (await db.execute(
                "UPDATE pact_private.game_night_posts SET tried_at=now(), title=%s WHERE booking_id=%s AND game_id=%s AND message_id IS NULL AND tried_at IS NOT DISTINCT FROM %s RETURNING 1",
                (title, post["booking_id"], post["game_id"], post["tried_at"]))).fetchone()
        return bool(row)

    async def deliver(self, find_channel, official, link, me: int | None) -> None:
        """Post what's missing and fix what has changed. Never raises: Game Center carries on whatever happens here."""
        try:
            books = await self._due()
        except Exception:
            log.exception("game night couldn't be checked; the next pass will")
            return
        hidden = set(self.league.raw.get("hidden") or {})
        for k in books:
            boxes = official.boxes if official and official.season == k["season"] else {}
            for post in [k["preview"], *k["reviews"]]:
                try:
                    await (self._review(k, post, boxes, link(k["season"]), hidden, find_channel, me) if post["game_id"] else self._preview(k, post, find_channel, me))
                except Exception as e:
                    why = f"{type(e).__name__}: {e}"[:300]
                    if why != post["error"]:
                        log.warning("game night post not updated: %s", why)
                    try:
                        await self._save(post, error=why)
                    except Exception:
                        log.warning("game night couldn't record that")

    async def _preview(self, k, post, find_channel, me) -> None:
        if post["message_id"]:
            # The numbers stay as they were when it was posted. Only a cancelled matchup changes it.
            if k["status"] == "released" and post["shown"] != "cancelled":
                embed = dress(f"{short(k['a'])} vs {short(k['b'])} · Called off", "This matchup was released, so nothing was played.", GREY, k["testing"])
                await self._edit(post, embed, find_channel, shown="cancelled")
            return
        if not k["fresh"] or k["linked"]:
            return
        if k["status"] == "released":
            await self._find(post, await find_channel(post["channel_id"]), me)  # if one did go up, the next pass cancels it
            return
        title, body = preview(self.league, k)
        await self._send(post, dress(title, body, GOLD, k["testing"]), find_channel, me, shown="preview")

    async def _review(self, k, post, boxes, link, hidden, find_channel, me) -> None:
        facts = fingerprint(boxes[post["game_id"]]["sides"]) if post["game_id"] in boxes else ""
        corrected = post["corrected"] or bool(post["message_id"] and facts and post["facts"] and facts != post["facts"])
        embed = review_embed(k, post, boxes, link, hidden, corrected)
        if embed is None:
            return
        shown = fingerprint(embed.to_dict())
        if post["message_id"]:
            if shown != post["shown"]:
                await self._edit(post, embed, find_channel, shown=shown, corrected=corrected, facts=facts or post["facts"])
        elif post["fresh"] and post["game_id"] in k["linked"] and not k["review_note"]:
            await self._send(post, embed, find_channel, me, shown=shown, facts=facts)

    async def _find(self, post, ch, me) -> bool:
        """An earlier try may have reached Discord even though it failed here. Look for it before sending again."""
        if not post["tried_at"]:
            return False
        async for m in ch.history(after=post["tried_at"] - dt.timedelta(minutes=1), limit=300, oldest_first=True):
            if m.author.id == me and any(e.title == post["title"] for e in m.embeds):
                await self._save(post, message_id=str(m.id), error="")  # `shown` stays blank, so the next pass brings a review up to date
                return True
        return False

    async def _send(self, post, embed, find_channel, me, **saved) -> None:
        ch = await find_channel(post["channel_id"])
        if await self._find(post, ch, me) or not await self._claim(post, embed.title):
            return
        try:
            sent = await ch.send(embed=embed, allowed_mentions=discord.AllowedMentions.none(), nonce=f"{UUID(str(post['booking_id'])).hex[:16]}{post['game_id']:x}"[:25])
        except discord.HTTPException as e:
            if 400 <= e.status < 500:
                await self._save(post, tried_at=None)  # Discord said no, so nothing went up. After anything else, the next try looks first.
            raise
        await self._save(post, message_id=str(sent.id), error="", **saved)

    async def _edit(self, post, embed, find_channel, **saved) -> None:
        try:
            await (await find_channel(post["channel_id"])).get_partial_message(int(post["message_id"])).edit(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.NotFound:
            log.info("a game night post was deleted in Discord")  # leave it deleted
        await self._save(post, error="", **saved)

    async def about(self, message_id, channel_id) -> dict | None:
        """The matchup behind one of these posts: {season, a, b, game_id}. game_id is 0 for a preview."""
        async with self._db("read") as db:
            return await (await db.execute(
                "SELECT k.season, ta.name AS a, tb.name AS b, p.game_id FROM pact_private.game_night_posts p JOIN pact_private.game_center_bookings k USING (booking_id) "
                "JOIN pact_private.team_seasons ta ON (ta.season,ta.team_id)=(k.season,k.team_a) JOIN pact_private.team_seasons tb ON (tb.season,tb.team_id)=(k.season,k.team_b) "
                "WHERE p.message_id=%s AND p.channel_id=%s", (str(message_id), str(channel_id)))).fetchone()

    async def test_posts(self) -> list[tuple[str, str]]:
        """A test's posts as (channel id, message id), to delete with it."""
        async with self._db("read") as db:
            rows = await (await db.execute("SELECT p.channel_id, p.message_id FROM pact_private.game_night_posts p JOIN pact_private.game_center_settings s USING (season) "
                                           "WHERE s.testing AND p.message_id IS NOT NULL")).fetchall()
        return [(r["channel_id"], r["message_id"]) for r in rows]

    async def problems(self) -> list[str]:
        async with self._db("read") as db:
            return [r["error"] for r in await (await db.execute("SELECT DISTINCT error FROM pact_private.game_night_posts WHERE error<>'' AND message_id IS NULL "
                                                                "AND created_at > now()-interval '7 days' LIMIT 3")).fetchall()]
