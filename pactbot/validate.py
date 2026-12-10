"""Box score sanity checks. Pure: no Discord, never raises on malformed input.

Hard issues are arithmetically impossible or structurally broken (block publishing).
Soft issues are suspicious but can be real (warn only).
"""
from __future__ import annotations

import re

from .recap import short

_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_FULL = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
         "october", "november", "december"]
_DATE = re.compile(r"^([A-Za-z]+)\.?\s+(\d{1,2})$")
_COUNTS = ("pts", "reb", "ast", "stl", "blk", "to")
_SHOOT = (("fg", "FG"), ("tp", "3P"), ("ft", "FT"))


def is_out(p) -> bool:
    """Graded out or greyed: stats are zeroed/ignored. Same notion as batch._star."""
    return isinstance(p, dict) and bool(p.get("greyed") or p.get("note") == "Graded out")


def _int(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and re.fullmatch(r"\s*-?\d+\s*", v):
        return int(v)
    return None


def _made_att(v):
    m = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", v) if isinstance(v, str) else None
    return (int(m.group(1)), int(m.group(2))) if m else None


def _date_ok(d) -> bool:
    m = _DATE.match(d.strip()) if isinstance(d, str) else None
    if not m:
        return False
    mon, day = m.group(1).lower(), int(m.group(2))
    return (mon in _MONTHS or mon in _FULL) and 1 <= day <= 31


def validate_game(game: dict, known_players: set[str] | None = None,
                  require_date: bool = False) -> tuple[list[str], list[str]]:
    hard: list[str] = []
    soft: list[str] = []
    try:
        _validate(game, known_players, require_date, hard, soft)
    except Exception as e:  # never raise on malformed input
        hard.append(f"couldn't read this game ({type(e).__name__})")
    return hard, soft


def _validate(game, known, require_date, hard, soft):
    if not isinstance(game, dict):
        hard.append("game isn't a valid record")
        return
    sides = game.get("sides")
    if not isinstance(sides, list) or len(sides) != 2 or not all(isinstance(s, dict) for s in sides):
        hard.append(f"game has {len(sides) if isinstance(sides, list) else 0} sides, needs exactly 2")
        sides = [s for s in sides if isinstance(s, dict)] if isinstance(sides, list) else []
    date = game.get("date")
    if date and not _date_ok(date):
        soft.append(f"date {date!r} doesn't look like 'Mon D'")
    elif not date and require_date:
        soft.append("no date")
    known_l = {k.lower() for k in known} if known is not None else None

    for sd in sides:
        team = short(str(sd.get("team") or "?"))
        players = sd.get("players")
        players = [p for p in players if isinstance(p, dict)] if isinstance(players, list) else []
        pts = _int(sd.get("pts"))
        if pts is None:
            hard.append(f"{team}: team pts {sd.get('pts')!r} isn't a whole number")
        if len(players) != 5:
            soft.append(f"{team}: {len(players)} players listed, expected 5")
        total, any_out = 0, False
        for p in players:
            name = str(p.get("p") or "?")
            if known_l is not None and name.lower() not in known_l:
                soft.append(f"{team}: {name} isn't a known player (new player?)")
            if is_out(p):
                any_out = True
                continue
            vals = {k: _int(p.get(k)) for k in _COUNTS}
            for k, v in vals.items():
                if v is None:
                    hard.append(f"{team}: {name} {k.upper()} {p.get(k)!r} isn't a whole number")
            sh = {}
            for k, label in _SHOOT:
                ma = _made_att(p.get(k))
                if ma is None:
                    hard.append(f"{team}: {name} {label} {p.get(k)!r} isn't 'made/attempted'")
                elif ma[0] > ma[1]:
                    hard.append(f"{team}: {name} {label} {ma[0]}/{ma[1]} (made more than attempted)")
                else:
                    sh[k] = ma
            if "fg" in sh and "tp" in sh:
                if sh["tp"][1] > sh["fg"][1]:
                    hard.append(f"{team}: {name} 3PA {sh['tp'][1]} > FGA {sh['fg'][1]}")
                if sh["tp"][0] > sh["fg"][0]:
                    hard.append(f"{team}: {name} 3PM {sh['tp'][0]} > FGM {sh['fg'][0]}")
                if len(sh) == 3 and vals["pts"] is not None:
                    calc = 2 * sh["fg"][0] + sh["tp"][0] + sh["ft"][0]
                    if calc != vals["pts"]:
                        hard.append(f"{team}: {name} has {vals['pts']} pts but shooting adds to {calc}")
            if vals["pts"] is not None:
                total += vals["pts"]
        if pts is not None and not any_out and players and total != pts:
            soft.append(f"{team}: players add to {total}, team says {pts}")
