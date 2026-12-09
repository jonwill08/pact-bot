"""Batch box-score intake: which photos count, which games are new, and both Discord posts."""
import datetime as dt

from pactbot.batch import (
    IMAGE_CAP, Shot, approval_text, dedupe_games, drop_index, select_shots, summary_text, top_performances,
)
from pactbot.reach import batch_notes

NOW = dt.datetime(2026, 12, 9, 20, 0, tzinfo=dt.timezone.utc)


def shot(hours_ago, images, checked=False, is_bot=False, ident=None):
    return Shot(NOW - dt.timedelta(hours=hours_ago), images, checked, is_bot, ident if ident is not None else hours_ago)


def P(name, pts, reb=0, ast=0, stl=0, blk=0, fg="5/10", ft="0/0", greyed=False):
    row = dict(p=name, g="A", pts=pts, reb=reb, ast=ast, stl=stl, blk=blk, to=1, fg=fg, tp="0/0", ft=ft)
    if greyed:
        row["greyed"] = True
    return row


def game(home, hp, away, ap, hplayers, aplayers, date="Dec 8", notes=None):
    g = {"date": date, "sides": [{"team": home, "pts": hp, "players": hplayers},
                                 {"team": away, "pts": ap, "players": aplayers}]}
    if notes:
        g["notes"] = notes
    return g


def test_select_shots_skips_checked_bot_and_old_and_keeps_order():
    shots = [
        shot(1, ["new-a", "new-b"], ident="new"),          # newest
        shot(3, ["checked"], checked=True, ident="done"),
        shot(5, ["bot"], is_bot=True, ident="bot"),
        shot(24 * 8, ["too-old"], ident="old"),
        shot(48, ["older-unchecked"], ident="older"),
        shot(10, [], ident="empty"),
    ]
    chosen, leftover = select_shots(shots, NOW)
    assert [s.ident for s in chosen] == ["older", "new"]
    assert chosen[0].images == ["older-unchecked"]
    assert chosen[1].images == ["new-a", "new-b"]
    assert leftover == 0
    assert all(not s.partial for s in chosen)


def test_select_shots_takes_every_image_on_a_message_then_stops_at_the_cap():
    shots = [shot(i, [f"{i}-{k}" for k in range(10)], ident=i) for i in range(1, 5)]
    chosen, leftover = select_shots(shots, NOW, limit=IMAGE_CAP)
    # Oldest first. 10+10 fits in 24; the third message would make 30, so it waits.
    assert [s.ident for s in chosen] == [4, 3]
    assert sum(len(s.images) for s in chosen) == 20
    assert leftover == 20
    assert all(not s.partial for s in chosen)


def test_drop_index_reads_keycaps():
    assert drop_index("1️⃣") == 1
    assert drop_index("1\u20e3") == 1
    assert drop_index("🔟") == 10
    assert drop_index("✅") is None


def test_dedupe_drops_site_games_and_batch_copies_but_keeps_the_rest():
    existing = [{"sides": [{"team": "Team Vee", "pts": 40}, {"team": "Team Ahmad", "pts": 61}]}]
    known = {"Team Vee", "Team Ahmad", "Team Cut"}
    games = [
        game("Team Ahmad", 61, "Vee", 40, [P("omgimsobricked", 22)], [P("CashoutAC", 16)]),  # already, flipped
        game("Ahmad", 70, "Team Cut", 55, [P("omgimsobricked", 30)], [P("cutcarter", 20)]),
        game("Team Ahmad", 70, "cut", 55, [P("omgimsobricked", 30)], [P("cutcarter", 20)]),  # same batch
        game("Team Cut", 62, "Team Vee", 50, [P("EXGKILLA", 31)], [P("LILVEEJR", 18)]),
    ]
    keep, skipped = dedupe_games(games, existing, known)
    assert len(keep) == 2
    assert keep[0]["sides"][0]["pts"] == 70
    assert keep[1]["sides"][0]["team"] == "Team Cut"
    assert any(s.startswith("already on the site") for s in skipped)
    assert any(s.startswith("duplicate in this batch") for s in skipped)
    assert "Ahmad 70–55 Cut" in skipped[0] or "Ahmad 70–55 Cut" in skipped[1]


