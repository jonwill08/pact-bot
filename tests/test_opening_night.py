"""Season 4 opening night: problems found by rehearsing a move and a game on a copy of the bot and database."""
import asyncio
import copy
from types import SimpleNamespace

import psycopg
import pytest

from pactbot import league_moves_db as DB
from pactbot.agent import Agent, Turn
from pactbot.batch import dedupe_games, resolve_team, roster_games
from pactbot.commands import scout_report
from pactbot.data import League
from tests import test_league_moves as L
from tests import test_transactions as T
from tests.state_fakes import MemoryState
from tests.test_league_schema import LocalPostgres

KNOWN = {"Team Vee", "Team EJ"}
VEE = ["LILVEEJR", "EXGKILLA", "Black00woTTV", "IICertifiedII", "HimSnacksTTV"]
EJ = ["wristfroze5379", "IvFlight", "DeRay", "MellyDinero", "StayPaidTwan"]


def players(names):
    return [{"p": n, "g": "B", "pts": 2, "reb": 1, "ast": 1, "stl": 0, "blk": 0, "to": 0,
             "fg": "1/2", "tp": "0/0", "ft": "0/0"} for n in names]


def sheet(team, names):
    return {"team": team, "rows": [[n, n, "1 yr", "1 yr", "ok", ""] for n in names]}


SHEETS = [sheet("Team Vee", VEE[1:]), sheet("Team EJ", EJ[1:])]
CAPTAINS = {"Team Vee": VEE[0], "Team EJ": EJ[0]}
# Last season the three traded players were on Team EJ.
LAST = [{"id": 301, "date": "Dec 1", "sides": [
    {"team": "Team EJ", "name": "EJ crew", "pts": 50, "players": players([EJ[0], *VEE[2:]])},
    {"team": "Team Vee", "name": "Vee crew", "pts": 40, "players": players([VEE[0], VEE[1], "IvFlight"])}]}]


def test_a_traded_trio_counts_for_the_team_holding_their_contracts():
    assert resolve_team("Team Vee", players(VEE), KNOWN, LAST) == "Team EJ"  # box scores alone get it wrong
    games = LAST + roster_games(SHEETS, CAPTAINS)
    assert resolve_team("Team Vee", players(VEE), KNOWN, games) == "Team Vee"
    assert resolve_team("Team LILVEEJR", players(VEE), KNOWN, games) == "Team Vee"


def test_released_players_do_not_count_as_roster():
    gone = {"team": "Team EJ", "rows": [["Released", n, "Released", None, "ok", ""] for n in VEE]}
    assert all(p["p"] not in VEE for g in roster_games([gone], {}) for s in g["sides"] for p in s["players"])


def test_first_game_is_queued_under_the_current_team():
    league = League()
    league.raw = {"current_season": "3", "recording_season": "4", "aliases": {},
                  "seasons": {"3": {"games": LAST, "standings": [], "players": []},
                              "4": {"games": [], "standings": [], "players": []}}}
    league.loaded_at = float("inf")
    chan = T.Chan()
    ag = Agent(T.Client(chan), league)
    ag.state = MemoryState()
    ag.moves_store = SimpleNamespace(get=lambda **k: asyncio.sleep(0, {"CONTRACTS4": SHEETS, "CAPT3": CAPTAINS}))
    turn = Turn(queued=[{"date": "Dec 21", "sides": [{"team": "Team Vee", "pts": 10, "players": players(VEE)},
                                                     {"team": "Team EJ", "pts": 12, "players": players(EJ)}]}])
    asyncio.run(ag.flush_batch(T.Msg(chan, "box"), turn))
    change = next(iter(ag.pending.values()))
    assert [s["team"] for s in change["args"]["games"][0]["sides"]] == ["Team Vee", "Team EJ"]
    assert ag._raw_for_new_games()["current_season"] == "4"  # season records start from zero


def test_last_seasons_open_approval_cannot_publish_into_the_new_season():
    old = [{"date": "Dec 2", "sides": copy.deepcopy(LAST[0]["sides"])}]
    keep, skipped = dedupe_games(old, [], KNOWN, LAST)
    assert not keep and "earlier season" in skipped[0]
    rematch = copy.deepcopy(old)
    rematch[0]["sides"][0]["players"] = players(EJ)  # same score, different lineup: a new game
    assert len(dedupe_games(rematch, [], KNOWN, LAST)[0]) == 1


def test_scout_and_rosters_survive_the_first_season_4_game():
    league = League()
    league.load()
    game = {"id": 401, "sides": []}
    line = dict(league.season("3")["players"][0])
    league.raw["seasons"]["4"] = {"games": [game], "players": [line], "standings": []}
    league.raw.update(current_season="4", contracts_s4=SHEETS)
    league.season("3")["captains"] = CAPTAINS
    league._overlay()
    assert league.season("4")["rosters"]["Team Vee"] == VEE
    assert scout_report(league, "Team Vee")
    assert league.current_team("DeRay") == "Team EJ"


def test_a_move_leaves_other_contracts_alone_and_updates_the_bots_answers(monkeypatch):
    with LocalPostgres() as db:
        L.apply_schema(db.uri)
        with psycopg.connect(db.uri, autocommit=True) as conn:
            conn.execute("UPDATE pact_private.contracts SET unresolved_flags = '{pending_resign,unverified_identity}', "
                         "no_trade = NULL WHERE player_id = 'p-demo'")
        L.enable_db(monkeypatch, db.uri)
        ag, chan = L.make_agent(db.uri)
        league = League()
        league.raw = ag.league.raw
        ag.league.use_sheet = league.use_sheet
        _, mid = L.post_sign(ag, chan, [L.SIGN_DEMO])
        asyncio.run(T.react(ag, mid, "✅"))
        with psycopg.connect(db.uri) as conn:
            assert conn.execute("SELECT unresolved_flags, no_trade FROM pact_private.contracts WHERE player_id = 'p-demo'"
                                ).fetchone() == (["pending_resign", "unverified_identity"], None)
        demo = next(t for t in league.raw["contracts_s4"] if t["team"] == "Team Demo")
        assert "FreeOne" in [r[1] for r in demo["rows"]]
        assert "FreeOne" not in [r[1] for r in league.raw["free_agents"]]
        assert "FreeOne" in str(asyncio.run(DB.load_sheet(db.uri))["CONTRACTS4"])


@pytest.mark.parametrize("password", ["[ab% synthetic-secret]", "ab% synthetic-secret%5D", "[synthetic-secret]"])
def test_a_malformed_database_address_never_logs_the_password(monkeypatch, caplog, password):
    monkeypatch.setenv("PACT_DATABASE_MOVES", "1")
    monkeypatch.setenv("PACT_LEAGUE_DATABASE_URL", f"postgresql://postgres:{password}@127.0.0.1:5432/postgres")
    ag, _ = L.make_agent("")
    asyncio.run(DB.refresh_agent_sheet(ag))
    assert "address is malformed" in caplog.text
    assert "synthetic-secret" not in caplog.text
