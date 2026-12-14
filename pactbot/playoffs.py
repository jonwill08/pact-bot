"""Playoff bookkeeping for games the bot adds after the regular season is final.

season_meta.json (site repo) is what makes a game a playoff game: its id goes in `playoff_ids`, its label
("Round 1 G2") in `playoff_labels`, and it joins the series in `series`. Without that, the site counts it
as a regular-season game and the final standings change.
"""
from __future__ import annotations

ROUNDS = ["Round 1", "Semifinals", "Final"]  # 8 teams, best of 3 each round


def _short(team: str) -> str:
    return team[5:] if team.startswith("Team ") else team


def is_playoffs(meta_season: dict | None) -> bool:
    return bool(meta_season and meta_season.get("regular_season_final"))


def place_game(meta_season: dict, game_id: int, a: str, b: str) -> str:
    """Put game `game_id` (team a vs team b) into its series, creating the series if this pair hasn't met
    in the playoffs yet. Mutates meta_season. Returns the game's playoff label."""
    series = meta_season.setdefault("series", [])
    pair = {a, b}
    s = next((x for x in series if {x["a"], x["b"]} == pair), None)
    if s is None:
        # Next round for these teams: one past the furthest round either has played in.
        depth = max(sum(1 for x in series if t in (x["a"], x["b"])) for t in (a, b))
        name = ROUNDS[min(depth, len(ROUNDS) - 1)]
        seeds = meta_season.get("seeds") or []
        sa = seeds.index(a) + 1 if a in seeds else None
        sb = seeds.index(b) + 1 if b in seeds else None
        hi, lo = (a, b) if (sa or 99) <= (sb or 99) else (b, a)
        tag = lambda t: (f"#{seeds.index(t) + 1} " if t in seeds else "") + _short(t)
        s = {"round": f"{name} · {tag(hi)} vs {tag(lo)}", "ids": [], "a": hi, "b": lo}
        series.append(s)
    if game_id not in s["ids"]:
        s["ids"].append(game_id)
    label = f"{s['round'].split(' · ')[0]} G{s['ids'].index(game_id) + 1}"
    ids = meta_season.setdefault("playoff_ids", [])
    if game_id not in ids:
        ids.append(game_id)
    meta_season.setdefault("playoff_labels", {})[str(game_id)] = label
    return label
