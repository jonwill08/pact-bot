"""Columns nobody asked for: the reporter's notebook and the brief for a story about a game or a move that was just approved.

The writer gets a few plain sentences instead of the box score and the log, writes the whole article like an interview
story, and editorial.narrate_article checks it. league is the bot's League; payload is what agent._editorial_after sends."""
from __future__ import annotations

import json
import re

from .editorial_facts import (FORBIDDEN_HINTS, HATER_OFF_LIMITS, packet_for_game, packet_for_moves, plain_move,
                              season3_lines, season_status)
from .journalists import journalist
from .recap import _split, game_score, recap, short
from .storylines import _awards, _finish, _last_season, _last_team, _meetings, _names, _roster

ENOUGH_NOW = 3     # games this season before an average is worth saying
FEW_LAST_YEAR = 5


def pick_game(games: list[dict]) -> dict | None:
    """The one game out of a batch worth a story: a playoff game first, then the closest."""
    played = [g for g in games if g.get("id") is not None and len(g.get("sides") or []) == 2 and g["sides"][0]["pts"] != g["sides"][1]["pts"]]
    return min(played, key=lambda g: (not g.get("playoff"), abs(g["sides"][0]["pts"] - g["sides"][1]["pts"]))) if played else None


def _averages(row: dict) -> str:
    r = row["regular_season"]
    parts = [f"{r['points']} points"] + [f"{r[k]} {k}" for k, least in (("rebounds", 6), ("assists", 4)) if (r.get(k) or 0) >= least][:1]
    return " and ".join(parts) + " a game"


def player_note(league, tag: str) -> str | None:
    """What a player did last season and, once it means something, this one."""
    prev, now = _last_season(league), league.recording
    if prev is None or tag in (league.raw.get("hidden") or {}):
        return None
    out = []
    row = season3_lines(league.season(prev)).get(tag)
    if row and row["regular_season"].get("points") is not None:
        team, games = short(_last_team(league, prev, tag) or row["team"]), row["regular_season"].get("games") or 0
        few = f" in only {games} games" if 1 < games <= FEW_LAST_YEAR else ""
        out.append(f"{tag} averaged {_averages(row)} for {team} last season{few}" if games > 1 else f"{tag} barely played for {team} last season")
        if row["awards"]:
            out[-1] += f" and won {_awards(row)}"
    row = season3_lines(league.season(now)).get(tag) if now != prev else None
    if row and (row["regular_season"].get("games") or 0) >= ENOUGH_NOW and row["regular_season"].get("points") is not None:
        out.append(f"{tag} came in averaging {_averages(row)} this season")
    return ". ".join(out) + "." if out else None


def _line(p: dict) -> str:
    """One box score line in words: points, the shooting, and whatever else stood out."""
    made, shots = _split(p.get("fg"))
    bits = [f"had {p.get('pts', 0)} points" + (f" on {made} of {shots} shots" if shots else "")]
    bits += [f"{p[k]} {word}" for k, word, least in (("reb", "rebounds", 8), ("ast", "assists", 5), ("stl", "steals", 4), ("blk", "blocks", 3), ("to", "turnovers", 5))
             if (p.get(k) or 0) >= least][:2]
    return f"{p['p']} {_names(bits)}."


def _shooting(side: dict) -> str | None:
    lines = [_split(p.get("fg")) for p in side["players"] if p.get("note") != "Graded out"]
    made, shots = sum(m for m, _ in lines), sum(s for _, s in lines)
    return f"{short(side['team'])} made {round(100 * made / shots)}% of their shots." if shots >= 20 else None


def _record(games: list[dict], team: str) -> tuple[int, int]:
    won = lost = 0
    for g in games:
        pts = {sd["team"]: sd["pts"] for sd in g.get("sides") or []}
        if team in pts and len(pts) == 2 and not g.get("playoff"):
            other = next(v for t, v in pts.items() if t != team)
            won, lost = won + (pts[team] > other), lost + (pts[team] < other)
    return won, lost


def _past(league, teams: list[str]) -> list[str]:
    prev = _last_season(league)
    return [x for x in (_finish(league, prev, t)[0] for t in teams) if x] if prev else []


def _wrap(league, facts: dict, notes: list[str], background: dict, plain: dict, sample: str) -> dict:
    """Notes don't count toward the hash, so the same game or move never gets a second column when the league moves on."""
    prev = _last_season(league)
    facts.update(notes=list(dict.fromkeys(notes)), interview=[], plain=plain, sample_size=sample,
                 background={"now": season_status(league), "champion": league.season(prev).get("champion") if prev else None, **background})
    return facts


