"""Season 4 readiness: game ids, known teams before a season starts, season labels, PIE+ baseline."""
import asyncio
import base64
import json
from types import SimpleNamespace

from pactbot.agent import Agent, next_game_id
from pactbot.ask import build_context, season_state
from pactbot.data import League


def league(raw):
    lg = League()
    lg.raw = raw
    return lg


def side(team, names, pts):
    return {"team": team, "pts": pts, "players": [
        {"p": n, "g": "B", "pts": 10, "reb": 1, "ast": 1, "stl": 0, "blk": 0, "to": 1, "fg": "4/8", "tp": "1/3", "ft": "1/2"} for n in names]}


S3_GAME = {"id": 301, "full": True, "date": "Nov 29", "playoff": False, "sides": [
    side("Team Vee", ["v1", "v2", "v3", "v4", "v5"], 50), side("Team Mace", ["m1", "m2", "m3", "m4", "m5"], 50)]}


def raw_s4(current="4", s4_games=None, crews=None):
    s4 = {"games": s4_games or [], "standings": [], "players": [], "po_players": [], "series": [], "status": "not started"}
    if crews is not None:
        s4["crews"] = crews
    return {"current_season": current, "seasons": {
        "3": {"games": [S3_GAME], "standings": [{"team": "Team Vee", "w": 1, "l": 0, "pf": 50, "pa": 50}, {"team": "Team Mace", "w": 0, "l": 1, "pf": 50, "pa": 50}], "players": [], "po_players": [], "series": [], "status": "in progress"},
        "4": s4}}


def test_next_game_id_follows_the_season_numbering():
    assert next_game_id([], "4") == 401
    assert next_game_id([], "2") == 201
    assert next_game_id([], "1") == 1
    assert next_game_id([{"id": 401}, {"id": 402}], "4") == 403


def test_known_teams_before_season_4_has_games():
    lg = league(raw_s4())
    assert lg.known_teams() == {"Team Vee", "Team Mace"}  # previous season's teams
    assert lg.reference_games() == [S3_GAME]
    lg = league(raw_s4(crews={"Team New": "Crew", "Team Vee": "Richmond VA"}))
    assert lg.known_teams() == {"Team New", "Team Vee"}  # the season's own crews list wins
    assert lg.crew_of("Team Vee") == "Richmond VA"


def make_apply(games_file, raw, meta):
    ag = Agent(SimpleNamespace(user=SimpleNamespace(id=0)), league(raw))
    ag.gh_token = "x"
    ag.puts = []
    enc = lambda o: {"sha": "s", "content": base64.b64encode(json.dumps(o).encode()).decode()}

    async def _gh(method, path, **kw):
        if method == "GET":
            return enc(meta if path == "season_meta.json" else games_file)
        ag.puts.append((path, json.loads(base64.b64decode(kw["json"]["content"]))))
        return {}
    ag._gh = _gh
    return ag


def new_game(a="vee", b="Mace"):
    return {"date": "Jan 5", "sides": [
        {"team": a, "pts": 55, "crew": "", "players": [dict(p, greyed=False) for p in S3_GAME["sides"][0]["players"]]},
        {"team": b, "pts": 45, "crew": "", "players": [dict(p, greyed=False) for p in S3_GAME["sides"][1]["players"]]}]}


def test_first_season_4_game_is_401_and_teams_match_last_season():
    ag = make_apply([], raw_s4(), {"s4": {"playoff_ids": [], "crews": {}}})
    res = asyncio.run(ag.apply({"kind": "add_game", "args": new_game()}, "admin"))
    assert res.committed and ag.puts[0][0] == "games_s4.json"
    saved = ag.puts[0][1]
    assert [g["id"] for g in saved] == [401]
    assert [sd["team"] for sd in saved[0]["sides"]] == ["Team Vee", "Team Mace"]


def test_second_season_4_game_continues_from_401():
    first = {"id": 401, "full": True, "date": "", "sides": S3_GAME["sides"]}
    ag = make_apply([first], raw_s4(s4_games=[first]), {"s4": {}})
    g = new_game()
    g["sides"][0]["pts"], g["sides"][1]["pts"] = 60, 41
    asyncio.run(ag.apply({"kind": "add_game", "args": g}, "admin"))
    assert [x["id"] for x in ag.puts[-1][1]] == [401, 402]


