"""The right season, the right source, and one player against one opponent. Expected numbers were read off the box scores by hand."""
import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from pactbot import lookup
from pactbot.agent import Agent
from pactbot.data import League


@pytest.fixture
def league():
    """The data packed in the bot (Seasons 1 to 3 finished) with Season 4 posted but not started, as on the live site."""
    lg = League()
    lg.maybe_refresh = lambda: None
    lg.raw = json.loads((Path(__file__).parent.parent / "data" / "league.json").read_text())
    lg.raw["recording_season"] = "4"
    lg.raw["seasons"]["4"] = {"status": "not started", "games": [], "players": [], "po_players": [], "standings": [],
                              "captains": {"Team EJ": "wristfroze5379"},
                              "rosters": {"Team EJ": ["wristfroze5379", "omgimsobricked", "IvFlight"], "Team Vee": ["LILVEEJR"]}}
    return lg


@pytest.fixture
def agent(league):
    return Agent(SimpleNamespace(user=None), league)


# ---------------- which season ----------------

@pytest.mark.parametrize("said, want", [(None, "3"), ("", "3"), ("3", "3"), ("S2", "2"), ("season 1", "1"), ("season two", "2"), ("this season", "3"),
                                        ("last season", "3"), ("the last season", "3"), ("4", "4")])
def test_seasons_people_name(league, said, want):
    assert lookup.pick_season(league, said) == want


def test_last_season_moves_on_once_the_new_one_has_games(league):
    league.raw["seasons"]["4"]["games"] = league.games("3")[:1]
    league.raw["current_season"] = "4"
    assert lookup.pick_season(league, "last") == "3" and lookup.pick_season(league, None) == "4"


STAT_TOOLS = [("player", {"name": "omgimsobricked"}), ("game", {"label": "latest"}), ("games", {}), ("leaders", {"stat": "pts"}),
              ("versus", {"player": "omgimsobricked", "opponent": "Vee"}), ("league_info", {"topic": "standings"}), ("league_info", {"topic": "awards"})]


@pytest.mark.parametrize("tool, args", [*STAT_TOOLS, ("team", {"team": "Vee"})])
@pytest.mark.parametrize("asked", ["7", "season 12", "s9"])
def test_a_season_that_does_not_exist_is_never_swapped_for_another(agent, tool, args, asked):
    out = agent.run_tool(tool, {**args, "season": asked})
    assert "There is no Season" in out and "pts=" not in out and "45-58" not in out


@pytest.mark.parametrize("tool, args", STAT_TOOLS)
def test_a_season_with_no_games_says_so(agent, tool, args):
    out = agent.run_tool(tool, {**args, "season": "4"})
    assert "Season 4 has no games yet" in out and "Season 3" in out and "pts=" not in out


@pytest.mark.parametrize("asked", ["2 and 3", "summer", "all"])
def test_one_season_tools_do_not_guess(agent, asked):
    assert "isn't one season" in agent.run_tool("games", {"season": asked})


def test_answers_name_their_season(agent):
    for tool, args in STAT_TOOLS:
        assert "Season 3" in agent.run_tool(tool, args), tool


# ---------------- who played for whom, and who is where now ----------------

def test_a_past_team_comes_from_box_scores_and_the_current_one_from_the_sheet(agent):
    out = agent.run_tool("player", {"name": "omgimsobricked"})
    assert "Team now, by the Season 4 contract sheet: Team EJ" in out
    assert "Season 3 box scores: played for Team Ahmad (16 games)." in out


def test_a_midseason_trade_shows_both_teams(league):
    assert lookup.teams_played_for(league, "GGucci187", "3") == [("Team Tre", 7), ("Team Mace", 4)]


def test_a_past_lineup_lists_who_played_not_who_is_signed(agent):
    out = agent.run_tool("team", {"team": "Ahmad", "season": "3"})
    played = next(x for x in out.splitlines() if x.startswith("Played for them"))
    assert "omgimsobricked 16 games" in played and "Symmph" not in played


def test_a_traded_player_is_on_the_new_team(league):
    assert league.current_team("IvFlight") == "Team EJ"           # Vee in Season 3
    assert league.current_team("CashoutAC") is None               # on no Season 4 sheet here
    league.raw["seasons"]["4"]["rosters"] = {}
    assert league.current_team("IvFlight") == "Team Vee"          # nothing posted yet: last season's


def test_a_move_approved_a_minute_ago_counts(agent):
    row = lambda tag: [tag, tag, "1 yr", "1 yr", "ok", ""]
    agent.moves_live = (time.time(), {"CONTRACTS4": [{"team": "Team Tone", "rows": [row("IvFlight")]}], "CONTRACTS3": [], "CAPT3": {}, "TX": []})
    assert agent.team_now("IvFlight") == "Team Tone"


# ---------------- one player against one opponent ----------------

def test_versus_matches_the_box_scores(agent):
    out = agent.run_tool("versus", {"player": "omgimsobricked", "opponent": "Vee", "season": "3", "stage": "regular"})
    assert out.startswith("omgimsobricked against Team Vee, Season 3, regular season, from box scores: 2 games, 1-1. Averages: 17.5 pts")
    assert "Game 22 (id 322" in out and "for Team Ahmad, L 45-58 vs Team Vee. 13 pts" in out
    assert "Game 37 (id 337" in out and "for Team Ahmad, W 61-40 vs Team Vee. 22 pts" in out


