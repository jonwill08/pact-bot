"""Build graphic payloads from verified box scores, transactions, and existing rankings."""

from __future__ import annotations

import re

from .brand import short_team

# Future hook only: never fetch or invent player photos. If a later approved
# image map is passed as player_images={gamertag: path}, templates ignore it
# until that feature is explicitly enabled.

def _shot(s) -> tuple[int, int]:
    bits = str(s or "0/0").split("/")
    made = int(bits[0] or 0) if bits else 0
    try:
        att = int(bits[1]) if len(bits) > 1 and bits[1] != "?" else made
    except ValueError:
        att = made
    return made, att


def game_score(p: dict) -> float:
    fm, fa = _shot(p.get("fg"))
    ftm, fta = _shot(p.get("ft"))
    return (
        (p.get("pts") or 0)
        + 0.4 * fm
        - 0.7 * fa
        - 0.4 * (fta - ftm)
        + 0.5 * (p.get("reb") or 0)
        + (p.get("stl") or 0)
        + 0.7 * (p.get("ast") or 0)
        + 0.7 * (p.get("blk") or 0)
        - (p.get("to") or 0)
    )


def live_players(side: dict) -> list[dict]:
    return [p for p in (side.get("players") or []) if p.get("note") != "Graded out"]


def standout(p: dict) -> bool:
    pts, reb, ast, stl, blk = (p.get(k) or 0 for k in ("pts", "reb", "ast", "stl", "blk"))
    cats = sum(1 for v in (pts, reb, ast, stl, blk) if v >= 10)
    return game_score(p) >= 20 or pts >= 25 or cats >= 3


def line_label(p: dict) -> str:
    bits = [f"{p.get('pts') or 0} PTS"]
    for k, lab in (("reb", "REB"), ("ast", "AST"), ("stl", "STL"), ("blk", "BLK")):
        v = p.get(k)
        if v is None:
            continue
        if v or k in ("reb", "ast"):
            bits.append(f"{v} {lab}")
    return "  ·  ".join(bits[:4])


def potg(game: dict) -> dict | None:
    sides = game.get("sides") or []
    if len(sides) < 2:
        return None
    a, b = sides[0], sides[1]
    winner = a if (a.get("pts") or 0) >= (b.get("pts") or 0) else b
    pool = live_players(winner)
    if not pool:
        return None
    star = max(pool, key=game_score)
    return {
        "name": star.get("p") or "",
        "team": winner.get("team") or "",
        "line": line_label(star),
        "gs": round(game_score(star), 1),
    }


def game_payload(game: dict, *, season: str, games_logged: int | None = None, series: dict | None = None,
                 championship: bool = False, recap: str = "") -> dict:
    sides = list(game.get("sides") or [])
    if len(sides) < 2:
        raise ValueError("Game is missing two sides")
    a, b = sides[0], sides[1]
    out_sides = []
    notes = []
    for s in (a, b):
        out_sides.append({
            "team": s.get("team") or "Unknown",
            "pts": int(s.get("pts") or 0),
            "crew": s.get("name") or s.get("crew") or "",
        })
        for p in live_players(s):
            if standout(p):
                notes.append({"name": p.get("p") or "", "team": s.get("team") or "", "line": line_label(p), "gs": round(game_score(p), 1)})
    notes.sort(key=lambda x: -x["gs"])
    label = game.get("label") or ("Playoffs" if game.get("playoff") else "Final")
    season_label = f"Season {season}" if str(season).isdigit() else str(season)
    logged = games_logged if games_logged is not None else 1
    kind = "championship" if championship else ("series" if series else "game")
    return {
        "kind": kind,
        "season": str(season),
        "season_label": season_label,
        "games_logged": logged,
        "label": label,
        "date": game.get("date") or "",
        "playoff": bool(game.get("playoff")),
        "sides": out_sides,
        "potg": potg(game),
        "standouts": notes[:4],
        "recap": recap or game.get("recap") or "",
        "series": series,
        "id": game.get("id"),
        "key": game.get("key") or (f"g{game.get('id')}" if game.get("id") is not None else ""),
    }


def deal_from_note(note: str | None) -> str:
    if not note:
        return ""
    if re.search(r"\d+\s*[-–]\s*\d+\s*(?:yrs?|years?)", note, re.I):
        return ""
    m = re.search(r"(\d+)\s*-?\s*(?:year|yrs?)", note, re.I)
    if not m:
        return ""
    n = int(m.group(1))
    if n < 1:
        return ""
    words = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]
    option = " + player option" if "player option" in note.lower() else (" + team option" if "team option" in note.lower() else "")
    years = "one-year" if n == 1 else f"{words[n] if n < len(words) else n}-year"
    return f"{years} deal{option}"


def tx_payload(tx: dict, *, season: str) -> dict:
    kind = str(tx.get("type") or "transaction").replace("_", "-")
    who = [w for w in (tx.get("who") or []) if str(w).strip()]
    note = " ".join(p for p in ((tx.get("note") or ""), (tx.get("note2") or "")) if p).strip()
    deal = deal_from_note(note)
    confirmed = deal or ""
    # Only show contract language pulled from the recorded note.
    return {
        "kind": "transaction",
        "tx_kind": kind,
        "season": str(season),
        "season_label": f"Season {season}" if str(season).isdigit() else str(season),
        "team": tx.get("team") or "League",
        "teams": tx.get("teams") or ([tx.get("team")] if tx.get("team") else []),
        "who": who,
        "deal": confirmed,
        "note": note,
        "date": tx.get("d") or tx.get("date") or "",
        "id": tx.get("id") or tx.get("newsroom_id") or "",
    }


def ranking_payload(board: dict, *, variant: str = "power") -> dict:
    if not board.get("started") and not board.get("ready") and not board.get("rows") and not board.get("items"):
        raise ValueError(board.get("reason") or "Not enough logged games")
    return {
        "kind": variant,
        "season": str(board.get("season") or ""),
        "season_label": f"Season {board.get('season')}",
        "games_logged": board.get("games") or board.get("gamesLogged") or 0,
        "rows": board.get("rows") or board.get("items") or [],
        "up": board.get("up") or [],
        "down": board.get("down") or [],
        "reason": board.get("reason") or board.get("disclaimer") or "",
        "title": board.get("title") or "",
    }


def alt_text(payload: dict) -> str:
    kind = payload.get("kind")
    if kind in ("game", "series", "championship"):
        sides = payload.get("sides") or []
        if len(sides) >= 2:
            a, b = sides[0], sides[1]
            score = f"{short_team(a['team'])} {a['pts']}, {short_team(b['team'])} {b['pts']}"
        else:
            score = payload.get("label") or "Game"
        potg = payload.get("potg") or {}
        extra = f". Player of the game {potg.get('name')}" if potg.get("name") else ""
        head = "Championship" if kind == "championship" else ("Playoff series" if kind == "series" else "Final")
        return f"{head}: {score}{extra}. {payload.get('season_label')}, {payload.get('games_logged')} logged games."
    if kind == "transaction":
        who = ", ".join(payload.get("who") or [])
        deal = payload.get("deal") or ""
        return f"{payload.get('tx_kind')} — {short_team(payload.get('team') or '')} {who} {deal}".strip()
    title = payload.get("title") or kind
    return f"{title}, {payload.get('season_label')}, {payload.get('games_logged')} logged games."
