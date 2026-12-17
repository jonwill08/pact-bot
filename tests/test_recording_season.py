"""Offseason split: writes follow league.json recording_season, display follows current_season."""
import asyncio

from pactbot.ask import build_context
from pactbot.data import League
from test_season4 import league, make_apply, new_game, raw_s4


def offseason_raw(recording="4"):
    raw = raw_s4(current="3")
    raw["seasons"]["3"]["status"] = "final"
    if recording is not None:
        raw["recording_season"] = recording
    return raw


def test_recording_falls_back_to_current_season():
    assert league(raw_s4()).recording == "4"
    assert league(offseason_raw(None)).recording == "3"
    assert league(offseason_raw("")).recording == "3"


def test_offseason_display_is_current_season_writes_are_recording_season():
    lg = league(offseason_raw())
    assert lg.current == "3" and lg.recording == "4"
    assert "SEASON 3 (CURRENT)" in build_context(lg)
    assert "SEASON 4 (CURRENT)" not in build_context(lg)


def test_first_offseason_game_goes_to_season_4_as_401():
    ag = make_apply([], offseason_raw(), {"s4": {"playoff_ids": [], "crews": {}}})
    res = asyncio.run(ag.apply({"kind": "add_game", "args": new_game()}, "admin"))
    assert res.committed and ag.puts[0][0] == "games_s4.json"
    saved = ag.puts[0][1]
    assert [g["id"] for g in saved] == [401]
    assert [sd["team"] for sd in saved[0]["sides"]] == ["Team Vee", "Team Mace"]


def test_without_recording_season_writes_follow_current_season():
    ag = make_apply([], offseason_raw(None), {"s3": {}})
    asyncio.run(ag.apply({"kind": "add_game", "args": new_game()}, "admin"))
    assert ag.puts[0][0] == "games_s3.json"


def test_team_and_crew_lookup_follow_recording_season():
    raw = offseason_raw()
    raw["seasons"]["4"]["crews"] = {"Team New": "Crew", "Team Vee": "Richmond VA"}
    lg = league(raw)
    ag = make_apply([], raw, {"s4": {}})
    assert ag._recording() == "4"
    assert ag._known_teams() == {"Team New", "Team Vee"}
    assert lg.crew_of("Team Vee", lg.recording) == "Richmond VA"
