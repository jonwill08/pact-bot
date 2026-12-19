"""The bot consumes published boards; no second scorer or machine-specific fixture."""
import json
import os
import time
from pathlib import Path

import pytest

from pactbot.data import League
from pactbot import front_office as FO
from pactbot.commands import contract_value


def fixture():
    value = {"player": "Star", "years": 2, "gp": 10, "gs": 14.0, "perYear": 7.0, "window": "prior"}
    category = {"id": "efficiency", "raw": 7.0, "available": True, "z": 0.2, "detail": "Published"}
    card = {
        "team": "Team Cut", "captain": "captain", "rank": 1, "remaining": 4, "cap": 12,
        "score": 0.2, "categories": [category], "honors": [], "historicalRank": 4,
        "qualifiedValues": [value], "bestValue": value, "lowestValue": None, "notableMoves": [],
    }
    board = {"season": "s4", "cards": [card], "ranked": [card], "available": ["efficiency"],
             "gamesLogged": 0, "disclaimer": FO.DISCLAIMER, "limitations": [], "methodology": "Single source"}
    league = League()
    league.raw = {"recording_season": "4", "current_season": "3",
                  "seasons": {"3": {}, "4": {}}, "front_office": {"version": 1, "boards": {"s4": board}}}
    return league, card


@pytest.fixture(autouse=True)
def static_mode(monkeypatch):
    monkeypatch.delenv("PACT_DATABASE_MOVES", raising=False)


def test_published_rank_and_values_are_used_exactly():
    league, card = fixture()
    board = FO.build_board(league)
    actual = FO.card_for_team(board, "Cut")
    for field in ("score", "rank", "captain", "remaining", "categories", "historicalRank", "qualifiedValues"):
        assert actual[field] == card[field]
    assert FO.player_value(board, "Star")["perYear"] == 7
    assert "7.00" in contract_value(league, "Star")
    assert "Team Cut" in FO.rankings_text(board)


def test_missing_or_mismatched_board_is_not_reconstructed():
    league, _ = fixture()
    assert FO.build_board(league, "3")["unavailable"]
    league.raw["front_office"]["version"] = 2
    board = FO.build_board(league)
    assert board["unavailable"] and not board["ranked"]
    with pytest.raises(ValueError):
        FO.editorial_facts(board)


def test_live_mode_refuses_static_s4_even_with_published_board(monkeypatch):
    league, _ = fixture()
    monkeypatch.setenv("PACT_DATABASE_MOVES", "1")
    board = FO.build_board(league)
    assert board["unavailable"] and not board["cards"]
    assert FO.LIVE_PAUSED in FO.rankings_text(board)
    assert FO.LIVE_PAUSED in contract_value(league, "Star")
    with pytest.raises(ValueError):
        FO.editorial_facts(board)


def test_failed_or_stale_remote_feed_does_not_publish_ranks():
    league, _ = fixture()
    league.url = "https://example.invalid/league.json"
    league.source = "bundle"
    assert FO.build_board(league)["unavailable"]
    league.source = league.url
    league.loaded_at = time.time() - league.refresh_seconds - 1
    assert FO.build_board(league)["unavailable"]
    league.loaded_at = time.time()
    assert not FO.build_board(league)["unavailable"]


def test_editorial_packet_is_grounded_in_published_rows():
    league, card = fixture()
    board = FO.build_board(league)
    facts = FO.editorial_facts(board)
    assert facts["rankings"] == [{"rank": card["rank"], "team": card["team"],
        "captain": card["captain"], "remaining": card["remaining"], "best": "Star"}]
    assert facts["season"] == "s4"


def test_real_export_when_provided(monkeypatch):
    path = os.environ.get("PACT_FRONT_OFFICE_FIXTURE")
    if not path:
        pytest.skip("Set PACT_FRONT_OFFICE_FIXTURE to the site pipeline's generated league.json for cross-repo integration")
    league = League()
    league.raw = json.loads(Path(path).read_text())
    boards = league.raw["front_office"]["boards"]
    for season, expected in boards.items():
        board = FO.build_board(league, season)
        assert not board["unavailable"]
        assert [(r["team"], r["rank"]) for r in board["ranked"]] == [(r["team"], r["rank"]) for r in expected["ranked"]]
        for card in expected["cards"]:
            actual = FO.card_for_team(board, card["team"])
            assert actual["categories"] == card["categories"]
            assert actual["values"] == card["qualifiedValues"]
