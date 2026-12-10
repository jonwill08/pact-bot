"""Streak alerts: pure logic on synthetic leagues."""
import pytest

from pactbot.streaks import (STREAK_TYPES, all_time_streaks, current_streaks, game_score, streak_alerts,
                             streak_events)

_id = [0]


def pl(name, pts=9, reb=2, ast=2, stl=0, blk=0, note=None, **kw):
    d = {"p": name, "pts": pts, "reb": reb, "ast": ast, "stl": stl, "blk": blk, "to": 5, "fg": "3/12", "tp": "0/1", "ft": "0/0"}
    d.update(kw)
    if note:
        d["note"] = note
    return d


def gm(a, pa, b, pb, ap=(), bp=(), full=True, playoff=False):
    _id[0] += 1
    return {"id": _id[0], "full": full, "date": "x", "playoff": playoff,
            "sides": [{"team": a, "pts": pa, "players": list(ap)}, {"team": b, "pts": pb, "players": list(bp)}]}


def league(cur, past=None, hidden=None, current="3"):
    seasons = {str(k): {"games": v} for k, v in (past or {}).items()}
    seasons[current] = {"games": cur}
    return {"current_season": current, "hidden": hidden or {}, "seasons": seasons}


def solo(name, n, **kw):
    """n games where `name` (Team A) plays with the given line; Team A and B alternate winners so team streaks stay quiet."""
    return [gm("Team A", 50 if i % 2 else 40, "Team B", 45, [pl(name, **kw)]) for i in range(n)]


def ev(raw, new, base=None):
    return streak_events(raw, new, base)


CASES = {  # type -> (line that holds, line that breaks)
    "pts15": (dict(pts=15), dict(pts=14)),
    "dd": (dict(pts=10, reb=10), dict(pts=10, reb=9)),
    "ast10": (dict(pts=9, ast=10), dict(pts=9, ast=9)),
    "reb10": (dict(pts=9, reb=10), dict(pts=9, reb=9)),
    "gs15": (dict(pts=20, fg="8/10", ft="0/0", to=0), dict(pts=9, fg="3/12")),
    "low8": (dict(pts=7), dict(pts=8)),
}


@pytest.mark.parametrize("typ", list(CASES))
def test_every_type_milestone_and_end(typ):
    hold, brk = CASES[typ]
    t = next(t for t in STREAK_TYPES if t.key == typ)
    m = t.marks[0]
    # milestone at the first mark (use a long old streak elsewhere so it isn't a record)
    other = [gm("Team C", 50, "Team D", 40, [pl("Old", **hold)] * 1) for _ in range(m + 3)] + [gm("Team C", 40, "Team D", 50, [pl("Old", **brk)])]
    raw = league(other + solo("Zed", m - 1, **hold))
    got = [e for e in ev(raw, solo("Zed", 1, **hold)) if e.type == typ and e.who == "Zed"]
    assert [(e.kind, e.length) for e in got] == [("milestone", m)]
    # end at end_min
    raw = league(solo("Zed", t.end_min, **hold))
    got = [e for e in ev(raw, solo("Zed", 1, **brk)) if e.type == typ and e.who == "Zed" and e.kind == "end"]
    assert len(got) == 1 and got[0].length == t.end_min
    raw = league(solo("Zed", t.end_min - 1, **hold))
    assert not [e for e in ev(raw, solo("Zed", 1, **brk)) if e.type == typ and e.kind == "end"]


def test_game_score_missing_attempts():
    p = pl("x", pts=10, reb=0, ast=0, to=0, fg="4/?", ft="2/?")
    assert game_score(p) == pytest.approx(10 + 0.4 * 4)  # FGA 0, FTA = FTM
    assert game_score(pl("y", pts=0, reb=0, ast=0, to=0, fg="0/10", ft="0/4")) == pytest.approx(-7 - 1.6)


def test_two_game_streak_is_quiet():
    raw = league(solo("Zed", 1, pts=20))
    assert streak_alerts(raw, solo("Zed", 1, pts=20)) == ""


def test_nothing_notable_returns_empty():
    assert streak_alerts(league([]), [gm("Team A", 50, "Team B", 40, [pl("a")], [pl("b")])]) == ""
    assert streak_alerts(league([]), []) == ""


def old_record(typ_line, n, who="Old", season="1"):
    return {season: [gm("Team X", 50 if i % 2 else 40, "Team Y", 45, [pl(who, **typ_line)]) for i in range(n)]}


def test_milestone_text():
    raw = league(solo("jolo117", 4, pts=15), past=old_record(dict(pts=15), 9))
    out = streak_alerts(raw, solo("jolo117", 1, pts=15))
    assert out == "**Streaks**\n🔥 jolo117 has 5 straight 15+ point games"


