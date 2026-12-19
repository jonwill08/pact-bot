from pactbot.data import League
from pactbot.rankings import build_board, displayed_share_sum, outlook, share_percents, stock_board


def test_season3_rankings_cover_eight_teams_and_differ_from_standings():
    league = League()
    league.load()
    board = build_board(league, "3")
    assert board["started"] is True
    assert len(board["rows"]) == 8
    table = [t["team"] for t in league.standings("3")]
    ranks = [r["team"] for r in board["rows"]]
    assert ranks != table


def test_stock_ready_and_season4_outlook_deferred():
    league = League()
    league.load()
    stock = stock_board(league, "3")
    assert stock["ready"] is True
    empty = outlook(league, "4") if "4" in league.seasons() else outlook(league, "9")
    assert empty["available"] is False


def test_outlook_needs_explicit_seeds_and_sums_to_100():
    league = League()
    league.load()
    data = league.season("3")
    assert outlook(league, "3")["available"] is False
    teams = [t["team"] for t in league.standings("3")]
    assert len(teams) == 8
    data["seeds"] = teams
    data["final"] = True
    board = outlook(league, "3")
    assert board["available"] is True
    assert len(board["rows"]) == 8
    assert displayed_share_sum([r["pct"] for r in board["rows"]]) == 100.0
    assert board == outlook(league, "3")


def test_stock_rejects_one_game_spike_and_includes_players():
    league = League()
    def games(points):
        return [{"id": i+1, "full": True, "playoff": False, "sides": [
            {"team": "Team A", "pts": pts, "players": [{"p": "PlayerA", "pts": pts, "fg": "0/0", "ft": "0/0"}]},
            {"team": "Team B", "pts": 50, "players": []},
        ]} for i, pts in enumerate(points)]
    league.raw = {"current_season":"4", "seasons":{"4":{"games":games([60,60,60,60,60,100])}}}
    board = stock_board(league, "4")
    assert not board["up"]
    league.raw["seasons"]["4"]["games"] = games([60,60,60,80,80,80])
    board = stock_board(league, "4")
    assert any(x.startswith("A:") for x in board["up"])
    assert any(x.startswith("PlayerA:") for x in board["up"])
    assert any(x.startswith("B:") for x in board["down"])


def test_share_percents_displayed_sum():
    assert displayed_share_sum(share_percents([1, 1, 1, 1, 1, 1, 1, 1])) == 100.0
    assert displayed_share_sum(share_percents([20000, 1, 1, 1, 1, 1, 1, 1])) == 100.0
