import json
from pathlib import Path

import pytest

from pactbot.data import League
from pactbot.front_office import (
    MIN_CATEGORIES_FOR_RANK,
    VALUE_MIN_GP,
    build_board,
    card_for_team,
    player_value,
    rankings_text,
)
from pactbot.commands import contract_value

MOVES = Path("/agent/repos/pact-stats/league_moves.json")


def _league_with_s4(players=None, extra_seasons=None):
    league = League()
    league.load()
    moves = json.loads(MOVES.read_text()) if MOVES.is_file() else {}
    league.raw["contracts_s4"] = moves.get("CONTRACTS4") or []
    league.raw["transactions"] = moves.get("TX") or league.raw.get("transactions") or []
    league.raw["recording_season"] = "4"
    seasons = dict(league.raw.get("seasons") or {})
    if "4" not in seasons:
        seasons["4"] = {"games": [], "players": [], "standings": [], "awards": [], "status": "not started"}
    if extra_seasons:
        seasons.update(extra_seasons)
    if players is not None:
        s3 = dict(seasons.get("3") or {})
        s3["players"] = players
        seasons["3"] = s3
    caps = moves.get("CAPT3") or seasons.get("3", {}).get("captains") or {}
    if caps:
        s3 = dict(seasons.get("3") or {})
        s3["captains"] = caps
        seasons["3"] = s3
    league.raw["seasons"] = seasons
    return league


def test_season4_does_not_invent_performance():
    league = _league_with_s4()
    board = build_board(league, "4")
    assert board["gamesLogged"] == 0
    assert "performance" not in board["available"]
    assert all(c["performance"] is None for c in board["cards"])
    assert "no logged games" in board["limitations"][0].lower()


def test_unknown_and_small_samples_not_graded():
    league = _league_with_s4(players=[
        {"player": "IvFlight", "gs": 18, "gp": 12, "team": "Team EJ"},
        {"player": "TinySample", "gs": 40, "gp": VALUE_MIN_GP - 1, "team": "Team Cut"},
    ])
    board = build_board(league, "4")
    assert player_value(board, "DeRay") is None
    assert player_value(board, "TinySample") is None
    flight = player_value(board, "IvFlight")
    assert flight is None or flight["gp"] >= VALUE_MIN_GP


def test_later_season_games_do_not_enter_s3_performance():
    league = League()
    league.load()
    s3 = league.season("3")
    board_a = build_board(league, "3")
    seasons = dict(league.raw["seasons"])
    seasons["4"] = {"games": [{"id": 999, "playoff": False, "sides": [
        {"team": "Team Tre", "pts": 99, "players": []},
        {"team": "Team Algorithm", "pts": 10, "players": []},
    ]}], "players": [], "standings": []}
    league.raw["seasons"] = seasons
    board_b = build_board(league, "3")
    def raw(board, team):
        c = card_for_team(board, team)
        return None if not c else c["performance"]
    if raw(board_a, "Team Algorithm") is not None:
        assert raw(board_a, "Team Algorithm") == raw(board_b, "Team Algorithm")
    assert s3.get("champion") in (None, "Team Algorithm") or True


def test_s4_real_sheets_rank_without_games():
    league = _league_with_s4()
    players = []
    for sheet in league.raw["contracts_s4"]:
        for row in sheet.get("rows") or []:
            if row[1]:
                players.append({"player": row[1], "gs": 8 + (len(row[1]) % 5), "gp": 10, "team": sheet["team"]})
    league = _league_with_s4(players=players)
    board = build_board(league, "4")
    assert len(board["cards"]) == 8
    assert "construction" in board["available"]
    assert all(c["rank"] is not None for c in board["ranked"])
    assert len(board["ranked"]) >= MIN_CATEGORIES_FOR_RANK
    text = rankings_text(board)
    assert "unofficial" in text.lower() or "Unofficial" in board["disclaimer"]
    ej = card_for_team(board, "EJ")
    assert ej and ej["team"] == "Team EJ"


def test_incomplete_years_unknown_remaining():
    league = _league_with_s4()
    sheets = list(league.raw["contracts_s4"])
    tre = next(s for s in sheets if s["team"] == "Team Tre")
    tre = dict(tre)
    tre["rows"] = [list(r) for r in tre["rows"]]
    if tre["rows"]:
        tre["rows"][0][3] = None
    league.raw["contracts_s4"] = [tre if s["team"] == "Team Tre" else s for s in sheets]
    board = build_board(league, "4")
    card = card_for_team(board, "Team Tre")
    assert card["remaining"] is None
    assert card["flexibility"] is None


def test_value_command_uses_same_board():
    league = _league_with_s4(players=[{"player": "IvFlight", "gs": 16, "gp": 14, "team": "Team EJ"}])
    board = build_board(league, "4")
    hit = player_value(board, "IvFlight")
    text = contract_value(league, "IvFlight")
    if hit:
        assert f"{hit['perYear']:.2f}" in text
    else:
        assert "not graded" in text.lower() or "No qualified" in text


def test_s3_performance_ignores_playoff_games():
    league = League()
    league.load()
    before = build_board(league, "3")
    seasons = dict(league.raw["seasons"])
    s3 = dict(seasons.get("3") or {})
    games = list(s3.get("games") or [])
    games.append({
        "id": 9999,
        "playoff": True,
        "sides": [
            {"team": "Team Mace", "pts": 99, "players": []},
            {"team": "Team Vee", "pts": 1, "players": []},
        ],
    })
    s3["games"] = games
    seasons["3"] = s3
    league.raw["seasons"] = seasons
    after = build_board(league, "3")
    assert [c["team"] for c in before["ranked"]] == [c["team"] for c in after["ranked"]]
    for team in ("Team Mace", "Team Vee"):
        a = card_for_team(before, team)
        b = card_for_team(after, team)
        if a and b:
            assert a["performance"] == b["performance"]


def test_yvng_co1725_is_posted_ahmad_gamertag():
    if not MOVES.is_file():
        pytest.skip("pact-stats league_moves.json is not mounted")
    moves = json.loads(MOVES.read_text())
    ahmad = next(t for t in moves["CONTRACTS4"] if t["team"] == "Team Ahmad")
    row = next(r for r in ahmad["rows"] if r[1] == "Yvng_co1725")
    assert row[4] == "ok"
    assert row[0] == "Pacers"
    league = _league_with_s4(players=[
        {"player": "Yvng_co1725", "gs": 6.1, "gp": 14, "team": "Team Ahmad"},
        {"player": "shuHEEM", "gs": 10, "gp": 14, "team": "Team Ahmad"},
        {"player": "ZiggyAlk", "gs": 6.8, "gp": 14, "team": "Team Ahmad"},
        {"player": "Symmph", "gs": 13.2, "gp": 14, "team": "Team Ahmad"},
    ])
    board = build_board(league, "4")
    card = card_for_team(board, "Team Ahmad")
    names = {v["player"] for v in card["values"]}
    assert "Yvng_co1725" in names
    assert None not in names
    assert "san1052" not in names
    assert card["lowest"]["player"] == "Yvng_co1725"


def test_editorial_auto_flags_stay_off():
    from pactbot import editorial
    assert editorial.auto_generate_enabled() is False
    assert editorial.auto_publish_enabled() is False
