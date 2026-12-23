"""A game is only saved when the season it belongs to is certain."""
import asyncio
import json

import httpx
import pytest

from pactbot import data
from pactbot.data import League
from test_recording_season import offseason_raw
from test_season4 import league, make_apply, new_game

ADD = {"kind": "add_game", "args": new_game()}
META = {"recording_season": "4", "s3": {"regular_season_final": True}, "s4": {"playoff_ids": [], "crews": {}}}


class Feed:
    """Stands in for the published league.json: serves `raw`, or times out while it is None."""
    def __init__(self, monkeypatch):
        self.raw = None
        monkeypatch.setattr(data.httpx, "get", self.get)

    def get(self, *a, **kw):
        if self.raw is None:
            raise httpx.ConnectTimeout("feed down")
        return httpx.Response(200, json=self.raw, request=httpx.Request("GET", "https://feed.test/league.json"))


@pytest.fixture
def feed(monkeypatch):
    return Feed(monkeypatch)


def restarted_agent(meta=META):
    lg = League(url="https://feed.test/league.json")
    lg.load()
    ag = make_apply([], offseason_raw(), meta)
    ag.league = lg
    return ag


def apply(ag, change=ADD):
    return asyncio.run(ag.apply(change, "admin"))


def test_restart_during_an_outage_saves_nothing_and_keeps_the_approval(feed):
    ag = restarted_agent()
    assert ag.league.on_backup and ag.league.recording == "3"  # the packed copy predates Season 4
    res = apply(ag)
    assert not res.committed and res.keep_pending and not ag.puts
    assert "Nothing changed" in res.message


def test_outage_blocks_edits_and_batches_too(feed):
    ag = restarted_agent()
    for change in ({"kind": "add_games", "args": {"games": [new_game()]}},
                   {"kind": "set_game_date", "args": {"label": "Game 1", "date": "Jan 5"}},
                   {"kind": "grade_out", "args": {"label": "Game 1", "player": "x"}}):
        res = apply(ag, change)
        assert res.keep_pending and not ag.puts, change["kind"]


def test_backup_copy_never_saves_even_when_the_seasons_agree(feed):
    ag = restarted_agent({"recording_season": "3", "s3": {}})
    assert apply(ag).keep_pending and not ag.puts


def test_retry_after_the_feed_returns_saves_to_season_4(feed):
    ag = restarted_agent()
    feed.raw = json.loads(json.dumps(offseason_raw()))
    res = apply(ag)
    assert res.committed and not ag.league.on_backup
    assert ag.puts[0][0] == "games_s4.json" and ag.puts[0][1][0]["id"] == 401


def test_feed_behind_the_season_switch_is_held(feed):
    feed.raw = offseason_raw("3")
    ag = restarted_agent()
    assert not ag.league.on_backup
    assert apply(ag).keep_pending and not ag.puts


def test_later_season_with_games_wins_over_an_unflipped_switch():
    first = dict(new_game(), id=401, full=True)
    raw = offseason_raw()
    raw["seasons"]["4"]["games"] = [first]
    ag = make_apply([], raw, {"recording_season": "3", "s4": {}})
    assert ag._season_problem({"recording_season": "3"}) == ""


def test_unreadable_season_switch_saves_nothing():
    ag = make_apply([], offseason_raw(), META)

    async def broken(method, path, **kw):
        raise RuntimeError("github down")
    ag._gh = broken
    res = apply(ag)
    assert res.keep_pending and "season_meta.json" in res.message


ROWS = [("Team A", 10, 4), ("Team E", 9, 1), ("Team V", 9, 5)]


def table(raw_season):
    raw = {"current_season": "3", "seasons": {"3": raw_season}}
    return [t["team"] for t in league(raw).standings("3")]


def test_standings_follow_the_sites_order():
    rows = [{"team": t, "w": w, "l": l, "gp": w + l, "pf": 0, "pa": 0} for t, w, l in ROWS]
    # Final: the commissioner's seeds. While the season is on: win percentage.
    assert table({"standings": rows, "seeds": ["Team A", "Team V", "Team E"]}) == ["Team A", "Team V", "Team E"]
    assert table({"standings": rows}) == ["Team E", "Team A", "Team V"]
    # An earlier season without seeds keeps the published order.
    raw = {"current_season": "4", "seasons": {"3": {"standings": rows}, "4": {}}}
    assert [t["team"] for t in league(raw).standings("3")] == ["Team A", "Team E", "Team V"]
