"""All-time (career) leaders: season 'all' must combine every season, weighted by games played."""
import sys
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pactbot.agent import Agent  # noqa: E402
from pactbot.data import League, is_all_seasons  # noqa: E402
from pactbot.recap import game_score  # noqa: E402

league = League()
league.load()
agent = Agent(SimpleNamespace(), league)


def _lines(text):
    return [l for l in text.splitlines() if l[:1].isdigit()]


def _per_game_totals(playoffs=False):
    """Independent game-by-game sums: gp and Game Score per player, hidden players dropped."""
    hidden = set(league.raw.get("hidden", {}))
    gp, gs, seasons = defaultdict(int), defaultdict(float), defaultdict(set)
    for s in league.seasons():
        for g in league.games(s):
            if bool(g.get("playoff")) != playoffs:
                continue
            for sd in g["sides"]:
                for p in sd["players"]:
                    if p["p"] in hidden:
                        continue
                    gp[p["p"]] += 1
                    gs[p["p"]] += game_score(p)
                    seasons[p["p"]].add(s)
    return gp, gs, seasons


def test_all_synonyms():
    for s in ("all", "All", "career", "all-time", "alltime", "all time", "Season all", "all seasons"):
        assert is_all_seasons(s), s
    for s in (None, "", "1", "3", "season 2"):
        assert not is_all_seasons(s), s


def test_all_differs_from_current_season_and_includes_earlier_seasons():
    career = agent.run_tool("leaders", {"stat": "gs", "season": "all", "n": 15})
    s3 = agent.run_tool("leaders", {"stat": "gs", "season": "3", "n": 15})
    assert career != s3
    assert career.startswith("All-time (career) gs leaders, regular season, S1-S3")
    rows = _lines(career)
    # Players whose careers span earlier seasons show those seasons.
    assert any("(S1, S2, S3)" in r for r in rows)
    # DreLimitz- has 4 S3 games but 21 regular-season games across all seasons.
    dre = next(r for r in rows if "DreLimitz-" in r)
    assert "in 21 games" in dre


def test_games_weighting_matches_game_by_game_sum():
    gp, gs, _ = _per_game_totals()
    need = league.career_qualify()
    expect = sorted(((gs[n] / gp[n], n) for n in gp if gp[n] >= need), reverse=True)
    got = league.career_leaders("gs", n=15)
    assert [r["player"] for r in got] == [n for _, n in expect[:15]]
    for r in got:
        assert r["gp"] == gp[r["player"]]
        assert abs(r["_raw"]["gs"] - gs[r["player"]] / gp[r["player"]]) < 1e-9


def test_weighting_is_not_average_of_season_averages():
    # Build a tiny league: 1 game of 30 pts in S1, 3 games of 10 pts in S2.
    tiny = League()
    def game(i, pts, po=False):
        return {"id": i, "full": True, "playoff": po, "label": f"Game {i}", "sides": [
            {"team": "Team A", "pts": pts, "players": [{"p": "alpha", "pts": pts, "reb": 0, "ast": 0, "stl": 0, "blk": 0, "to": 0, "fg": "0/0", "tp": "0/0", "ft": "0/0"}]},
            {"team": "Team B", "pts": 0, "players": [{"p": "beta", "pts": 0, "reb": 0, "ast": 0, "stl": 0, "blk": 0, "to": 0, "fg": "0/0", "tp": "0/0", "ft": "0/0"}]},
        ]}
    tiny.raw = {"current_season": "2", "seasons": {
        "1": {"games": [game(1, 30)], "players": []},
        "2": {"games": [game(2, 10), game(3, 10), game(4, 10)], "players": []},
    }}
    alpha = next(r for r in tiny.career_rows() if r["player"] == "alpha")
    assert alpha["gp"] == 4
    assert alpha["pts"] == 15.0  # (30 + 10 + 10 + 10) / 4, not (30 + 10) / 2 = 20


def test_career_qualifier_scales_and_excludes_small_samples():
    import math
    total = 0.0
    for s in league.seasons():
        games = [g for g in league.games(s) if not g.get("playoff")]
        teams = {sd["team"] for g in games for sd in g["sides"]}
        total += 2 * len(games) / len(teams)
    need = math.ceil(total / 2 - 1e-9)
    assert league.career_qualify() == need
    assert league.career_qualify(playoffs=True) == 2
    out = agent.run_tool("leaders", {"stat": "gs", "season": "all", "n": 50})
    assert f"Qualified: {need}+ games" in out.splitlines()[0]
    gp, _, _ = _per_game_totals()
    for line in _lines(out):
        name = line.split(". ", 1)[1].split(" (")[0]
        assert gp[name] >= need, line


def test_hidden_players_excluded_from_career():
    hidden = set(league.raw.get("hidden", {}))
    assert hidden
    names = {r["player"] for r in league.career_rows()} | {r["player"] for r in league.career_rows(playoffs=True)}
    assert not (names & hidden)


def test_single_season_leaders_unchanged():
    out = agent.run_tool("leaders", {"stat": "pts", "season": "1", "n": 1})
    assert out.startswith("1. IICertifiedII")
