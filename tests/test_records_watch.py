"""records_watch: the Q&A tool for records, near misses, and season chases."""
import datetime as dt
import re

from pactbot.reach import digest_lines, records_watch

TODAY = dt.date(2026, 12, 9)


def box(name, pts=0, reb=0, ast=0, stl=0, blk=0):
    return {"p": name, "pts": pts, "reb": reb, "ast": ast, "stl": stl, "blk": blk, "to": 0, "fg": "1/2", "ft": "0/0"}


def g(i, date, home, h, away, a, label=None):
    return {"id": i, "full": True, "date": date, "label": label or f"Game {i}",
            "sides": [{"team": home, "pts": 50, "players": h}, {"team": away, "pts": 40, "players": a}]}


def league(past, current, rosters=None):
    return {"current_season": "3", "hidden": {}, "seasons": {
        "1": {"games": past, "standings": [{"team": f"Team {n}"} for n in range(8)], "rosters": {}},
        "3": {"games": current, "standings": [{"team": f"Team {n}"} for n in range(8)],
              "rosters": rosters or {"Team 2": ["Sal"], "Team 4": ["Ace", "Old", "Far"]}},
    }}


def sample():
    # Bea: 20-point games, season total 100. Sid: the assists record at 24 in one game, and 40 assists on the season.
    past = [g(1, "Nov 1", "Team 0", [box("Bea", pts=20)], "Team 1", [box("Sid", ast=24)], label="Game 1")]
    past += [g(i, "Nov 2", "Team 0", [box("Bea", pts=20)], "Team 1", [box("Sid", ast=4)]) for i in range(2, 6)]
    # Sal is 16 steals short of Bea's 12? Bea has 12 steals. Make the steal record 20 from Bea... Bea only has 12.
    # Sid has 8. Steal record is 12. Sal has 7+7=14 which would BE the record.
    # Keep Bea at 20 steals by putting them on the first game only... already stl=12.
    # Set steal record via an extra S1 game.
    past.append(g(6, "Nov 3", "Team 0", [box("Bea", stl=20)], "Team 1", [box("Zed")], label="Game 6"))
    current = [
        g(10, "Dec 1", "Team 2", [box("Sal", stl=7)], "Team 3", [box("Zed")], label="Game 10"),
        g(11, "Dec 2", "Team 2", [box("Sal", stl=7)], "Team 3", [box("Zed")], label="Game 11"),
        g(12, "Dec 8", "Team 4", [box("Ace", pts=18, ast=22)], "Team 5", [box("Zed")], label="Game 12"),
        g(13, "Nov 1", "Team 4", [box("Old", pts=19)], "Team 5", [box("Zed")], label="Game 13"),
    ]
    return league(past, current)


def test_records_list_holders_and_the_assists_record():
    text = records_watch(sample(), TODAY, kind="single_game", stat="ast")
    block = text.split("Single-game records", 1)[1].split("Single-game", 1)[0]
    assert "assists: 24, Sid in S1" in block
    assert "rebounds:" not in block and "steals:" not in block


def test_recent_near_miss_includes_game_and_date_and_drops_stale_and_far():
    text = records_watch(sample(), TODAY, kind="single_game", days=21)
    assert "Ace: 18 points, 2 points short of 20 (Bea in S1). Game 12, Dec 8." in text
    assert "Ace: 22 assists, 2 assists short of 24 (Sid in S1). Game 12, Dec 8." in text
    # 19 is only 1 off, but Nov 1 is outside 21 days from Dec 9.
    assert "Old" not in text
    # A 3-point miss is outside the 1–2 line.
    far = sample()
    far["seasons"]["3"]["games"].append(
        g(14, "Dec 8", "Team 4", [box("Far", pts=17)], "Team 5", [box("Zed")], label="Game 14"))
    assert "Far" not in records_watch(far, TODAY, kind="single_game", days=21)
    widened = records_watch(far, TODAY, kind="single_game", days=21, closest=5)
    assert "Far: 17 points, 3 points short of 20" in widened