def test_season_meta_crews_name_the_teams_for_a_new_season():
    ag = make_apply([], raw_s4(), {"s4": {"crews": {"Team Vee": "Richmond VA", "Team Mace": "The Akatsuki"}}})
    asyncio.run(ag.apply({"kind": "add_game", "args": new_game("Vee", "mace")}, "admin"))
    sides = ag.puts[0][1][0]["sides"]
    assert [sd["team"] for sd in sides] == ["Team Vee", "Team Mace"]
    assert [sd["name"] for sd in sides] == ["Richmond VA", "The Akatsuki"]


def test_season_labels():
    assert season_state({"champion": "Team EJ", "games": [1]}) == "final, champion Team EJ"
    assert season_state({"games": [S3_GAME, {"playoff": True}], "series": [{"round": "Final · x", "a": "Team A", "b": "Team B", "wa": 1, "wb": 1}]}) == "playoffs in progress"
    assert season_state({"games": [S3_GAME, {"playoff": True}], "series": [{"round": "Final · x", "a": "Team A", "b": "Team B", "wa": 2, "wb": 1}]}) == "final, champion Team A"
    assert season_state({"games": [], "status": "not started"}) == "not started"
    assert season_state({"games": [S3_GAME]}) == "final"


def test_context_does_not_say_champion_question_mark():
    raw = raw_s4(current="4")
    raw["seasons"]["3"]["games"] = [S3_GAME, dict(S3_GAME, id=363, playoff=True)]
    raw["seasons"]["3"]["series"] = [{"round": "Final · x", "a": "Team Algorithm", "b": "Team Vee", "wa": 1, "wb": 1}]
    ctx = build_context(league(raw))
    assert "champion ?" not in ctx
    assert "SEASON 3 (playoffs in progress)" in ctx
    assert "SEASON 4 (CURRENT)" in ctx


def test_tool_descriptions_do_not_stop_at_season_3():
    for t in Agent.TOOLS:
        text = json.dumps(t)
        assert "1, 2, 3" not in text, t["name"]


def test_pie_baseline_for_season_4_borrows_earlier_seasons(monkeypatch):
    import pactbot.data as data
    seen = []
    real = data._slot_base

    def spy(games):
        seen.append({g["id"] for g in games})
        return real(games)
    monkeypatch.setattr(data, "_slot_base", spy)
    raw = raw_s4(s4_games=[dict(S3_GAME, id=401)])
    raw["seasons"]["2"] = {"games": [dict(S3_GAME, id=201)], "standings": [], "players": [], "po_players": []}
    league(raw).career_rows(False)
    # S4's baseline includes its own game plus every earlier season's games, like compute2.py on the site.
    assert {201, 301, 401} in seen


def test_dump_moves_keeps_contracts4_one_row_per_line():
    from pactbot.moves import dump_moves
    m = {"TX": [], "CONTRACTS3": [], "CAPT3": {},
         "CONTRACTS4": [{"team": "Team Cut", "used": 9, "cap": 12, "note": "posted", "rows": [
             ["jolo117", "jolo117", "4 yrs (2 left)", "2 yrs", "ok", ""],
             ["steez!", "Steezonaut", "4 yrs + player option (3 left)", "3 yrs", "ok", ""]], "fix": ""}]}
    out = dump_moves(m)
    assert '\n   ["jolo117", "jolo117", "4 yrs (2 left)", "2 yrs", "ok", ""],\n' in out
    assert out.index('"CAPT3"') < out.index('"CONTRACTS4"')
    import json
    assert json.loads(out) == m


def test_dump_moves_keeps_free_agents_one_row_per_line():
    from pactbot.moves import dump_moves
    m = {"TX": [], "CONTRACTS3": [], "CAPT3": {}, "CONTRACTS4": [],
         "FREE_AGENTS_NOTE": "Free Agents role, Dec 17.",
         "FREE_AGENTS": [["AC", "CashoutAC", "Vee's deal ended."], ["Zino", None, ""]]}
    out = dump_moves(m)
    assert '\n  ["AC", "CashoutAC", "Vee\'s deal ended."],\n  ["Zino", null, ""]\n ]' in out
    assert out.index('"CONTRACTS4"') < out.index('"FREE_AGENTS_NOTE"') < out.index('"FREE_AGENTS":')
    import json
    assert json.loads(out) == m