def test_one_game_batch_still_approves():
    g = game("Team Ahmad", 61, "Team Vee", 40, [P("omgimsobricked", 22, 17, fg="11/17")], [P("CashoutAC", 16)])
    text = approval_text([g], [])
    assert "1 game to add" in text
    assert "Ahmad 61–40 Vee" in text
    assert "omgimsobricked 22p" in text
    assert "✅ publishes" in text
    assert "drops game" not in text
    assert len(text) <= 2000


def test_approval_and_summary_stay_under_2000_characters():
    games = []
    for i in range(12):
        star = "PlayerWithALongGamertag" + str(i)
        games.append(game(
            f"Team Side{i}A", 80 + i, f"Team Side{i}B", 70,
            [P(star, 40, 15, 10, fg="15/20", ft="4/4"), P("Other" + str(i), 20, greyed=(i == 0))],
            [P("Opp" + str(i), 30, 10, fg="10/18")],
            notes="totals looked off" if i == 0 else None,
        ))
    flags = [f"already on the site: Old {n}–{n} Older" for n in range(6)]
    approval = approval_text(games, flags)
    assert len(approval) <= 2000
    assert "12 games to add" in approval
    assert "`1.`" in approval and "`12.`" in approval

    reach = "\n".join(f"Someone{n} needs **{n}** more steals for the single-season record (40, Holder)" for n in range(1, 8))
    summary = summary_text([{**g, "id": 400 + i} for i, g in enumerate(games)], reach, "cutcarter",
                           dropped=["Team Ghost 10–20 Team Gone"])
    assert len(summary) <= 2000
    assert summary.startswith("**Added 12 games** · cutcarter")
    assert "400 " in summary
    assert "Game score:" in summary
    assert "Within reach" in summary or "Site rebuilds" in summary
    perfs = top_performances(games, 3)
    assert len(perfs) == 3
    assert perfs[0].startswith("PlayerWithALongGamertag")


def test_batch_notes_cover_a_near_miss_and_a_season_chase():
    # Bea owns 20 points in one game and 100 on the season, so an 18-point night is a single-game
    # near miss and not a season chase. Sal is 16 steals short before the batch (outside the
    # gap of 15) and 12 short after it.
    def box(name, pts=0, stl=0):
        return {"p": name, "pts": pts, "reb": 0, "ast": 0, "stl": stl, "blk": 0, "to": 0, "fg": "1/2", "ft": "0/0"}

    def g(i, home, h, away, a):
        return {"id": i, "full": True, "date": "Dec 8", "sides": [
            {"team": home, "pts": 50, "players": h}, {"team": away, "pts": 40, "players": a}]}

    past = [g(1, "Team 0", [box("Bea", pts=20, stl=20)], "Team 1", [box("Zed")])]
    past += [g(i, "Team 0", [box("Bea", pts=20)], "Team 1", [box("Zed")]) for i in range(2, 6)]
    # Sal: 20 steals already across two games (record is Bea's 40? wait Bea's season steals are 20).
    # Give the steal record to Sid at 30, Sal has 20, the new game adds 4, gap becomes 6.
    past[0]["sides"][1]["players"] = [box("Sid", stl=30)]
    # 14 steals before the batch is 16 short of 30, outside the gap of 15. Four more makes it 12 short.
    current = [
        g(10, "Team 2", [box("Sal", stl=7)], "Team 3", [box("Zed")]),
        g(11, "Team 2", [box("Sal", stl=7)], "Team 3", [box("Zed")]),
    ]
    raw = {"current_season": "3", "hidden": {}, "seasons": {
        "1": {"games": past, "standings": [{"team": f"Team {n}"} for n in range(8)], "rosters": {}},
        "3": {"games": current, "standings": [{"team": f"Team {n}"} for n in range(8)],
              "rosters": {"Team 2": ["Sal", "Ace"], "Team 4": ["Ace"]}},
    }}
    batch = [
        g(20, "Team 4", [box("Ace", pts=18)], "Team 5", [box("Zed")]),
        g(21, "Team 2", [box("Sal", stl=4)], "Team 3", [box("Zed")]),
    ]
    note = batch_notes(raw, batch, cap=4)
    assert "Ace is **2** points off the single-game record" in note
    assert "Sal needs **12** more steals" in note
    assert len(note) <= 2000
