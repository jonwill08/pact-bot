"""Season 4 slash-command helpers, using the bundled league file."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pactbot.commands import (  # noqa: E402
    award_race,
    career_leaders,
    compare_embed,
    contract_value,
    receipt_text,
    rivalry_text,
    scout_report,
    simulate_trade,
)
from pactbot.data import League  # noqa: E402

league = League()
league.load()


def test_compare_and_receipts_use_last_season_with_games():
    embed = compare_embed(league, "omgimsobricked", "IICertifiedII", "https://example.com")
    assert "Season 3" in (embed.description or "")
    line = league.player_line("omgimsobricked", "3")
    assert "matches" in receipt_text(league, "omgimsobricked", "pts", line["pts"])
    assert "not" in receipt_text(league, "omgimsobricked", "pts", line["pts"] + 5)


def test_scout_rivalry_legacy_and_awards():
    report = scout_report(league, "Team EJ")
    assert report and "pts" in report["text"]
    assert "opposite sides" in rivalry_text(league, "omgimsobricked", "IICertifiedII") or "not appeared" in rivalry_text(league, "omgimsobricked", "IICertifiedII")
    leaders = career_leaders(league, "pts", n=3)
    assert len(leaders) == 3 and leaders[0][1] >= leaders[1][1]
    assert "Game Score" in award_race(league) or "awards" in award_race(league).lower()


def test_trade_and_value_read_posted_sheets():
    sheet = league.raw["contracts"][0]
    team = sheet["team"]
    player = next(row[1] for row in sheet["rows"] if row[1])
    other = league.raw["contracts"][1]
    other_player = next(row[1] for row in other["rows"] if row[1])
    text = simulate_trade(league, team, player, other["team"], other_player)
    assert text
    assert "Season 3" in contract_value(league, "omgimsobricked") or "contract" in contract_value(league, "omgimsobricked").lower()
    missing = simulate_trade(league, team, "nobody-here-xyz", other["team"], other_player)
    assert "not on" in missing
