import copy

from pactbot.batch import _warnings, approval_text
from pactbot.validate import validate_game


def pl(name, pts=10, fg="4/8", tp="1/3", ft="1/2", **kw):
    d = {"p": name, "pts": pts, "reb": 1, "ast": 1, "stl": 0, "blk": 0, "to": 1, "fg": fg, "tp": tp, "ft": ft}
    d.update(kw)
    return d


def side(team, names, **kw):
    players = [pl(n) for n in names]
    return {"team": team, "pts": 10 * len(players), "players": players, **kw}


def clean():
    return {"date": "Dec 8", "sides": [side("Team Vee", list("ABCDE")), side("Team Mace", list("FGHIJ"))]}


KNOWN = set("ABCDEFGHIJ")


def test_clean_game():
    assert validate_game(clean(), KNOWN) == ([], [])


def test_unknown_player_soft():
    g = clean()
    g["sides"][0]["players"][0]["p"] = "Newbie"
    hard, soft = validate_game(g, KNOWN)
    assert not hard and any("Newbie isn't a known player" in m for m in soft)
    assert validate_game(g, {"newbie", *"BCDEFGHIJ"}) == ([], [])  # case-insensitive
    assert validate_game(g) == ([], [])  # no roster, no check


def test_four_players_soft():
    g = clean()
    g["sides"][0]["players"].pop()
    g["sides"][0]["pts"] = 40
    hard, soft = validate_game(g, KNOWN)
    assert not hard and any("4 players" in m for m in soft)


def test_made_more_than_attempted_hard():
    g = clean()
    g["sides"][0]["players"][0].update(fg="6/5", pts=2 * 6 + 1 + 1)
    hard, _ = validate_game(g, KNOWN)
    assert any("Vee: A FG 6/5" in m for m in hard)


def test_unparsable_fg_hard():
    g = clean()
    g["sides"][0]["players"][0]["fg"] = "??"
    assert any("FG" in m for m in validate_game(g, KNOWN)[0])


def test_3pa_over_fga_hard():
    g = clean()
    g["sides"][0]["players"][0].update(fg="4/8", tp="1/9")
    assert any("3PA 9 > FGA 8" in m for m in validate_game(g, KNOWN)[0])


def test_pts_formula_hard():
    g = clean()
    g["sides"][0]["players"][0]["pts"] = 11
    g["sides"][0]["pts"] = 51
    hard, _ = validate_game(g, KNOWN)
    assert any("11 pts but shooting adds to 10" in m for m in hard)


def test_team_total_mismatch_soft():
    g = clean()
    g["sides"][0]["pts"] = 60
    hard, soft = validate_game(g, KNOWN)
    assert not hard and any("add to 50" in m for m in soft)


def test_total_excused_with_graded_out():
    g = clean()
    g["sides"][0]["players"][0].update(note="Graded out", pts=0, fg="0/0", tp="0/0", ft="0/0")
    g["sides"][0]["pts"] = 60
    assert validate_game(g, KNOWN) == ([], [])
    assert _warnings(g) == []


def test_out_players_stats_ignored():
    g = clean()
    g["sides"][0]["players"][0].update(greyed=True, fg="9/2", pts="x", reb=None)
    g["sides"][1]["players"][0].update(note="Graded out", fg="junk")
    assert validate_game(g, KNOWN)[0] == []


def test_greyed_incoming_still_warned():
    g = clean()
    g["sides"][0]["players"][0]["greyed"] = True
    assert any("A greyed out" in w for w in _warnings(g))


def test_dates():
    g = clean()
    for ok in ("Dec 8", "dec 08", "December 8", "Nov 29"):
        g["date"] = ok
        assert validate_game(g, KNOWN) == ([], [])
    for bad in ("Foo 8", "Dec 32", "Dec 0", "12/8", "Dec"):
        g["date"] = bad
        assert validate_game(g, KNOWN)[1], bad
    g["date"] = ""
    assert validate_game(g, KNOWN) == ([], [])
    assert validate_game(g, KNOWN, require_date=True)[1]


def test_malformed_never_raises():
    for bad in (None, {}, [], "x", {"sides": None}, {"sides": [None, 3]}, {"sides": [{}, {}]},
                {"sides": [{"players": "x", "pts": []}, {"players": [None, {"p": 3, "fg": 5}]}]},
                {"date": 5, "sides": [{"team": None, "pts": "a", "players": [{"pts": {}}]}] * 2}):
        hard, soft = validate_game(bad, set())
        assert isinstance(hard, list) and isinstance(soft, list)
    assert validate_game({"sides": []}, None)[0]


def test_wrong_side_count_hard():
    g = clean()
    g["sides"].pop()
    assert validate_game(g)[0]


def test_approval_text_shows_warnings_and_caps():
    g = clean()
    g["sides"][0]["players"][0]["fg"] = "6/5"
    g["sides"][1]["players"][0]["p"] = "Newbie"
    t = approval_text([g], [], known_players=KNOWN)
    assert "can't publish until fixed" in t and "Newbie" in t and "refused" in t
    assert "⚠️" not in approval_text([clean()], [], known_players=KNOWN)
    assert "refused" not in approval_text([clean()], [], known_players=KNOWN)
    assert approval_text([g]) == approval_text([g], None, None)
    many = []
    for _ in range(12):
        h = copy.deepcopy(g)
        for sd in h["sides"]:
            for p in sd["players"]:
                p["p"] = "Someone" + "x" * 30 + p["p"]
        many.append(h)
    t = approval_text(many, ["f" * 100] * 3, known_players=KNOWN)
    assert len(t) <= 2000 and "can't publish" in t
