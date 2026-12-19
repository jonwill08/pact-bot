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


def test_outlook_season3_matches_posted_bracket_and_sums_to_100():
    league = League()
    league.load()
    board = outlook(league, "3")
    assert board["available"] is True
    assert len(board["rows"]) == 8
    assert displayed_share_sum([r["pct"] for r in board["rows"]]) == 100.0
    by_team = {r["team"]: r["pct"] for r in board["rows"]}
    assert by_team["Team EJ"] == 51.2
    assert by_team["Team Algorithm"] == 24.8
    assert {r["team"] for r in board["rows"]} == {
        "Team Algorithm", "Team Vee", "Team EJ", "Team Cut",
        "Team Ahmad", "Team Tone", "Team Tre", "Team Mace",
    }


def test_share_percents_displayed_sum():
    assert displayed_share_sum(share_percents([1, 1, 1, 1, 1, 1, 1, 1])) == 100.0
    assert displayed_share_sum(share_percents([20000, 1, 1, 1, 1, 1, 1, 1])) == 100.0