def test_season_chase_shows_pace_games_left_and_reachability():
    text = records_watch(sample(), TODAY, kind="season", stat="stl")
    assert "steals: 20, Bea in S1" in text
    # Sal has 14. Gap 6 is inside 15. Two games, pace 7, team has games left.
    assert "Sal: 14 steals, needs 6 more for 20 (Bea in S1)." in text
    assert "7.0/g" in text
    assert "reachable at that pace" in text
    # 16 short is outside 15 unless closest is set.
    raw = sample()
    # 13 games played, 1 left, 4 steals in 2 games: 16 short does not fit in one game at a 2.0 pace.
    raw["seasons"]["3"]["games"] = [
        g(10, "Dec 1", "Team 2", [box("Sal", stl=2)], "Team 3", [box("Zed")]),
        g(11, "Dec 2", "Team 2", [box("Sal", stl=2)], "Team 3", [box("Zed")]),
    ] + [g(30 + i, "Dec 3", "Team 2", [box("Zed")], "Team 3", [box("Zed")]) for i in range(11)]
    chased = records_watch(raw, TODAY, kind="season", stat="stl")
    assert "Sal" not in chased.split("Season chases", 1)[1]
    top = records_watch(raw, TODAY, kind="season", stat="stl", closest=1)
    assert "Sal: 4 steals, needs 16 more for 20" in top
    assert "not reachable at that pace" in top


def test_named_player_is_shown_outside_the_gap_and_days_cap_at_60():
    text = records_watch(sample(), TODAY, player="Ace", kind="both")
    assert "Ace: 18 points, needs" in text or "Ace: 18 points" in text
    # Season points: Bea has 20*5 = 100, Ace has 18, gap 82, over 50, still listed because he was named.
    assert "needs 82 more for 100" in text
    stale = records_watch(sample(), TODAY, kind="single_game", days=90)
    assert "capped at 60" in stale


def test_hidden_player_and_unknown_stat():
    raw = sample()
    raw["hidden"] = {"Ace": "NOPE"}
    text = records_watch(raw, TODAY, kind="single_game")
    assert "Ace" not in text
    assert records_watch(sample(), TODAY, stat="turnovers").startswith("Unknown stat")


def test_digest_and_records_watch_agree_on_the_record_and_the_gap():
    """Both paths read _book(): regular season only, every season, graded-out lines skipped.
    The digest caps the list. The tool lists everyone inside the gap. The record and the
    gap for anyone the digest names have to match the tool.
    """
    raw = sample()
    digest = "\n".join(digest_lines(raw, TODAY))
    watch = records_watch(raw, TODAY, kind="both", days=21)
    season_hits = list(re.finditer(
        r"(\w+) needs \*\*(\d+)\*\* more (\w+) for the single-season record \((\d+), ([^)]+)\)", digest))
    game_hits = list(re.finditer(
        r"(\w+) is \*\*(\d+)\*\* (\w+) off the single-game record \((\d+), ([^)]+)\)", digest))
    assert season_hits and game_hits
    for m in season_hits:
        name, gap, stat, rec, holder = m.groups()
        assert f"{stat}: {rec}, {holder}" in watch
        assert f"{name}: " in watch and f"needs {gap} more for {rec} ({holder})" in watch
    for m in game_hits:
        name, gap, unit, rec, holder = m.groups()
        assert f"{name}: " in watch and f"{gap} {unit} short of {rec} ({holder})" in watch


def test_agent_prompt_points_at_the_tool():
    from pactbot.agent import PROMPT, Agent
    assert "records_watch" in PROMPT
    names = [t["name"] for t in Agent.TOOLS]
    assert "records_watch" in names
    schema = next(t for t in Agent.TOOLS if t["name"] == "records_watch")["input_schema"]["properties"]
    assert set(schema) >= {"kind", "days", "player", "stat", "closest"}
