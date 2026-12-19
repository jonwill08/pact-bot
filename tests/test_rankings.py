from pactbot.data import League
from pactbot.rankings import build_board, outlook, stock_board


def test_season3_rankings_cover_eight_teams_and_differ_from_standings():
    league = League()
    league.load()
    board = build_board(league, "3")
    assert board["started"] is True
    assert len(board["rows"]) == 8
    table = [t["team"] for t in league.standings("3")]
    ranks = [r["team"] for r in board["rows"]]
    assert ranks != table


def test_stock_and_outlook_respect_sample_and_seeds():
    league = League()
    league.load()
    stock = stock_board(league, "3")
    assert stock["ready"] is True
    miss = outlook(league, "3")
    assert miss["available"] is False
    assert "unavailable" in miss["reason"].lower() or "seeding" in miss["reason"].lower()
    empty = outlook(league, "4") if "4" in league.seasons() else outlook(league, "9")
    assert empty["available"] is False


def test_outlook_sums_to_100_with_posted_seeds():
    league = League()
    league.load()
    league.raw.setdefault("seasons", {}).setdefault("3", {})
    league.raw["seasons"]["3"]["seeds"] = [t["team"] for t in league.standings("3")]
    league.raw["seasons"]["3"]["final"] = True
    board = outlook(league, "3")
    assert board["available"] is True
    assert abs(sum(r["pct"] for r in board["rows"]) - 100) < 0.05
    assert len(board["rows"]) == 8