def test_record_tie_vs_break_across_seasons():
    past = old_record(dict(pts=15), 5, "Old", "1")
    tie = ev(league(solo("Zed", 4, pts=15), past=past), solo("Zed", 1, pts=15))
    rec = [e for e in tie if e.type == "pts15"]
    assert [(e.kind, e.tie, e.record, e.holder, e.holder_season) for e in rec] == [("record", True, 5, "Old", "1")]
    text = streak_alerts(league(solo("Zed", 4, pts=15), past=past), solo("Zed", 1, pts=15))
    assert "tying the record of 5 (Old, S1)" in text and "5 straight 15+ point games" in text
    # one more game: a new record, one line (record replaces the milestone)
    text = streak_alerts(league(solo("Zed", 5, pts=15), past=past), solo("Zed", 1, pts=15))
    assert "a new record, passing 5 (Old, S1)" in text and text.count("Zed") == 1
    # a streak below the record gets a plain milestone, not a record line
    assert [e.kind for e in ev(league(solo("Zed", 2, pts=15), past=past), solo("Zed", 1, pts=15))] == ["milestone"]


def test_record_needs_first_mark():
    # record of 2 held by someone; a 2-game streak ties it but is below the first mark (3)
    past = old_record(dict(pts=15), 2)
    assert ev(league(solo("Zed", 1, pts=15), past=past), solo("Zed", 1, pts=15)) == []


def test_record_is_one_line_per_streak_and_own_record_extensions_stay_quiet():
    past = old_record(dict(pts=15), 3)
    raw = league(solo("Zed", 3, pts=15), past=past)
    # Zed takes the record at 4 (Old's), says so again at the mark 5, and 6 is his own record with no mark: quiet.
    events = ev(raw, solo("Zed", 3, pts=15))
    assert len(events) == 1 and events[0].kind == "record" and events[0].length == 5
    # Already holding the record at 6: the 7th game is not a mark, so nothing is posted.
    raw = league(solo("Zed", 6, pts=15), past=past)
    assert streak_alerts(raw, solo("Zed", 1, pts=15)) == ""
    # 8 is a mark: record line again.
    raw = league(solo("Zed", 7, pts=15), past=past)
    assert "8 straight 15+ point games, a new record, passing 7" in streak_alerts(raw, solo("Zed", 1, pts=15))


def test_team_win_streak_and_end_with_opponent():
    old = {"2": [gm("Team Old", 50, "Team Y", 40) for _ in range(12)]}  # league record of 12 wins
    cur = [gm("Team EJ", 50, f"Team {c}", 40) for c in "PQRSTU"]
    assert streak_alerts(league(cur[:3], past=old), [gm("Team EJ", 50, "Team Q", 40)]) == "**Streaks**\n🔥 Team EJ has won 4 straight"
    snapped = streak_alerts(league(cur, past=old), [gm("Team EJ", 40, "Team Tre", 41)])
    assert snapped == "**Streaks**\n🛑 Team EJ's 6-game win streak is over, snapped by Team Tre"


def test_tie_breaks_win_and_loss():
    raw = league([gm("Team EJ", 50, f"Team {c}", 40) for c in "PQRST"])
    text = streak_alerts(raw, [gm("Team EJ", 40, "Team Tre", 40)])
    assert "5-game win streak is over, ended in a tie with Team Tre" in text


def test_cold_team_streak_and_record_tie():
    past = {"2": [gm("Team Mace", 10, "Team Y", 40) for _ in range(10)]}
    raw = league([gm("Team Mace", 10, f"Team {c}", 40) for c in "PQRSTUVWX"], past=past)
    out = streak_alerts(raw, [gm("Team Mace", 10, "Team Z", 40)])
    assert out == "**Streaks**\n🧊 Team Mace has lost 10 straight, tying the league record of 10 (Team Mace, S2)"
    # losing streak ended
    ended = streak_alerts(raw, [gm("Team Mace", 50, "Team Z", 40)])
    assert "🛑 Team Mace's 9-game losing streak is over, ended with a win over Team Z" in ended


def test_cold_player_streak_and_breakout():
    raw = league(solo("Zed", 5, pts=2), past=old_record(dict(pts=2), 9, "Old"))
    assert "🧊 Zed has scored under 8 points in 6 straight games" in streak_alerts(raw, solo("Zed", 1, pts=2))
    out = streak_alerts(raw, solo("Zed", 1, pts=20))
    assert "🛑 Zed finally broke out after 5 straight games under 8 points" in out


