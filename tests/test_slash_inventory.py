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
