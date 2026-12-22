"""Graphics engine and announcement policy. Offline; no Discord post."""

from __future__ import annotations

import io

from pactbot.graphics.announce import announcement_key, is_backfill, record_sent, should_announce
from pactbot.graphics.payloads import game_payload, tx_payload
from pactbot.graphics import brand
from pactbot.graphics.templates import render, render_png, trade_sides
from pactbot.graphics_post import game_key, try_png, tx_key


def box(name="Star", pts=30, reb=10, ast=8, **kw):
    row = {"p": name, "pts": pts, "reb": reb, "ast": ast, "stl": 1, "blk": 1, "to": 2, "fg": "12/20", "ft": "4/4"}
    row.update(kw)
    return row


def game():
    return {
        "id": 31,
        "label": "Finals G2",
        "playoff": True,
        "sides": [
            {"team": "Team Algorithm", "pts": 72, "players": [box("JohnnyNoHands")]},
            {"team": "Team Cut", "pts": 61, "players": [box("Ace", 22)]},
        ],
    }


def test_png_size():
    from PIL import Image
    im = Image.open(io.BytesIO(render_png(game_payload(game(), season="3", games_logged=56, championship=True))))
    assert im.size == brand.SIZE == (1080, 1350)


def test_missing_logo_and_optional_stats():
    g = game()
    g["sides"][1]["team"] = "Team Phantom"
    g["sides"][1]["players"] = [{"p": "Quiet", "pts": 4, "reb": 1, "ast": 0, "to": 1, "fg": "2/9", "ft": "0/0"}]
    render_png(game_payload(g, season="3", games_logged=3))


def test_long_tag_and_blowout():
    g = game()
    g["sides"][0]["players"][0]["p"] = "XxThisGamertagIsWayTooLongForOneLine12345Xx"
    g["sides"][0]["pts"] = 150
    g["sides"][1]["pts"] = 8
    render_png(game_payload(g, season="3", games_logged=8))


def test_try_png_swallows_bad_payload():
    assert try_png({"kind": "game", "sides": []}) is None
    assert try_png(game_payload(game(), season="3", games_logged=1))[:8] == b"\x89PNG\r\n\x1a\n"


def test_announce_off_by_default_skips_backfill_and_dupes():
    key = game_key("3", game())
    assert should_announce({"kind": "add_game"}, committed=True, key=key, env={}) is False
    env = {"GRAPHICS_ANNOUNCE": "1"}
    assert should_announce({"args": {"header": "Backfill"}}, committed=True, key=key, env=env) is False
    assert is_backfill({"source": "historical"})
    state = record_sent({}, key)
    assert should_announce({"kind": "add_game"}, committed=True, key=key, state=state, env=env) is False
    assert should_announce({"kind": "add_game"}, committed=True, key=key, state={}, env=env) is True
    assert tx_key({"type": "Signed", "team": "Team Cut", "who": ["A"], "d": "Dec 17"}) == announcement_key("tx", "Signed", "Team Cut", "a", "Dec 17")


def test_transaction_payload_omits_invented_years():
    p = tx_payload({"type": "Trade", "team": "Team Mace", "who": ["A", "B"], "note": "Mace sends A to Team Vee for B."}, season="4")
    assert p["deal"] == ""
    signed = tx_payload({"type": "Signed", "team": "Team Cut", "who": ["CashoutAC"], "note": "2 years + a player option"}, season="4")
    assert signed["deal"] == "" and "2 years" in signed["note"]


def test_preview_cannot_invent_signing_or_championship():
    import pytest
    from pactbot.data import League
    from pactbot.graphic_commands import payload_for_preview,select_move
    from pactbot.graphics_post import payload_for_game
    l=League()
    l.raw={"seasons":{"4":{"games":[game()]}}, "current_season":"4"}
    assert payload_for_game(game(),"4",1)["kind"] == "game"
    with pytest.raises(ValueError):
        payload_for_preview(l,"championship","4")
    with pytest.raises(ValueError):
        payload_for_preview(l,"signing","4","Ace")
    row={"type":"Signed","who":["Ace"],"team":"Team Cut","id":"confirmed"}
    assert select_move([row],"signing","Ace")==row
    with pytest.raises(ValueError):
        select_move([row,dict(row,id="two")],"signing","Ace")
    with pytest.raises(ValueError):
        payload_for_preview(l,"game","4","unrecognized")