def test_player_end_text():
    raw = league(solo("Black00woTTV", 16, ast=12), past={})
    out = streak_alerts(raw, solo("Black00woTTV", 1, ast=3))
    assert out == "**Streaks**\n🛑 Black00woTTV's 16-game run of 10+ assists is over"


def test_graded_out_skipped_for_player_not_team():
    cur = solo("Zed", 3, pts=15)
    graded = gm("Team A", 50, "Team B", 45, [pl("Zed", pts=0, note="Graded out")])
    raw = league(cur + [graded])
    # graded-out neither broke nor extended: next 15 is game 4 of the streak (milestone not a record: old holder)
    past = old_record(dict(pts=15), 9)
    raw = league(cur + [graded], past=past)
    got = ev(raw, solo("Zed", 1, pts=15))
    assert [(e.type, e.length) for e in got if e.who == "Zed"] == []  # 4 is not a mark
    got = ev(raw, solo("Zed", 2, pts=15))
    assert [(e.type, e.kind, e.length) for e in got if e.who == "Zed"] == [("pts15", "milestone", 5)]
    # team streak is unaffected: the graded game still counted as a team result
    assert [s.length for s in current_streaks(raw) if s.type in ("win",) and s.who == "Team A"] in ([1], [])


def test_player_chains_across_seasons_team_resets():
    past = {"2": [gm("Team A", 50, "Team B", 40, [pl("Zed", pts=15)]) for _ in range(3)]}
    raw = league([gm("Team A", 50, "Team B", 40, [pl("Zed", pts=15)])], past=past)
    # player streak is 4 going into the next game: it lands on 5 (cross-season); team wins = 1 -> 2 only
    got = ev(raw, [gm("Team A", 50, "Team B", 40, [pl("Zed", pts=15)])])
    assert [(e.type, e.length) for e in got if e.type == "pts15"] == [("pts15", 5)]
    assert not [e for e in got if e.type == "win"]
    streaks = {(s.type, s.who): s.length for s in current_streaks(raw)}
    assert streaks[("pts15", "Zed")] == 4 and streaks[("win", "Team A")] == 1


def test_hidden_player_never_named():
    raw = league(solo("Ghost", 4, pts=15), hidden={"ghost": "x"}, past=old_record(dict(pts=15), 9))
    assert streak_alerts(raw, solo("Ghost", 1, pts=15)) == ""
    assert streak_alerts(raw, solo("Ghost", 1, pts=1)) == ""
    assert all(s.who != "Ghost" for s in current_streaks(raw))
    # hidden record holder isn't named either
    past = old_record(dict(pts=15), 5, "Ghost")
    raw = league(solo("Zed", 4, pts=15), hidden={"Ghost": 1}, past=past)
    text = streak_alerts(raw, solo("Zed", 1, pts=15))
    assert "Ghost" not in text and "tying the record of 5" in text


def test_batch_of_several_games_in_order():
    raw = league(solo("Zed", 2, pts=15), past=old_record(dict(pts=15), 9))
    batch = solo("Zed", 3, pts=15)
    got = [e for e in ev(raw, batch) if e.who == "Zed"]
    assert [(e.kind, e.length) for e in got] == [("milestone", 5)]  # 3 and 5 reached; strongest (highest) kept
    raw = league(solo("Zed", 5, pts=15), past=old_record(dict(pts=15), 9))
    batch = solo("Zed", 1, pts=15) + solo("Zed", 1, pts=1)
    assert [(e.kind, e.length) for e in ev(raw, batch) if e.who == "Zed"] == [("end", 6)]


def test_base_games_override_stale_raw():
    stale = league(solo("Zed", 1, pts=15))
    fresh = solo("Zed", 4, pts=15)
    old = old_record(dict(pts=15), 9)
    stale["seasons"].update({"1": {"games": old["1"]}})
    assert streak_alerts(stale, solo("Zed", 1, pts=15)) == ""
    out = streak_alerts(stale, solo("Zed", 1, pts=15), base_games=fresh)
    assert "Zed has 5 straight 15+ point games" in out
    # base_games=[] wipes the current season
    assert streak_alerts(stale, solo("Zed", 1, pts=15), base_games=[]) == ""


def test_without_base_games_new_ids_dropped_from_raw():
    new = solo("Zed", 1, pts=15)
    raw = league(solo("Zed", 3, pts=15) + new, past=old_record(dict(pts=15), 9))  # raw already has the new game
    assert "Zed has 4" not in streak_alerts(raw, new)
    assert [e.length for e in ev(raw, new) if e.who == "Zed"] == []  # 4 isn't a mark: nothing, not a double count
    raw2 = league(solo("Zed", 4, pts=15) + new, past=old_record(dict(pts=15), 9))
    assert [e.length for e in ev(raw2, new) if e.who == "Zed"] == [5]