def game_facts(league, payload: dict) -> dict | None:
    """payload: season, game, and games (everything logged this season, this approval included)."""
    game = payload["game"]
    if pick_game([game]) is None:
        return None
    facts = packet_for_game(game, payload.get("season") or f"s{league.recording}", payload.get("revision"))
    hidden = set(league.raw.get("hidden") or {})
    won, lost = sorted(game["sides"], key=lambda sd: -sd["pts"])
    margin = won["pts"] - lost["pts"]
    kind = f"{game.get('label') or 'a playoff game'}, a playoff game" if game.get("playoff") else "a regular season game"
    notes = [f"{won['team']} beat {lost['team']} {won['pts']}-{lost['pts']} in {kind}. The margin was {margin} point{'s' if margin != 1 else ''}."]
    logged = {str(g.get("id")): g for g in [*(payload.get("games") or []), game]}
    if not game.get("playoff"):
        for sd in (won, lost):
            w, l = _record(list(logged.values()), sd["team"])
            notes.append(f"It was {short(sd['team'])}'s first game of the season." if w + l == 1 else f"{short(sd['team'])} are {w}-{l} this season now.")
    box, stars = [], []
    for sd in (won, lost):
        live = sorted((p for p in sd["players"] if p.get("note") != "Graded out" and p["p"] not in hidden), key=game_score, reverse=True)
        cold = [p for p in live[2:] if _split(p.get("fg"))[1] >= 8 and _split(p.get("fg"))[0] / _split(p.get("fg"))[1] <= 0.3][:1]
        notes += [f"For {short(sd['team'])}: {_line(p)}" for p in [*live[:2], *cold]]
        notes.append(_shooting(sd))
        stars += [p["p"] for p in live[:2]]
        for p in live:
            (made, shots), threes = _split(p.get("fg")), _split(p.get("tp"))[0]
            box += [{"gamertag": p["p"], "points": p.get("pts", 0), "rebounds": p.get("reb", 0), "assists": p.get("ast", 0), "steals": p.get("stl", 0),
                     "blocks": p.get("blk", 0), "turnovers": p.get("to", 0), "shots": shots, "threes": threes}, {"gamertag": p["p"], "shots": made}]
    notes += [player_note(league, t) for t in stars]
    notes += _past(league, [won["team"], lost["team"]])
    prev = _last_season(league)
    if prev and prev != league.recording:
        w, l = _meetings(league, prev, won["team"], lost["team"])
        if w + l:
            notes.append(f"They played {w + l} time{'s' if w + l != 1 else ''} last season, playoffs included. {short(won['team'])} won {w} and {short(lost['team'])} won {l}.")
    plain = {"headline": f"{short(won['team'])} beat {short(lost['team'])}, {won['pts']}-{lost['pts']}", "dek": recap(game).replace("–", "-")}
    return _wrap(league, facts, [n for n in notes if n], {"about": "game", "box": box}, plain, "From the box score of this game and last season's results.")


def _trade(m: dict) -> str | None:
    """Who went where, from the approval itself. The log keeps one team and a note."""
    got: dict[str, list[str]] = {}
    for p in m.get("pieces") or []:
        if p.get("player") and p.get("to"):
            got.setdefault(short(p["to"]), []).append(p["player"])
    return "It was a trade. " + ", and ".join(f"{t} got {_names(names)}" for t, names in got.items()) + "." if got else None


def _signing(m: dict) -> str | None:
    text = plain_move(m)
    if text and m.get("years"):
        option = f" with a {m['option']} option" if m.get("option") in ("player", "team") else ""
        text = text[:-1] + f" on a {m['years']}-year deal{option}."
    return text