def test_signing_takes_the_player_off_the_free_agent_list():
    import datetime as dt
    from pactbot.moves import apply_move
    m = {"TX": [], "CAPT3": {}, "CONTRACTS3": [{"team": "Team Tre", "used": 3, "cap": 12, "note": "", "rows": [], "fix": ""}],
         "FREE_AGENTS": [["AC", "CashoutAC", ""], ["Baron Davis", "GGucci187", ""], ["Zino", None, ""]]}
    apply_move(m, {"kind": "sign", "team": "Team Tre", "player": "CashoutAC", "years": 1}, "cutcarter", dt.date(2026, 12, 17))
    apply_move(m, {"kind": "sign", "team": "Team Tre", "player": "Zino", "years": 1, "reserve": True}, "cutcarter", dt.date(2026, 12, 17))
    assert [r[0] for r in m["FREE_AGENTS"]] == ["Baron Davis"]


def _s4_book():
    return {"TX": [], "CAPT3": {"Team EJ": "wristfroze5379"},
            "CONTRACTS3": [{"team": "Team EJ", "used": 8, "cap": 13, "note": "", "fix": "", "rows": [
                ["Joker", "IICertifiedII", "3 yrs", "3 yrs", "ok", ""]]},
                           {"team": "Team Vee", "used": 9, "cap": 12, "note": "", "fix": "", "rows": []}],
            "CONTRACTS4": [{"team": "Team EJ", "used": 4, "cap": 13, "note": "", "fix": "", "rows": [
                ["omgiturneditover", "omgimsobricked", "2 yrs + player option", "2 yrs", "ok", ""],
                ["Flight (All)", "IvFlight", "4 yrs max (2 left)", "2 yrs", "ok", ""],
                ["Gone", "IICertifiedII", "Traded to Vee", None, "ok", ""]]}]}


def test_moves_land_on_the_season4_sheets_once_posted():
    import datetime as dt
    from pactbot.moves import apply_move, find_active, rosters, team_obj
    m = _s4_book()
    apply_move(m, {"kind": "sign", "team": "Team EJ", "player": "StayPaidTwan", "years": 2}, "cutcarter", dt.date(2026, 12, 17))
    ej4 = m["CONTRACTS4"][0]
    assert [r[1] for r in ej4["rows"]][-1] == "StayPaidTwan"
    assert ej4["used"] == 6  # posted count matched the sheet (4), so it follows
    assert m["CONTRACTS3"][0]["rows"] == [["Joker", "IICertifiedII", "3 yrs", "3 yrs", "ok", ""]]  # Season 3 book untouched
    assert team_obj(m, "Team EJ") is ej4
    # Joker is gone from EJ's Season 4 sheet, even though the Season 3 book still lists him.
    assert not find_active(m, "IICertifiedII", "Team EJ")
    assert rosters(m)["Team EJ"] == ["wristfroze5379", "omgimsobricked", "IvFlight", "StayPaidTwan"]


def test_season4_sheet_is_created_with_the_season3_cap():
    import datetime as dt
    from pactbot.moves import apply_move
    m = _s4_book()
    apply_move(m, {"kind": "sign", "team": "Team Vee", "player": "Sam_iwnl1", "years": 1}, "cutcarter", dt.date(2026, 12, 17))
    vee4 = next(t for t in m["CONTRACTS4"] if t["team"] == "Team Vee")
    assert vee4["cap"] == 12 and vee4["rows"][0][1] == "Sam_iwnl1"
    assert m["CONTRACTS3"][1]["rows"] == []


def test_team_options_are_unrestricted_and_offseason_rookies_can_sign_any_deal():
    from pactbot.moves import warnings
    m = _s4_book()
    w = warnings({"kind": "sign", "team": "Team EJ", "player": "san1052", "years": 2, "option": "team"}, m, {"seasons": {}})
    assert not any("team option" in x for x in w)
    ej = next(t for t in m["CONTRACTS4"] if t["team"] == "Team EJ")
    ej["rows"] = [[f"P{i}", f"P{i}", "1 yr + team option", "1 yr", "ok", ""] for i in range(3)]
    w = warnings({"kind": "sign", "team": "Team EJ", "player": "P9", "years": 1, "option": "team"}, m, {"seasons": {}})
    assert not any("team option" in x for x in w)
    assert not any("looks new to the league" in x for x in w)  # Season 4 has not started


def test_aliases_resolve_display_names_to_gamertags():
    from pactbot.moves import canon_move, known_gamertags
    m = _s4_book()
    tags = known_gamertags(m, {"aliases": {"Baron Davis": "GGucci187"}, "seasons": {}})
    mv = canon_move({"kind": "sign", "team": "Mace", "player": "Baron Davis", "years": 2}, dict(m, CONTRACTS3=m["CONTRACTS3"] + [
        {"team": "Team Mace", "used": 0, "cap": 12, "note": "", "fix": "", "rows": []}]), tags)
    assert mv["player"] == "GGucci187"