def test_dedupe_keeps_strongest_per_type_and_who():
    raw = league(solo("Zed", 2, pts=15) , past=old_record(dict(pts=15), 9))
    batch = solo("Zed", 1, pts=15) + solo("Zed", 2, pts=15)  # reaches 3 and 5
    got = [e for e in ev(raw, batch) if e.who == "Zed"]
    assert len(got) == 1 and got[0].length == 5


def test_order_records_then_ends_then_milestones_cap_and_prefix():
    past = {"1": [gm("Team X", 50, "Team Y", 40, [pl(f"Old{i}", pts=15, ast=10, reb=10) for i in range(1)]) for _ in range(3)]}
    names = ["Anna", "bob", "Cy", "Dee", "Eve", "Fay"]
    # six players each on 4-game pts15 streak; all reach 5 (milestone) and nobody holds a record (old holder has 9)
    past = old_record(dict(pts=15), 9)
    cur = [gm("Team A", 50 if i % 2 else 40, "Team B", 45, [pl(n, pts=15) for n in names]) for i in range(4)]
    raw = league(cur, past=past)
    text = streak_alerts(raw, [gm("Team A", 50, "Team B", 45, [pl(n, pts=15) for n in names])])
    lines = text.split("\n")
    assert lines[0] == "**Streaks**" and len(lines) == 5  # header + cap of 4
    assert [l.split()[1] for l in lines[1:]] == ["Anna", "bob", "Cy", "Dee"]
    assert all(l.startswith("🔥") for l in lines[1:])
    # order across kinds: record, end, milestone (old record is 4)
    past = old_record(dict(pts=15), 4, "Old")
    seq = {"Mile": [1, 1, 15, 15], "Rec": [15] * 4, "End": [15] * 4}
    base = [gm("Team A", 50 if i % 2 else 40, "Team B", 45, [pl(n, pts=v[i]) for n, v in seq.items()]) for i in range(4)]
    raw = league(base, past=past)
    new = [gm("Team A", 50, "Team B", 45, [pl("Rec", pts=15), pl("Mile", pts=15), pl("End", pts=1)])]
    got = [(e.who, e.kind) for e in ev(raw, new) if e.type == "pts15"]
    assert got == [("Rec", "record"), ("End", "end"), ("Mile", "milestone")]
    text = streak_alerts(raw, new).split("\n")
    assert text[1].startswith("🔥 Rec") and text[2].startswith("🛑 End") and text[3].startswith("🔥 Mile")


def test_under_2000_chars_pathological():
    big = "G" * 900
    names = [f"{big}{i}" for i in range(4)]
    past = old_record(dict(pts=15), 9)
    cur = [gm("Team A", 50 if i % 2 else 40, "Team B", 45, [pl(n, pts=15) for n in names]) for i in range(4)]
    text = streak_alerts(league(cur, past=past), [gm("Team A", 50, "Team B", 45, [pl(n, pts=15) for n in names])])
    assert 0 < len(text) < 2000
    assert text.startswith("**Streaks**")
    # whole lines only: every line is a complete alert
    assert all(l.endswith("15+ point games") for l in text.split("\n")[1:])
    # a single line longer than the message is cut, not dropped
    huge = "H" * 2500
    cur = solo(huge, 4, pts=15)
    text = streak_alerts(league(cur, past=past), solo(huge, 1, pts=15))
    assert 0 < len(text) <= 2000 and text.startswith("**Streaks**")


def test_playoff_and_incomplete_games():
    cur = solo("Zed", 2, pts=15) + [gm("Team A", 50, "Team B", 45, [pl("Zed", pts=1)], full=False)]
    cur += [gm("Team A", 50, "Team B", 45, [pl("Zed", pts=15)], playoff=True)]
    raw = league(cur, past=old_record(dict(pts=15), 9))
    got = ev(raw, solo("Zed", 1, pts=15))
    assert [e.length for e in got if e.who == "Zed"] == []  # 4th game of the streak: not a mark
    assert {s.length for s in current_streaks(raw) if s.who == "Zed" and s.type == "pts15"} == {3}


def test_all_time_streaks_lists_runs():
    raw = league(solo("Zed", 2, pts=15), past=old_record(dict(pts=15), 4, "Old"))
    runs = [r for r in all_time_streaks(raw) if r.type == "pts15"]
    assert [(r.who, r.length) for r in runs] == [("Old", 4), ("Zed", 2)]
