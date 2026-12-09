"""Records-within-reach lines for the Sunday digest and the post-game publish message."""
import datetime as dt
import json
from pathlib import Path

from pactbot.digest import build_digest
from pactbot.reach import digest_lines, publish_note, published_message

TODAY = dt.date(2026, 12, 9)


def P(name, pts=0, reb=0, ast=0, stl=0, blk=0, note=None):
    row = dict(p=name, g="A", pts=pts, reb=reb, ast=ast, stl=stl, blk=blk, to=0, fg="0/0", tp="0/0", ft="0/0")
    if note:
        row["note"] = note
    return row


def G(i, date, home, away, hplayers, aplayers, playoff=False, full=True):
    return {"id": i, "full": full, "date": date, "playoff": playoff, "label": f"Game {i}",
            "sides": [{"team": home, "pts": 50, "players": hplayers},
                      {"team": away, "pts": 40, "players": aplayers}]}


def league(seasons, current="3", hidden=None, rosters=None, teams=4):
    S = {}
    for key, games in seasons.items():
        S[key] = {"games": games, "players": [], "standings": [{"team": f"Team {n}"} for n in range(teams)]}
    if rosters is not None:
        S[current]["rosters"] = rosters
    return {"current_season": current, "hidden": hidden or {}, "seasons": S}


