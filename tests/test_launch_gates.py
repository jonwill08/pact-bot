"""Season 4 launch gates: automation stays off; first game is disposable; live GM rankings stay paused."""
import asyncio
import inspect
import os
from pathlib import Path

from pactbot import editorial
from pactbot.data import League
from pactbot.front_office import LIVE_PAUSED, build_board
from pactbot.graphics.announce import GRAPHICS_ANNOUNCE_DEFAULT, should_announce
from pactbot.league_import import production_import_opened
from pactbot.league_moves_db import database_moves_enabled, production_league_writes_opened

from tests.test_season4 import make_apply, new_game, raw_s4


def test_editorial_auto_flags_default_off(monkeypatch):
    monkeypatch.delenv("EDITORIAL_AUTO_GENERATE", raising=False)
    monkeypatch.delenv("EDITORIAL_AUTO_PUBLISH", raising=False)
    assert editorial.auto_generate_enabled() is False
    assert editorial.auto_publish_enabled() is False


def test_graphics_announce_defaults_off():
    assert GRAPHICS_ANNOUNCE_DEFAULT == "0"
    assert should_announce({"kind": "add_game"}, committed=True, key="k", env={}) is False


def test_public_chat_defaults_closed(monkeypatch):
    monkeypatch.delenv("CHAT_OPEN", raising=False)
    open_chat = os.environ.get("CHAT_OPEN", "0").strip().lower() in ("1", "true", "yes", "on")
    assert open_chat is False
    from pactbot.ask import Asker
    body = inspect.getsource(Asker.handle)
    assert "if not admin" in body
    assert "_refuse" in body
    assert "open_chat" not in body


def test_digest_and_flags_in_example_stay_off():
    example = (Path(__file__).resolve().parents[1] / ".env.example").read_text()
    assert "CHAT_OPEN=0" in example
    assert "DIGEST_CHANNEL_ID=" in example
    assert "# EDITORIAL_AUTO_GENERATE=0" in example or "EDITORIAL_AUTO_GENERATE=0" in example
    assert "# EDITORIAL_AUTO_PUBLISH=0" in example or "EDITORIAL_AUTO_PUBLISH=0" in example
    assert "# GRAPHICS_ANNOUNCE=0" in example or "GRAPHICS_ANNOUNCE=0" in example
    assert "PACT_DATABASE_MOVES=0" in example


def test_production_writers_stay_closed_without_explicit_flags(monkeypatch):
    monkeypatch.delenv("PACT_ALLOW_PRODUCTION_IMPORT", raising=False)
    monkeypatch.delenv("PACT_ALLOW_PRODUCTION_LEAGUE_WRITES", raising=False)
    monkeypatch.delenv("PACT_DATABASE_MOVES", raising=False)
    assert production_import_opened() is False
    assert production_league_writes_opened() is False
    assert database_moves_enabled() is False


def test_live_gm_rankings_pause_when_database_moves_on(monkeypatch):
    monkeypatch.setenv("PACT_DATABASE_MOVES", "1")
    league = League()
    league.raw = {"current_season": "4", "seasons": {"4": {}}, "front_office": {"version": 1, "boards": {}}}
    board = build_board(league, "4")
    assert board["unavailable"] is True
    assert LIVE_PAUSED in board["reason"]


def test_first_season_4_game_writes_only_the_in_memory_approval_target():
    ag = make_apply([], raw_s4(), {"s4": {"playoff_ids": [], "crews": {}}})
    res = asyncio.run(ag.apply({"kind": "add_game", "args": new_game()}, "admin"))
    assert res.committed
    assert ag.puts[0][0] == "games_s4.json"
    assert [g["id"] for g in ag.puts[0][1]] == [401]
    assert len(ag.puts) == 1
