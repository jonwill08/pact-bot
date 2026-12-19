"""Graphics engine and announcement policy. Offline; no Discord post."""

from __future__ import annotations

import io

from pactbot.graphics.announce import announcement_key, is_backfill, record_sent, should_announce
from pactbot.graphics.payloads import game_payload, tx_payload
from pactbot.graphics.templates import SIZES, render_png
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


def test_png_sizes():
    payload = game_payload(game(), season="3", games_logged=56, championship=True)
    from PIL import Image
    for size, dim in SIZES.items():
        im = Image.open(io.BytesIO(render_png(payload, size)))
        assert im.size == dim


def test_missing_logo_and_optional_stats():
    g = game()
    g["sides"][1]["team"] = "Team Phantom"
    g["sides"][1]["players"] = [{"p": "Quiet", "pts": 4, "reb": 1, "ast": 0, "to": 1, "fg": "2/9", "ft": "0/0"}]
    render_png(game_payload(g, season="3", games_logged=3), "preview")


def test_long_tag_and_blowout():
    g = game()
    g["sides"][0]["players"][0]["p"] = "XxThisGamertagIsWayTooLongForOneLine12345Xx"
    g["sides"][0]["pts"] = 150
    g["sides"][1]["pts"] = 8
    render_png(game_payload(g, season="3", games_logged=8), "poster")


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