def test_season_chase_uses_pace_and_games_left():
    # Four teams: schedule is 6. Bea owns the points record at 30.
    # Ace has 20 in 4 games (5 a night). The gap of 10 is inside the 50-point line and is
    # exactly his average over the 2 games his team has left. Cam's gap of 11 also fits
    # under 50, but 11 points does not fit in those 2 games at 4.75 a night. Dee's team
    # has already played all 6.
    past = [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", 30)], [P("Zed")])]
    games = [
        G(2, "Dec 1", "Team 0", "Team 1", [P("Ace", 5)], [P("Cam", 5)]),
        G(3, "Dec 2", "Team 0", "Team 1", [P("Ace", 5)], [P("Cam", 5)]),
        G(4, "Dec 3", "Team 0", "Team 1", [P("Ace", 5)], [P("Cam", 4)]),
        G(5, "Dec 8", "Team 0", "Team 1", [P("Ace", 5)], [P("Cam", 5)]),
    ] + [G(8 + i, "Dec 8", "Team 2", "Team 3", [P("Dee", 4)], [P("Zed")]) for i in range(6)]
    lines = digest_lines(league({"1": past, "3": games}, teams=4), TODAY)
    assert lines == ["Ace needs **10** more points for the single-season record (30, Bea in S1)"]
    assert all("Cam" not in line and "Dee" not in line for line in lines)


def test_singular_unit_and_tie_for_the_record():
    past = [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", 10)], [P("Zed")])]
    games = [
        G(2, "Dec 1", "Team 0", "Team 1", [P("Ace", 4)], [P("Zed")]),
        G(3, "Dec 8", "Team 0", "Team 1", [P("Ace", 5)], [P("Zed")]),
        G(4, "Dec 1", "Team 2", "Team 3", [P("Dee", 5)], [P("Zed")]),
        G(5, "Dec 8", "Team 2", "Team 3", [P("Dee", 5)], [P("Zed")]),
    ]
    lines = digest_lines(league({"1": past, "3": games}, teams=4), TODAY)
    assert "Ace needs **1** more point for the single-season record (10, Dee and Bea in S1)" in lines
    assert "Dee is tied for the single-season points record at **10** (Bea in S1). One more owns it." in lines


def test_sole_holder_is_not_listed_as_chasing_himself():
    games = [G(1, "Dec 1", "Team 0", "Team 1", [P("Ace", 10)], [P("Zed")]),
             G(2, "Dec 8", "Team 0", "Team 1", [P("Ace", 10)], [P("Zed")])]
    assert digest_lines(league({"3": games}, teams=4), TODAY) == []


def test_single_game_gap_is_two_and_stale_games_drop_off():
    # Bea's season total is 100, so Ace's 18-point night is not within 50 of the season record.
    # The single-game mark is still 20.
    past = [G(i, "Nov 1", "Team 0", "Team 1", [P("Bea", 20)], [P("Zed")]) for i in range(1, 6)]

    def cur(high, when):
        return [G(3, when, "Team 0", "Team 1", [P("Ace", high)], [P("Zed")]),
                G(4, "Dec 1", "Team 0", "Team 1", [P("Ace", 0)], [P("Zed")])]

    assert digest_lines(league({"1": past, "3": cur(18, "Dec 8")}, teams=8), TODAY) == [
        "Ace is **2** points off the single-game record (20, Bea in S1)"]
    assert "1** point off" in digest_lines(league({"1": past, "3": cur(19, "Dec 8")}, teams=8), TODAY)[0]
    assert digest_lines(league({"1": past, "3": cur(17, "Dec 8")}, teams=8), TODAY) == []
    assert digest_lines(league({"1": past, "3": cur(18, "Nov 1")}, teams=8), TODAY) == []
    assert digest_lines(league({"1": past, "3": cur(18, "")}, teams=8), TODAY) == [
        "Ace is **2** points off the single-game record (20, Bea in S1)"]
    assert digest_lines(league({"1": past, "3": cur(18, "Dec 20")}, teams=8), TODAY) == []


def test_one_player_one_line_and_section_caps():
    # Steals, so a big season total doesn't accidentally set the single-game record.
    past = [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", stl=20)], [P("Zed")]),
            G(2, "Nov 2", "Team 0", "Team 1", [P("Bea", stl=20)], [P("Zed")])]
    # Ace is 2 steals from the season record and 1 steal off the single-game record.
    # One line per player: the season chase is the one that gets kept.
    games = [G(3, "Dec 1", "Team 0", "Team 1", [P("Ace", stl=19)], [P("Zed")]),
             G(4, "Dec 8", "Team 0", "Team 1", [P("Ace", stl=19)], [P("Zed")])]
    lines = digest_lines(league({"1": past, "3": games}, teams=8), TODAY)
    assert lines == ["Ace needs **2** more steals for the single-season record (40, Bea in S1)"]

    # Four season chases (gaps 1–4, ratios 1/15 through 4/15) and two single-game near-misses
    # (ratios 1/2 and 2/2). The cap keeps the four season lines and the closer single-game line.
    past = [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", stl=20)], [P("Zed")]),
            G(2, "Nov 2", "Team 0", "Team 1", [P("Bea", stl=20)], [P("Zed")])]
    games = []
    for g in range(10):
        row = []
        for i, name in enumerate(["S1", "S2", "S3", "S4"]):
            total = 39 - i
            per, extra = divmod(total, 10)
            row.append(P(name, stl=per + (1 if g < extra else 0)))
        games.append(G(10 + g, "Dec 8", "Team 0", "Team 1", row, [P("Zed")]))
    games += [G(20, "Dec 8", "Team 2", "Team 3", [P("G1", stl=19)], [P("Zed")]),
              G(21, "Dec 1", "Team 2", "Team 3", [P("G1", stl=1)], [P("Zed")]),
              G(22, "Dec 8", "Team 2", "Team 3", [P("G2", stl=18)], [P("Zed")]),
              G(23, "Dec 1", "Team 2", "Team 3", [P("G2", stl=1)], [P("Zed")])]
    lines = digest_lines(league({"1": past, "3": games}, teams=8), TODAY)
    assert lines == [
        "S1 needs **1** more steal for the single-season record (40, Bea in S1)",
        "S2 needs **2** more steals for the single-season record (40, Bea in S1)",
        "S3 needs **3** more steals for the single-season record (40, Bea in S1)",
        "S4 needs **4** more steals for the single-season record (40, Bea in S1)",
        "G1 is **1** steal off the single-game record (20, Bea in S1)",
    ]
    assert all("G2" not in line for line in lines)


def test_pace_needs_two_games_and_ignores_playoffs_graded_out_and_hidden():
    # 58 points in one game is two short of the season record, but one game isn't a pace.
    # It's also the single-game record, which a sole holder doesn't get a chase line for.
    past = [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", 30)], [P("Zed")]),
            G(2, "Nov 2", "Team 0", "Team 1", [P("Bea", 30)], [P("Zed")])]
    one_game = [G(3, "Dec 8", "Team 0", "Team 1", [P("Ace", 58)], [P("Zed")])]
    assert digest_lines(league({"1": past, "3": one_game}, teams=8), TODAY) == []

    playoff = [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", 80)], [P("Zed")], playoff=True)] + [
        G(i, "Nov 2", "Team 0", "Team 1", [P("Bea", 20)], [P("Zed")]) for i in range(2, 7)]
    current = [G(4, "Dec 8", "Team 0", "Team 1", [P("Ace", 18)], [P("Zed")]),
               G(5, "Dec 1", "Team 0", "Team 1", [P("Ace", 0)], [P("Zed")])]
    assert digest_lines(league({"1": playoff, "3": current}, teams=8), TODAY) == [
        "Ace is **2** points off the single-game record (20, Bea in S1)"]

    graded = [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", 50, note="Graded out"), P("Bea2", 10)], [P("Zed")])]
    # Bea2 holds it at 10. Ace has 8 across two games and is two away, which is exactly his average.
    chase = [G(2, "Dec 1", "Team 0", "Team 1", [P("Ace", 4)], [P("Zed")]),
             G(3, "Dec 8", "Team 0", "Team 1", [P("Ace", 4)], [P("Zed")])]
    lines = digest_lines(league({"1": graded, "3": chase}, teams=8), TODAY)
    assert lines == ["Ace needs **2** more points for the single-season record (10, Bea2 in S1)"]

    hidden = league({"1": past, "3": [G(2, "Dec 1", "Team 0", "Team 1", [P("Ace", 19)], [P("Zed")]),
                                       G(3, "Dec 8", "Team 0", "Team 1", [P("Ace", 19)], [P("Zed")])]},
                    hidden={"Ace": "nope"}, teams=8)
    assert digest_lines(hidden, TODAY) == []


def test_fixed_gaps_rank_by_closeness_and_still_need_the_pace():
    # Points within 50, other counting stats within 15. A bigger gap is out even when the
    # pace would get there. Equal ratios break on the smaller absolute gap.
    past = [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", pts=200, reb=40, ast=30)], [P("Sid", stl=20)])]
    games = [
        G(2, "Dec 1", "Team 0", "Team 1", [P("Ace", 75), P("Cam", 74)], [P("Zed")]),
        G(3, "Dec 8", "Team 0", "Team 1", [P("Ace", 75), P("Cam", 75)], [P("Zed")]),
        G(4, "Dec 1", "Team 2", "Team 3", [P("Sal", stl=9)], [P("Zed")]),
        G(5, "Dec 8", "Team 2", "Team 3", [P("Sal", stl=9)], [P("Zed")]),
        G(6, "Dec 1", "Team 4", "Team 5", [P("Roy", reb=13), P("Rex", reb=12)], [P("Zed")]),
        G(7, "Dec 8", "Team 4", "Team 5", [P("Roy", reb=12), P("Rex", reb=12)], [P("Zed")]),
    ]
    # Ned is 12 assists short (inside 15) but his team has 1 game left and he averages 9.
    for i in range(13):
        home = [P("Ned", ast=9)] if i < 2 else [P("Zed")]
        games.append(G(20 + i, "Dec 8", "Team 6", "Team 7", home, [P("Zed")]))
    lines = digest_lines(league({"1": past, "3": games}, teams=8), TODAY)
    assert lines == [
        "Sal needs **2** more steals for the single-season record (20, Sid in S1)",
        "Roy needs **15** more rebounds for the single-season record (40, Bea in S1)",
        "Ace needs **50** more points for the single-season record (200, Bea in S1)",
    ]
    assert all(name not in " ".join(lines) for name in ("Cam", "Rex", "Ned"))


def test_roster_cuts_players_who_are_gone():
    past = [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", 10)], [P("Zed")])]
    games = [G(2, "Dec 1", "Team 0", "Team 1", [P("Ace", 4)], [P("Zed")]),
             G(3, "Dec 8", "Team 0", "Team 1", [P("Ace", 4)], [P("Zed")])]
    on = digest_lines(league({"1": past, "3": games}, rosters={"Team 0": ["Ace"]}, teams=8), TODAY)
    assert on == ["Ace needs **2** more points for the single-season record (10, Bea in S1)"]
    off = digest_lines(league({"1": past, "3": games}, rosters={"Team 0": ["SomeoneElse"]}, teams=8), TODAY)
    assert off == []


def test_publish_notes_only_what_this_game_changed():
    # Season record 40, single-game record 40 (Bea's one night). Four teams → a 6-game schedule.
    past = [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", 40)], [P("Zed")])]
    # 32 points, gap 8, already inside two games of an 8-point average. 2 more keeps him inside.
    already = [G(i, "Dec 1", "Team 0", "Team 1", [P("Ace", 8)], [P("Zed")]) for i in range(2, 6)]
    raw = league({"1": past, "3": already}, teams=4)
    assert publish_note(raw, G(9, "Dec 8", "Team 0", "Team 1", [P("Ace", 2)], [P("Zed")])) == ""

    # 20 points, gap 20, does not fit in two games of a 5-point average.
    # 16 tonight makes 36, gap 4, one game left: 4*5 <= 36.
    behind = [G(i, "Dec 1", "Team 0", "Team 1", [P("Ace", 5)], [P("Zed")]) for i in range(2, 6)]
    raw = league({"1": past, "3": behind}, teams=4)
    assert publish_note(raw, G(9, "Dec 8", "Team 0", "Team 1", [P("Ace", 16)], [P("Zed")])) == (
        "Ace needs **4** more points for the single-season record (40, Bea in S1)")

    # Single-game mark is 30. Season total is padded so 31 points doesn't also take the season record.
    padded = [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", 30)], [P("Zed")])] + [
        G(i, "Nov 2", "Team 0", "Team 1", [P("Bea", 10)], [P("Zed")]) for i in range(2, 12)]
    raw = league({"1": padded, "3": behind}, teams=4)
    assert publish_note(raw, G(9, "Dec 8", "Team 0", "Team 1", [P("Ace", 31)], [P("Zed")])) == (
        "Ace's **31** points is a new single-game record (was 30, Bea in S1)")
    tie_raw = league({"1": [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", 30)], [P("Zed")])], "3": behind}, teams=4)
    assert publish_note(tie_raw, G(9, "Dec 8", "Team 0", "Team 1", [P("Ace", 10)], [P("Zed")])) == (
        "Ace ties the single-season points record at **30** (Bea in S1)")


def test_publish_extends_own_record_and_caps_at_two_lines():
    games = [G(1, "Dec 1", "Team 0", "Team 1", [P("Ace", 20)], [P("Zed")]),
             G(2, "Dec 2", "Team 0", "Team 1", [P("Ace", 20)], [P("Zed")])]
    raw = league({"3": games}, teams=4)
    more = G(3, "Dec 8", "Team 0", "Team 1", [P("Ace", 5)], [P("Zed")])
    assert publish_note(raw, more) == "Ace extends the single-season points record to **45** (was 40)"

    past = [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", pts=10, reb=10, ast=10)], [P("Zed")])]
    raw = league({"1": past, "3": []}, teams=4)
    boom = G(2, "Dec 8", "Team 0", "Team 1", [P("Ace", pts=30, reb=20, ast=15)], [P("Zed")])
    note = publish_note(raw, boom)
    assert note.splitlines() == [
        "Ace's **30** points is a new single-game record (was 10, Bea in S1)",
        "Ace's **20** rebounds is a new single-game record (was 10, Bea in S1)",
    ]
    assert "assists" not in note


def test_publish_single_game_near_miss_skips_someone_already_on_the_record():
    # Season total is padded so the line is about the single game, not the season sum.
    past = [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", 20)], [P("Zed")])]
    past += [G(i, "Nov 2", "Team 0", "Team 1", [P("Bea", 10)], [P("Zed")]) for i in range(2, 10)]
    prior = [G(20, "Dec 1", "Team 2", "Team 3", [P("Ace", 10)], [P("Zed")])]
    raw = league({"1": past, "3": prior}, teams=8)
    assert publish_note(raw, G(21, "Dec 8", "Team 2", "Team 3", [P("Ace", 18)], [P("Zed")])) == (
        "Ace is **2** points off the single-game record (20, Bea in S1)")
    # Ace already matched the record. An 18-point night does not say he's 2 off his own mark.
    owned = prior + [G(21, "Dec 2", "Team 2", "Team 3", [P("Ace", 20)], [P("Zed")])]
    raw = league({"1": past, "3": owned}, teams=8)
    assert publish_note(raw, G(22, "Dec 8", "Team 2", "Team 3", [P("Ace", 18)], [P("Zed")])) == ""


def test_publish_skips_playoffs_hidden_and_empty_input():
    raw = league({"3": [G(1, "Dec 1", "Team 0", "Team 1", [P("Ace", 10)], [P("Zed")])]}, teams=4)
    playoff = G(2, "Dec 8", "Team 0", "Team 1", [P("Ace", 50)], [P("Zed")], playoff=True)
    assert publish_note(raw, playoff) == ""
    hidden = league({"1": [G(1, "Nov 1", "Team 0", "Team 1", [P("Bea", 10)], [P("Zed")])], "3": []},
                    hidden={"Ace": "x"}, teams=4)
    game = G(2, "Dec 8", "Team 0", "Team 1", [P("Ace", 40)], [P("Zed")])
    assert publish_note(hidden, game) == ""
    assert publish_note({}, game) == ""
    assert publish_note(raw, {}) == ""


def test_published_message_fits_discord_and_keeps_the_recap():
    text = published_message("Add game 9: Team 0 50-40 Team 1", "Ace posts 16 points as 0 beats 1 50–40.",
                             "Ace needs **4** more points for the single-season record (30, Bea in S1)")
    assert text == "\n".join([
        "Published: Add game 9: Team 0 50-40 Team 1.",
        "> Ace posts 16 points as 0 beats 1 50–40.",
        "Ace needs **4** more points for the single-season record (30, Bea in S1)",
        "The site rebuilds in about a minute.",
    ])
    assert len(text) <= 2000
    huge = "x" * 3000
    short = published_message("Add game 9: Team 0 50-40 Team 1", "Ace posts 16 points.", huge)
    assert "xxxx" not in short
    assert "> Ace posts 16 points." in short
    assert short.endswith("The site rebuilds in about a minute.")
    assert len(short) <= 2000


def test_digest_section_lands_after_records_and_stays_under_the_limit():
    past = [G(i, "Nov 1", "Team A", "Team B", [P("Bea", 20)], [P("Zed", 10)]) for i in range(1, 6)]
    week = [G(3, "Dec 8", "Team A", "Team B", [P("Ace", 18)], [P("Zed", 12)]),
            G(4, "Dec 1", "Team A", "Team B", [P("Ace", 0)], [P("Zed", 4)])]
    raw = {"current_season": "3", "hidden": {}, "qualify_games": {"by_season": {"3": 1}},
           "seasons": {"1": {"games": past, "players": [], "standings": []},
                       "3": {"games": week, "players": [
                           {"player": "Ace", "team": "Team A", "gp": 2, "gs": 10},
                           {"player": "Zed", "team": "Team B", "gp": 2, "gs": 5}],
                           "standings": [{"team": "Team A"}, {"team": "Team B"}, {"team": "Team C"},
                                         {"team": "Team D"}, {"team": "Team E"}, {"team": "Team F"},
                                         {"team": "Team G"}, {"team": "Team H"}]}}}
    text = build_digest(raw, TODAY, "https://example.com/league")
    assert "**Within reach**" in text
    assert "Ace is **2** points off the single-game record (20, Bea in S1)" in text
    assert text.index("Within reach") < text.index("https://example.com/league")
    assert len(text) <= 1990


def test_bundled_league_json_does_not_crash():
    raw = json.loads(Path("data/league.json").read_text())
    lines = digest_lines(raw, TODAY)
    assert len(lines) <= 5
    text = build_digest(raw, TODAY, "https://example.com")
    assert len(text) <= 1990