def test_versus_keeps_the_stages_apart(agent):
    ask = {"player": "omgimsobricked", "opponent": "Vee", "season": "3"}
    out = agent.run_tool("versus", {**ask, "stage": "playoffs"})
    assert "they didn't meet" in out and "2 times in the regular season" in out and "played for Team Ahmad (16 games)" in out
    both = agent.run_tool("versus", {"player": "wristfroze5379", "opponent": "Team Vee", "season": "3"})
    assert "4 games, 2-2" in both and "Regular season: 2 games, 2-0" in both and "Playoffs: 2 games, 0-2" in both


def test_versus_against_a_player_and_across_seasons(agent, league):
    out = agent.run_tool("versus", {"player": "omgimsobricked", "opponent": "IvFlight", "season": "3"})
    games = [g for g in league.games("3") if {"omgimsobricked", "IvFlight"} <= {p["p"] for sd in g["sides"] for p in sd["players"]}]
    apart = [g for g in games if not any({"omgimsobricked", "IvFlight"} <= {p["p"] for p in sd["players"]} for sd in g["sides"])]
    assert apart and f": {len(apart)} game" in out
    every = agent.run_tool("versus", {"player": "omgimsobricked", "opponent": "Vee", "season": "all"})
    assert "Seasons 1, 2 and 3" in every and "- S3 Game 22" in every


def test_versus_says_who_it_could_not_find(agent):
    assert "No player found" in agent.run_tool("versus", {"player": "zzzzqqqq", "opponent": "Vee"})
    assert "No team or player called 'zzzzqqqq'" in agent.run_tool("versus", {"player": "omgimsobricked", "opponent": "zzzzqqqq"})


def test_a_hidden_player_stays_hidden(agent, league):
    league.raw["hidden"] = {"omgimsobricked": "MYSTERY"}
    out = agent.run_tool("versus", {"player": "omgimsobricked", "opponent": "Vee"})
    assert "MYSTERY" in out and "pts" not in out
    assert "pts" not in agent.facts("roast omgimsobricked", "omgimsobricked") and "MYSTERY" in agent.facts("", "omgimsobricked")


# ---------------- what goes out with every question ----------------

def test_the_prompt_has_the_seasons_and_not_every_stat_line(agent):
    text = agent.system()
    assert "Season 3: final, 65 games, champion Team Algorithm" in text and "Season 4: not started, no games yet, new games go here" in text
    assert "Stats default to Season 3" in text and "pts=" not in text


def test_a_message_carries_facts_on_the_speaker_and_who_they_name(agent):
    out = agent.facts("was I better than Slummyy20 against Vee", "omgimsobricked").splitlines()
    assert [x.split(":")[0] for x in out] == ["omgimsobricked", "Slummyy20", "Team Vee"]
    assert "now on Team EJ. Season 3 box scores: played for Team Ahmad (16 games)" in out[0] and "pts=" in out[0]
    assert agent.facts("yo", None) == ""
    assert len(agent.facts(" ".join(agent.league.all_players()), None).splitlines()) == 6


# ---------------- old data ----------------

def test_old_data_is_admitted_in_every_lookup(agent, league):
    league.url, league.source, league.loaded_at = "https://x/league.json", "https://x/league.json", time.time()
    assert league.stale() == "" and "DATA WARNING" not in agent.run_tool("games", {})
    league.loaded_at -= 3 * 3600
    assert agent.run_tool("games", {}).startswith("DATA WARNING: The stats site hasn't answered for 3 hours")
    assert "DATA WARNING" not in agent.run_tool("weekly_digest", {})
    league.loaded_at, league.sheet_expected = time.time(), True
    assert "live contract sheet can't be read" in league.stale()


def test_a_failed_sheet_read_does_not_look_fresh(agent, league, monkeypatch):
    from pactbot import transactions
    from pactbot.league_moves_db import refresh_agent_sheet
    league.url, league.source, league.loaded_at = "https://x", "https://x", time.time()
    store = transactions._store(agent)
    store.at = time.time() - 5 * 3600

    async def old(force=False):
        return {"CONTRACTS4": [{"team": "Team EJ", "rows": []}], "TX": [], "FREE_AGENTS": [], "CAPT3": {}}
    monkeypatch.setattr(store, "get", old)
    asyncio.run(refresh_agent_sheet(agent))
    assert "contract sheet was last read 5 hours ago" in league.stale()


# ---------------- Game Center ----------------

def test_bookings_read_like_plans(agent):
    board = {"enabled": True, "season": "s4", "problem": "", "ready": [{"team": "Team Cut"}], "awaiting": [],
             "confirmed": [{"teams": ["Team EJ", "Team Vee"], "games": 2}], "remaining": [{"teams": ["Team EJ", "Team Vee"], "left": 2}]}
    out = lookup.bookings_text(board)
    assert "Booked, not played yet: Team EJ vs Team Vee (2 games)" in out and "Ready to play now: Team Cut" in out and "not a result" in out
    assert "isn't open" in lookup.bookings_text({"enabled": False})
    assert "Game Center isn't on" in asyncio.run(agent.bookings())
