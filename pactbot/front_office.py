"""Read the canonical Front Office boards published by pact-stats.

All scoring is performed once by the site pipeline, not independently in Python.
If the current league uses the live database, do not grade a stale GitHub sheet.
"""
from __future__ import annotations

import time
from .moves import norm
from .league_moves_db import database_moves_enabled

VALUE_MIN_GP = 4
MIN_CATEGORIES_FOR_RANK = 2
DISCLAIMER = "Pact Network GM Power Rankings are unofficial and season-specific. They are not official awards or Legacy scores."
LIVE_PAUSED = "Season 4 Front Office rankings are paused until both website and PactBot can grade the same live database revision."
NOT_PUBLISHED = "The verified Front Office board has not been published yet."


def resolve_season(league, season: str | None) -> str:
    return str(season or league.recording or league.current).lower().removeprefix("s")


def unavailable(season, reason):
    return {"season": season, "cards": [], "ranked": [], "available": [],
            "gamesLogged": 0, "started": False, "reason": reason,
            "limitations": [reason], "methodology": "", "disclaimer": DISCLAIMER,
            "unavailable": True}


def build_board(league, season: str | None = None) -> dict:
    season = resolve_season(league, season)
    if season == "4" and database_moves_enabled():
        return unavailable(season, LIVE_PAUSED)
    if league.url and (league.source != league.url or time.time() - league.loaded_at > league.refresh_seconds):
        return unavailable(season, "The current published league feed is unavailable; rankings are paused.")
    feed = league.raw.get("front_office") or {}
    board = (feed.get("boards") or {}).get(f"s{season}") if feed.get("version") == 1 else None
    if not isinstance(board, dict) or board.get("season") != f"s{season}" or not isinstance(board.get("cards"), list):
        return unavailable(season, NOT_PUBLISHED)
    # Thin presentation adapter, not a second formula. Reuse the card rank,
    # values, history and categories exactly as published.
    cards = []
    for card in board["cards"]:
        cats = {cat["id"]: cat["raw"] for cat in card["categories"]}
        cards.append({**card, **cats, "values": card["qualifiedValues"],
                      "best": card["bestValue"], "lowest": card["lowestValue"],
                      "notable": card["notableMoves"]})
    ranked = sorted((c for c in cards if c.get("rank") is not None), key=lambda c: c["rank"])
    return {**board, "season": season, "cards": cards, "ranked": ranked,
            "started": bool(ranked), "unavailable": False,
            "reason": board["disclaimer"] if ranked else "Not enough confirmed categories for a GM ranking."}


def card_for_team(board: dict, team: str) -> dict | None:
    want = norm(team)
    for c in board["cards"]:
        if norm(c["team"]) == want or norm(c["team"].replace("Team ", "")) == want:
            return c
    return None


def player_value(board: dict, name: str) -> dict | None:
    want = norm(name)
    for c in board["cards"]:
        for v in c["values"]:
            if norm(v["player"]) == want:
                return {**v, "team": c["team"]}
    return None


def rankings_text(board: dict) -> str:
    if not board["ranked"]:
        return board["reason"] if board.get("unavailable") else board["reason"] + "\n" + " ".join(board["limitations"][:2])
    lines = []
    for c in board["ranked"]:
        cap = c["captain"] or "captain unverified"
        left = f"{c['remaining']} tok" if c["remaining"] is not None else "tokens unknown"
        lines.append(f"`{c['rank']}.` **{c['team']}** · {cap} · {left}")
    lines.append("")
    lines.append(board["disclaimer"])
    return "\n".join(lines)


def office_text(card: dict, board: dict) -> str:
    rank = f"#{card['rank']}" if card.get("rank") else "Unranked"
    bits = [f"**{card['team']}** · {card.get('captain') or 'Captain unverified'} · {rank}"]
    if card.get("remaining") is not None:
        rem = card["remaining"]
        if rem < 0:
            bits.append(f"Over cap by **{-rem}** of {card['cap']}.")
        else:
            bits.append(f"Remaining tokens: **{rem}** of {card['cap']}.")
    else:
        bits.append("Remaining tokens unknown until every token-counting year is posted.")
    for cat in card["categories"]:
        raw = "n/a" if cat["raw"] is None else f"{cat['raw']:.2f}"
        bits.append(f"**{cat['id']}**: {raw}. {cat['detail']}")
    bits.append(f"**historical**: {', '.join(card['honors']) or 'No confirmed prior titles, GM awards, or playoff appearances.'}")
    if card.get("best"):
        b = card["best"]
        bits.append(f"Best qualified value: **{b['player']}** {b['perYear']:.2f} Game Score / year ({b['gp']} GP).")
    if card.get("lowest"):
        w = card["lowest"]
        bits.append(f"Lowest qualified value: **{w['player']}** {w['perYear']:.2f} Game Score / year.")
    if card.get("notable"):
        bits.append("Confirmed moves: " + "; ".join(f"{m['type']} {m['who']}" for m in card["notable"][:5]))
    bits.append(board["disclaimer"])
    return "\n".join(bits)


def editorial_facts(board: dict) -> dict:
    if not board["ranked"]:
        raise ValueError(board["reason"])
    rows = []
    for c in board["ranked"][:8]:
        rows.append({
            "rank": c["rank"],
            "team": c["team"],
            "captain": c["captain"],
            "remaining": c["remaining"],
            "best": c["best"]["player"] if c.get("best") else None,
        })
    return {
        "angle": "gm-rankings",
        "kind": "column",
        "season": f"s{board['season']}",
        "sample_size": (
            f"Season {board['season']} Front Office board. "
            + ("No games logged." if not board["gamesLogged"] else f"{board['gamesLogged']} regular-season games.")
        ),
        "disclaimer": board["disclaimer"],
        "rankings": rows,
        "limitations": board["limitations"],
        "related_teams": [c["team"] for c in board["cards"]],
        "related_players": [c["captain"] for c in board["cards"] if c.get("captain")],
        "event_ids": [f"gm-rankings:s{board['season']}"],
        "unknown": ["Unofficial calculated ranks. Official awards and Legacy scores are unchanged."],
    }

