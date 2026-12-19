"""Registered slash commands and empty-state copy."""
import re
from pathlib import Path

from pactbot.commands import stats_embed
from pactbot.data import League
from tests.test_season4 import league, raw_s4

ROOT = Path(__file__).resolve().parents[1]


def command_names(path: Path) -> list[str]:
    return re.findall(r'@tree\.command\(name="([^"]+)"', path.read_text())


def test_core_slash_commands_are_registered():
    names = command_names(ROOT / "pactbot/commands.py")
    required = {
        "stats", "standings", "leaders", "boxscore", "awards", "roster", "site",
        "me", "compare", "scout", "trade", "value", "rivalry", "receipts",
        "legacy", "mvp", "powerrankings", "stock", "outlook", "gmrankings", "frontoffice",
    }
    assert required <= set(names), sorted(required - set(names))


def test_editorial_commands_exist_but_are_admin_generate_only():
    names = command_names(ROOT / "pactbot/editorial_commands.py")
    assert "editorial-generate" in names
    src = (ROOT / "pactbot/editorial_commands.py").read_text()
    assert "League admins only" in src


def test_stats_embed_empty_player_without_box_scores():
    lg = league(raw_s4())
    embed = stats_embed(lg, "NobodyHere", "4", "https://example.com")
    assert any(f.name == "No stats yet" or "hasn't appeared" in (f.value or "") for f in embed.fields)


def test_bundled_league_current_season_matches_site_convention():
    bundled = League()
    bundled.load()
    # Site CURRENT stays on the last season with games. The bundled file is Season 3 until S4 games exist.
    assert bundled.current in {"3", "4"}
    if not bundled.games("4"):
        assert bundled.current == "3"



def test_awards_callback_respects_explicit_season_and_handles_pending_awards():
    import asyncio
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    import discord
    from discord import app_commands
    from pactbot.commands import setup

    lg = league(raw_s4())
    lg.maybe_refresh = lambda: None
    lg.raw["seasons"]["3"]["awards"] = [{"award": "MVP", "players": ["Sam"]}]
    client = discord.Client(intents=discord.Intents.none())
    tree = app_commands.CommandTree(client)
    guild = discord.Object(id=123)
    setup(tree, lg, guild, "")
    command = tree.get_command("awards", guild=guild)
    inter = SimpleNamespace(response=SimpleNamespace(send_message=AsyncMock()))
    asyncio.run(command.callback(inter, "4"))
    embed = inter.response.send_message.call_args.kwargs["embed"]
    assert embed.title == "Season 4 awards"
    assert not embed.fields
    assert "No posted awards" in embed.description
    lg.raw["seasons"]["4"]["awards"] = [{"award": "MVP", "players": []}]
    asyncio.run(command.callback(inter, "4"))
    assert inter.response.send_message.call_args.kwargs["embed"].fields[0].value == "Not awarded yet"
