"""Which season a question means, who played for whom, and one player or team against another.

What each fact comes from:
  games, results, stat lines, who someone played for in a season   box scores (league.json games)
  who a player is on now                                           the newest contract sheet
  what's booked and who's ready                                    Game Center
"""
from __future__ import annotations

import re
from collections import Counter

WORDS = {w: str(i) for i, w in enumerate(("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"), 1)}
STAGES = {"regular": "regular season", "playoffs": "playoffs", "both": "regular season and playoffs"}
COUNTED = ("pts", "reb", "ast", "stl", "blk", "to")


class NoAnswer(Exception):
    """Why a lookup has nothing to show, worded for the model to pass on."""


def _listed(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def newest_played(league) -> str | None:
    return next((s for s in reversed(league.seasons()) if league.games(s)), None)


def pick_season(league, text) -> str:
    """The season someone named. Nothing named means the one the league shows. Raises NoAnswer instead of guessing."""
    q = re.sub(r"\b(the|season|seasons)\b", " ", str(text or "").strip().lower()).strip()
    if q in ("", "current", "this", "now", "latest"):
        return league.current
    if q in ("last", "previous"):
        # The one that finished most recently. Before a new season's first game that is still the one on display.
        done = [s for s in league.seasons() if league.games(s) and s != (league.recording if league.games(league.recording) else None)]
        if done:
            return done[-1]
        raise NoAnswer("There is no earlier season in the data.")
    m = re.fullmatch(r"s?\s*#?\s*(\d+)", q)
    n = str(int(m[1])) if m else WORDS.get(q)
    if n is None:
        raise NoAnswer(f"'{str(text)[:40]}' isn't one season. Ask for one season by number: {_listed(league.seasons())}.")
    if n not in league.seasons():
        raise NoAnswer(f"There is no Season {n} in the data, which has Seasons {_listed(league.seasons())}. "
                       "Say that; don't answer with another season's numbers.")
    return n


def need_games(league, s: str) -> None:
    if not league.games(s):
        prev = newest_played(league)
        raise NoAnswer(f"Season {s} has no games yet, so it has no stats, results or standings. Say that; don't answer with another season's numbers."
                       + (f" The newest season with games is Season {prev}." if prev else ""))


def season_lines(league) -> str:
    """One line per season, so the model knows what exists before it asks for anything."""
    out = []
    for s in league.seasons():
        d, n = league.season(s), len(league.games(s))
        bits = [d.get("status") or ("in progress" if n else "not started"), f"{n} games" if n else "no games yet"]
        if d.get("champion"):
            bits.append(f"champion {d['champion']}")
        if s == league.recording:
            bits.append("new games go here")
        out.append(f"Season {s}: " + ", ".join(bits))
    return "\n".join(out)


def teams_played_for(league, player: str, s: str) -> list[tuple[str, int]]:
    """[(team, games)] from that season's box scores, most games first."""
    return Counter(sd["team"] for g in league.games(s) for sd in g["sides"] if any(p["p"] == player for p in sd["players"])).most_common()


def played_for(league, player: str, s: str) -> str:
    got = teams_played_for(league, player, s)
    return " and ".join(f"{t} ({n} game{'s' * (n != 1)})" for t, n in got)


def lineup(league, team: str, s: str) -> list[tuple[str, int]]:
    """[(player, games)] who appeared for a team in that season's box scores, most games first."""
    return Counter(p["p"] for g in league.games(s) for sd in g["sides"] if sd["team"] == team for p in sd["players"]).most_common()


def _short(team: str) -> str:
    return re.sub(r"^team\s+", "", team.strip().lower())


def pick_opponent(league, text: str, seasons: list[str]) -> tuple[str, str]:
    """("team" or "player", name). A team's name wins over a player's nickname, so "Vee" is Team Vee."""
    q = _short(text or "")
    teams = sorted({sd["team"] for s in seasons for g in league.games(s) for sd in g["sides"]})
    if team := next((t for t in teams if _short(t) == q), None):
        return "team", team
    names = {n.lower() for n in league.all_players()} | {k.lower() for k in league.raw.get("aliases") or {}}
    if q not in names and len(q) >= 3 and (close := [t for t in teams if q in t.lower()]):
        return "team", close[0]
    if q and (player := league.resolve(text)):
        return "player", player
    raise NoAnswer(f"No team or player called '{str(text)[:40]}' in the data. The teams are {_listed(teams)}." if teams else "No such opponent.")


def meetings(league, who: str, kind: str, opponent: str, s: str) -> list[dict]:
    """Every game that season where a player (or a whole team) faced the opponent, in the order the site lists them.
    `line` is the player's stat line, None when `who` is a team."""
    out = []
    for g in league.games(s):
        for me, them in (g["sides"], g["sides"][::-1]):
            line = next((p for p in me["players"] if p["p"] == who), None)
            if (line or me["team"] == who) and (them["team"] == opponent if kind == "team" else any(p["p"] == opponent for p in them["players"])):
                out.append({"game": g, "season": s, "me": me, "them": them, "line": line, "won": me["pts"] > them["pts"],
                            "playoff": bool(g.get("playoff"))})
    return out


def meet(league, who: str, opponent: str, season=None, stage: str | None = None, every: bool = False, team: bool = False) -> dict:
    """Which games a "how did X do against Y" question is about. Raises NoAnswer when it can't be worked out."""
    seasons = [s for s in league.seasons() if league.games(s)] if every else [pick_season(league, season)]
    if not every:
        need_games(league, seasons[0])
    stage = stage if stage in STAGES else "both"
    if team:
        kind, who = pick_opponent(league, who, seasons)
        if kind != "team":
            raise NoAnswer(f"{who} is a player. Ask again with them as the player.")
    kind, foe = pick_opponent(league, opponent, seasons)
    if foe == who:
        raise NoAnswer(f"That's the same {kind} on both sides.")
    found = [r for s in seasons for r in meetings(league, who, kind, foe, s)]
    return {"who": who, "team": team, "kind": kind, "foe": foe, "seasons": seasons, "stage": stage, "found": found,
            "rows": [r for r in found if stage == "both" or r["playoff"] == (stage == "playoffs")]}


def _shots(rows: list[dict], key: str) -> str:
    made = tried = 0
    for r in rows:
        m, _, a = str(r["line"].get(key) or "0/0").partition("/")
        made, tried = made + int(m or 0), tried + int(a or 0)
    return f"{made}/{tried}"


def _summary(rows: list[dict]) -> str:
    n, wins = len(rows), sum(r["won"] for r in rows)
    head = f"{n} game{'s' * (n != 1)}, {wins}-{n - wins}"
    if rows[0]["line"] is None:
        return f"{head}. Average score: {sum(r['me']['pts'] for r in rows) / n:.1f} to {sum(r['them']['pts'] for r in rows) / n:.1f}"
    each = ", ".join(f"{sum(int(r['line'].get(k) or 0) for r in rows) / n:.1f} {k}" for k in COUNTED)
    return f"{head}. Averages: {each}. Shooting: {_shots(rows, 'fg')} FG, {_shots(rows, 'tp')} 3P, {_shots(rows, 'ft')} FT"


def versus(league, who: str, opponent: str, season=None, stage: str | None = None, every: bool = False, team: bool = False) -> str:
    """One player or team against one team or player. Every number is worked out here."""
    m = meet(league, who, opponent, season, stage, every, team)
    who, foe, seasons, stage, rows, found = (m[k] for k in ("who", "foe", "seasons", "stage", "rows", "found"))
    when = f"Season{'s' * (len(seasons) > 1)} {_listed(seasons)}"
    head = f"{who} against {foe}, {when}, {STAGES[stage]}, from box scores"
    if not rows:
        out = [f"{head}: they didn't meet."]
        if found:
            other = "playoffs" if stage == "regular" else "regular season"
            out.append(f"They did meet {len(found)} time{'s' * (len(found) != 1)} in the {other}, which wasn't asked for.")
        for s in () if team else seasons:
            out.append(f"Season {s}: " + (f"played for {got}" if (got := played_for(league, who, s)) else "didn't play") + ".")
        return "\n".join(out)
    out = [f"{head}: {_summary(rows)}."]
    if len({r["playoff"] for r in rows}) == 2:
        out += [f"{name.capitalize()}: {_summary(part)}." for name, part in
                (("regular season", [r for r in rows if not r["playoff"]]), ("playoffs", [r for r in rows if r["playoff"]]))]
    for r in rows:
        g, p = r["game"], r["line"]
        out.append(f"- S{r['season']} {g.get('label')} (id {g['id']}{', ' + g['date'] if g.get('date') else ''}): "
                   + (f"for {r['me']['team']}, " if p else "") + f"{'W' if r['won'] else 'L'} {r['me']['pts']}-{r['them']['pts']} vs {r['them']['team']}"
                   + (". " + " ".join(f"{p.get(k, 0)} {k}" for k in COUNTED) + f", {p.get('fg')} FG, {p.get('tp')} 3P, {p.get('ft')} FT"
                      + (" (graded out, counts as zeros)" if p.get("note") == "Graded out" else "") if p else ""))
    return "\n".join(out)


def bookings_text(board: dict) -> str:
    """Game Center's public board in words. It holds no passwords and leaves tests out."""
    if not board.get("enabled"):
        return "Game Center isn't open, so nothing is booked through it."
    both = lambda b: " vs ".join(b["teams"])
    many = lambda n: f"{n} game{'s' * (n != 1)}"
    out = [f"Game Center, Season {str(board['season']).removeprefix('s')}. A booking is a plan, not a result."]
    out.append("Booked, not played yet: " + ("; ".join(f"{both(b)} ({many(b['games'])})" for b in board["confirmed"]) or "nothing"))
    out.append("Played, waiting for results: " + ("; ".join(f"{both(b)} ({many(b['games'])})" for b in board["awaiting"]) or "nothing"))
    if board.get("problem"):
        out.append("Booking is unavailable right now, so who's ready isn't shown.")
    else:
        out.append("Ready to play now: " + (", ".join(r["team"] for r in board["ready"]) or "nobody"))
    out.append("Left on the schedule: " + ("; ".join(f"{both(p)} {p['left']}" for p in board["remaining"]) or "nothing"))
    return "\n".join(out)