def test_state_failure_prevents_auto_graphic(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from pactbot.graphics_post import maybe_file
    monkeypatch.setenv("GRAPHICS_ANNOUNCE","1")
    class Agent:
        async def get_state(self,path):
            return {}
        async def put_state(self,*args):
            return False
    assert asyncio.run(maybe_file(Agent(),{"kind":"add_game"},SimpleNamespace(committed=True),game_payload(game(),season="3"),"test")) is None


def test_every_kind_of_post_renders_full_size():
    payloads = [
        {"kind": "stock", "season_label": "Season 3", "games_logged": 50,
         "up": [{"kind": "team", "name": "Team Cut", "delta": 24,
                 "note": "Point differential moved 1.3 → 25.3", "sample": "3 vs prior 3"}] * 6,
         "down": [{"kind": "player", "name": "VeryLongGamertag0123456789", "delta": -7.4,
                   "note": "Game Score slid 15.1 → 7.7"}] * 6},
        {"kind": "fraud", "season_label": "Season 3", "games_logged": 50,
         "rows": ["Star: Star averages 16.3 points on Team Tre across 10 games. · Across teams, when Star is in the logged box, their teams are 3–7. · True shooting 59.1 percent."] * 3},
        {"kind": "power", "season_label": "Season 3", "games_logged": 50,
         "rows": [{"team": "Team Cut", "rank": i, "record": "7–7"} for i in range(1, 9)]},
        tx_payload({"type": "Trade", "team": "Team Cut", "who": ["A", "B"], "note": "Recorded trade."}, season="4"),
    ]
    for payload in payloads:
        assert render(payload).img.size == brand.SIZE


def test_posts_wear_the_winning_teams_colors():
    winner = render(game_payload(game(), season="3")).theme
    assert winner == brand.theme("Team Algorithm") != brand.theme("Team Cut")
    for team in ("Team Algorithm", "Team Ahmad", "Team Cut", "Team Vee", "Team EJ", "Team Tone"):
        assert brand.logo_path(team), team
    assert brand.logo_path("Team Mace") is None and brand.theme("Team Mace").main == brand.LEAGUE.main


def test_trade_places_players_only_when_it_is_sure():
    trade = {"type": "Trade", "team": "Team EJ", "teams": ["Team EJ", "Team Vee"], "who": ["IvFlight", "Black00woTTV", "HimSnacksTTV"],
             "note": "EJ sends Black00woTTV and HimSnacksTTV (Snacks) to Team Vee for IvFlight (Flight). Shown in both updates."}
    assert trade_sides(tx_payload(trade, season="4")) == [("Team EJ", ["IvFlight"]), ("Team Vee", ["Black00woTTV", "HimSnacksTTV"])]
    vague = {**trade, "note": "EJ and Vee swap players."}
    assert trade_sides(tx_payload(vague, season="4")) is None
    render_png(tx_payload(vague, season="4"))
    pieces = [{"player": n, "from": "Team EJ", "to": "Team Vee"} for n in trade["who"][1:]] + [
        {"player": "IvFlight", "from": "Team Vee", "to": "Team EJ"}]
    assert trade_sides(tx_payload({**vague, "pieces": pieces}, season="4"))[0] == ("Team EJ", ["IvFlight"])


def test_team_vee_uses_its_own_logo():
    from pactbot.graphics import brand
    path = brand.logo_path("Team Vee")
    assert path is not None and path.name == "vee-astronaut-logo.png"
    assert brand.theme("Team Vee").accent == (255, 197, 61)
