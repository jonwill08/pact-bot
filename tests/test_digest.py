import datetime as dt

from pactbot.digest import build_digest, game_date
from pactbot.recap import recap


def P(name, pts, reb=0, ast=0, stl=0, blk=0, to=0, fg="0/0", note=None):
    p = dict(p=name, g="A", pts=pts, reb=reb, ast=ast, stl=stl, blk=blk, to=to, fg=fg, tp="0/0", ft="0/0")
    if note:
        p["note"] = note
    return p


def G(i, date, a, ap, b, bp, ap_players=None, bp_players=None):
    return {"id": i, "full": True, "date": date, "label": f"Game {i}", "playoff": False,
            "sides": [{"team": a, "pts": ap, "players": ap_players or [P("A1", ap, fg=f"{ap//2}/{ap}")]},
                      {"team": b, "pts": bp, "players": bp_players or [P("B1", bp, fg=f"{bp//2}/{bp}")]}]}


def test_recap_names_the_star_and_the_score():
    g = G(1, "Dec 8", "Team Ahmad", 61, "Team Vee", 40,
          [P("omg", 22, 17, 3, fg="11/17"), P("x", 4)], [P("v", 16, fg="7/20"), P("w", 2, fg="1/12")])
    r = recap(g)
    assert r.startswith("omg posts 22 & 17 as Ahmad rolls past Vee 61–40")
    assert "% shooting" in r


def test_recap_skips_graded_out_players():
    g = G(2, "Dec 8", "Team A", 50, "Team B", 48, [P("ghost", 0, note="Graded out"), P("real", 20, fg="8/15")])
    assert recap(g).startswith("real posts 20 points")


def test_game_date_picks_the_right_year():
    assert game_date("Dec 8", dt.date(2026, 12, 13)) == dt.date(2026, 12, 8)
    assert game_date("Dec 30", dt.date(2027, 1, 3)) == dt.date(2026, 12, 30)
    assert game_date("", dt.date(2026, 12, 13)) is None


def test_digest_covers_only_this_week():
    games = [G(1, "Nov 20", "Team A", 50, "Team B", 40), G(2, "Dec 7", "Team B", 60, "Team A", 30),
             G(3, "Dec 8", "Team B", 55, "Team A", 50)]
    raw = {"current_season": "3", "qualify_games": {"by_season": {"3": 1}}, "hidden": {},
           "seasons": {"3": {"games": games, "players": [], "standings": [{"team": "Team A"}, {"team": "Team B"}]}}}
    out = build_digest(raw, dt.date(2026, 12, 13))
    assert "Pact Weekly · Dec 7–13" in out
    assert "2 games this week" in out and "B 2–0" in out
    assert "**B** 2–1" in out and "▲1" in out
    # Both teams have already played past a 2-team schedule, so nobody has games left.
    assert "Within reach" not in out
    assert build_digest(raw, dt.date(2027, 1, 20)) == ""


def test_side_named_after_the_captain_goes_to_the_real_team():
    from pactbot.batch import resolve_team
    vee = ["IvFlight", "CashoutAC", "LILVEEJR", "Sam_iwnl1", "StayPaidTwan"]
    tre = ["a1", "a2", "szning", "a4", "a5"]
    games = [{"id": 1, "sides": [{"team": "Team Vee", "players": [{"p": n} for n in vee]},
                                 {"team": "Team Tre", "players": [{"p": n} for n in tre]}]}]
    known = {"Team Vee", "Team Tre"}
    assert resolve_team("Team LILVEEJR", [{"p": n} for n in vee], known, games) == "Team Vee"
    assert resolve_team("szning", [{"p": n} for n in tre], known, games) == "Team Tre"
    assert resolve_team("Team Vee (LILVEEJR)", [{"p": n} for n in vee], known, games) == "Team Vee"
    # the name says Tre but the players are Vee's: the players win
    assert resolve_team("Team Tre", [{"p": n} for n in vee], known, games) == "Team Vee"
    # a real one- or two-player trade doesn't override a correct name
    assert resolve_team("Team Tre", [{"p": "CashoutAC"}, {"p": "a1"}, {"p": "a2"}, {"p": "new1"}, {"p": "new2"}], known, games) == "Team Tre"
