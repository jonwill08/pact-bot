"""The stories press questions are written from, on made-up seasons."""
import json

import pytest

from pactbot.data import League
from pactbot.editorial_facts import CARRIED, deal_history, deal_terms, player_background, team_background
from pactbot.storylines import stories


def game(a, b, pa, pb, who_a=(), who_b=()):
    def side(team, pts, who):
        return {"team": team, "pts": pts, "players": [{"p": n, "pts": 10, "reb": 1, "ast": 1, "fg": "4/9", "tp": "1/3"} for n in who]}
    return {"label": "G", "date": "", "sides": [side(a, pa, who_a), side(b, pb, who_b)]}


RED, BLUE = ("Cap", "Star", "Mate"), ("Boss", "Gun")


@pytest.fixture
def league(monkeypatch):
    lg = League()
    line = {"gp": 8, "reb": 3, "ast": 2}
    lg.raw = {
        "current_season": "3", "recording_season": "4", "hidden": {}, "transactions": [],
        "contracts_s4": [
            {"team": "Team Red", "used": 5, "cap": 12, "rows": [["Star", "Star", "3 yrs (1 left)", "1 yr", "ok", ""], ["Mate", "Mate", "2 yrs (re-signed)", "2 yrs", "ok", ""]]},
            {"team": "Team Blue", "used": 9, "cap": 12, "rows": [["New (SG 6'4)", None, "1 yr", "1 yr", "ok", ""]]}],
        "seasons": {"3": {
            "champion": "Team Red", "captains": {"Team Red": "Cap", "Team Blue": "Boss"},
            "rosters": {"Team Red": list(RED), "Team Blue": list(BLUE)},
            "standings": [{"team": "Team Red", "w": 6, "l": 2}, {"team": "Team Blue", "w": 5, "l": 3}],
            "series": [{"round": "Final · #1 Red vs #2 Blue", "a": "Team Red", "b": "Team Blue", "wa": 2, "wb": 1}],
            "players": [{"player": "Star", "team": "Team Red", "pts": 20.5, **line}, {"player": "Mate", "team": "Team Red", "pts": 9, **line},
                        {"player": "Gun", "team": "Team Blue", "pts": 18, **line}],
            "awards": [{"award": "All-Pact 1st Team", "players": ["Star"]}, {"award": "MVP", "players": ["Star"]}],
            "games": [game("Team Red", "Team Blue", 46, 71, RED, BLUE), game("Team Red", "Team Blue", 49, 41, RED, BLUE), game("Team Red", "Team Blue", 50, 42, RED, BLUE)]},
            "4": {"games": []}}}
    lg.maybe_refresh = lambda: None
    lg._fill_rosters()
    return lg


def told(league, tag, about="team"):
    return {s["kind"]: s for s in stories(league, (team_background if about == "team" else player_background)(league, tag))}


def test_champions_are_told_as_champions(league):
    got = told(league, "Cap")
    assert list(got)[0] == "finish" and got["finish"]["facts"] == "Red are the defending champions. They won the Season 3 title, beating Blue in the Final."
    assert "46" not in json.dumps(got)                       # no single-game scores for the writer to trip over
    assert got["rival"]["facts"] == "Red and Blue played 3 times last season, playoffs included, and Red won 2."
    assert "nobody is new" in got["group"]["facts"] and "MVP and All-Pact 1st Team" in got["stars"]["facts"]
    assert got["business"]["facts"] == "This is the last season on Star's contract."


def test_the_beaten_finalist_hears_about_the_loss_and_who_left(league):
    got = told(league, "Boss")
    assert got["finish"]["facts"] == "Blue lost Season 3 one win short of the title, to Red."
    assert "Gun, who averaged 18 points a game last season, is gone." in got["loss"]["facts"]
    assert "New" in got["group"]["facts"] and "6'4" not in json.dumps(got)
    assert "open roster spot and 3 of their 12" in got["business"]["facts"]


def test_player_stories(league):
    got = told(league, "Star", "player")
    assert "defending champions" in got["finish"]["facts"] and got["awards"]["facts"] == "Star won MVP and All-Pact 1st Team last season."
    league.raw["hidden"] = {"Star": "x"}
    assert not set("0123456789") & set(json.dumps([s["facts"].replace("Season 3", "") for s in told(league, "Star", "player").values()]))
    assert "20.5" not in json.dumps(told(league, "Cap"))
    league.raw["seasons"] = {"4": {"games": []}}
    assert list(told(league, "Nobody", "player")) == ["open"]  # always something to ask


def test_old_deals_are_still_known_once_the_database_sheet_is_in_use(league):
    """The database keeps the years on a deal, not when it was signed."""
    live = [{"team": "Team Red", "used": 5, "cap": 12, "rows": [["Star", "Star", "1 yr · guaranteed starter", "1 yr", "ok", ""], ["Mate", "Mate", "2 yrs", "2 yrs", "ok", ""],
                                                                 ["Late", "Late", "2 yrs", "2 yrs", "ok", ""]]}]
    sheet = {"CONTRACTS4": live, "TX": [], "FREE_AGENTS": [], "CAPT3": {"Team Red": "Cap"}}
    for _ in range(2):   # the sheet is refreshed over and over
        league.use_sheet(sheet)
    deals = {r["gamertag"]: r.get("contract") for r in team_background(league, "Cap")["roster"]}
    assert deals["Star"] == "1 yr · guaranteed starter" + CARRIED and deals["Mate"] == "2 yrs (re-signed)" and deals["Late"] == "2 yrs"
    assert player_background(league, "Star")["contract"]["terms"].endswith(CARRIED)
    star = live[0]["rows"][0]
    assert deal_history([*star[:3], "3 yrs", "ok", ""], league.raw, "Team Red") == ""       # a different length is a different deal
    league.raw["transactions"] = [{"team": "Team Red", "type": "Extension", "who": ["Star"]}]
    assert deal_terms(star, league.raw, "Team Red") == "1 yr · guaranteed starter"           # signed again since the sheet was posted


def test_a_pairing_story_says_what_was_noticed():
    from pactbot.storylines import _fit
    split = {"player": "A", "teammate": "B", "better": "without", "fact": "A averaged 10.0 points in 5 games when B also played (team 5-0) and 20.0 in 5 games when B didn't (team 5-0)."}
    story = _fit([split])[0]
    assert story["facts"].startswith("A scored more when B didn't play.") and "(team" not in story["facts"]
    assert _fit([{**split, "better": "with"}])[0]["facts"].startswith("A scored more when B played too.")