def move_facts(league, payload: dict) -> dict | None:
    """payload: season, revision and moves (the logged entries, with teams, pieces, years and option from the approval)."""
    said = [(m, text) for m in payload["moves"][:6] if (text := _trade(m) if m.get("pieces") else _signing(m))]
    if not said:
        return None
    facts = packet_for_moves(payload["moves"], payload.get("season") or f"s{league.recording}", payload.get("revision"), payload.get("pid"))
    teams = list(dict.fromkeys(t for m, _ in said for t in (m.get("teams") or [m.get("team")]) if t))
    moved = list(dict.fromkeys(str(w) for m, _ in said for w in [*(m.get("who") or []), *(p.get("player") for p in m.get("pieces") or [])] if w))
    notes = [text for _, text in said] + [player_note(league, t) for t in moved[:5]] + _past(league, teams[:2])
    roster = []
    for t in teams[:2]:
        mates = [n for n in _roster(league, t) if n not in moved]
        roster += [{"gamertag": n} for n in mates]
        if mates:
            notes.append(f"Also on {short(t)}: {_names(mates)}.")
        # Only the best of them: the story is who the new player joins, not the whole team's averages.
        notes += sorted((n for n in (player_note(league, x) for x in mates) if n and " and won " in n), key=lambda n: "MVP" not in n)[:1]
    facts.update(related_teams=sorted(teams), related_players=sorted(moved))
    first = said[0][1].removeprefix("It was a trade. ").replace(", and ", ", ")
    plain = {"headline": first.rstrip(".")[:120], "dek": said[1][1] if len(said) > 1 else f"The move is official for Season {league.recording}."}
    return _wrap(league, facts, [n for n in notes if n], {"about": "team", "roster": roster}, plain, "From the league's posted moves and last season's box scores.")


def event_facts(league, kind: str, payload: dict) -> dict | None:
    """Facts for an automatic column, or None when there's no story in it."""
    if kind == "game" and payload.get("game"):
        return game_facts(league, payload)
    return move_facts(league, payload) if kind == "moves" and payload.get("moves") else None


# Everyone in it is made up. article_problems sends back anything that borrows these names.
EXAMPLE = {
    "headline": "Marlowe finally has help, and Harbor finally has a win",
    "dek": "One cold night from the starters used to mean a loss. Not this time.",
    "paragraphs": [
        "Harbor has spent a year asking Marlowe to do everything. On opening night somebody else picked up the bill.",
        "That was Dovetail, who had 21 points in a Harbor debut that looked like it had been going on for years. Marlowe, last season's leading scorer, was happy to finish second.",
        "It mattered because the other side came to play. Quillon kept answering, and for most teams that would have been enough to steal one.",
        "It wasn't, because Harbor had two scorers and Quillon was alone. That is the whole difference between this team and the one that went home in the second round last spring.",
        "One win proves nothing about a season. It does prove Marlowe can have an ordinary night and still walk out smiling, and nobody in Harbor could say that a year ago."],
}


def event_prompt(facts: dict, desk: str) -> tuple[str, str]:
    j = journalist(desk)
    game = facts["kind"] == "game"
    system = (
        f"{j['voice']}\n\n"
        "THE JOB\n"
        + ("A game just went final. " if game else "A move was just made official. ")
        + "Write the newspaper article. A fan with no stats page open should enjoy reading it. "
        "Return JSON only: {\"headline\": \"...\", \"dek\": \"...\", \"paragraphs\": [\"...\", \"...\"]}.\n\n"
        "HOW TO WRITE IT\n"
        "- Pick one story: "
        + ("the thing that decided the game, or the player who did. " if game else "what this changes for the team, or for the player. ")
        + "The headline and first paragraph are about that, and everything else serves it. Leave out what doesn't.\n"
        "- Four to six short paragraphs, in your own voice, like you'd tell a friend who follows the league.\n"
        "- Say what it means and what you make of it. Your opinion is welcome. Your guesses about facts aren't.\n"
        "- Explain players by what they do and what they won, with a number only when it makes the reader sit up. No more than two numbers in a paragraph, and some paragraphs with none.\n"
        "- FACTS are your notebook, not the page. Never list them, and leave most of them out.\n"
        "- End on a line with some bite.\n\n"
        "RULES (the article is sent back if it breaks one)\n"
        "- No quotation marks and no quotes. You didn't talk to anybody.\n"
        "- What happened comes only from FACTS. Don't invent events, runs, leads, quarters, playing styles, positions, or anyone's reasons or feelings. "
        "Copy a number exactly, for the same player and the same thing. An average is a game, not a total.\n"
        "- FACTS may leave a player's past out. Don't call anyone a rookie, a newcomer to the league or an unknown because of that.\n"
        "- The champions won the title. Never treat them, or a loss on the way to it, as a failure.\n"
        "- No dates, no contract shorthand, no roster counts. Don't remind readers that games haven't been played.\n"
        "- Use gamertags as written in FACTS. Call people they, not he or she.\n"
        f"- Never use these words or phrases: {', '.join(FORBIDDEN_HINTS + (HATER_OFF_LIMITS if j['desk'] == 'hater' else ()))}.\n\n"
        "EXAMPLE (made-up league, another writer: copy how it moves, not its words or its voice)\n" + json.dumps(EXAMPLE, ensure_ascii=False)
    )
    return system, "FACTS\n" + "\n".join(f"- {n}" for n in facts["notes"])
