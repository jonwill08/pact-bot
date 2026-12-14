"""Site-style game numbering (pactbot/numbering.py) and its use in apply()."""
import asyncio
import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pactbot.agent import Agent  # noqa: E402
from pactbot.numbering import candidates, find, label_games  # noqa: E402


def pl(name):
    return {"p": name, "g": "A", "pts": 10, "reb": 1, "ast": 1, "stl": 0, "blk": 0, "to": 1, "fg": "4/8", "tp": "1/3", "ft": "1/2"}


def gm(i, pa=50, pb=40):
    return {"id": i, "full": True, "date": "Dec 1", "sides": [
        {"team": "Team Vee", "pts": pa, "players": [pl(f"v{i}")]},
        {"team": "Team Mace", "pts": pb, "players": [pl(f"m{i}")]}]}


def keys(games, meta):
    return [e["key"] for e in label_games(games, meta)]


def test_no_playoffs_and_missing_keys():
    gs = [gm(1), gm(2), gm(3)]
    for meta in (None, {}, {"playoff_ids": []}):
        assert keys(gs, meta) == ["g1", "g2", "g3"]
    assert [e["label"] for e in label_games(gs, {})] == ["Game 1", "Game 2", "Game 3"]


def test_playoffs_at_end():
    gs = [gm(1), gm(2), gm(3), gm(4)]
    meta = {"playoff_ids": [3, 4], "playoff_labels": {"3": "Round 1 G1", "4": "Final G1"}}
    assert keys(gs, meta) == ["g1", "g2", "p3", "p4"]
    assert find(gs, meta, "final g1")[0]["id"] == 4


def test_playoffs_in_middle_and_file_order():
    # like S1: ids 24, 23 in that file order; playoffs don't advance the counter
    gs = [gm(1), gm(2), gm(24), gm(23), gm(25)]
    meta = {"playoff_ids": [24], "playoff_labels": {"24": "Final G1"}}
    assert keys(gs, meta) == ["g1", "g2", "p24", "g3", "g4"]
    assert find(gs, meta, "Game 3")[0]["id"] == 23


def test_s2_shape_and_ambiguity():
    gs = [gm(i) for i in range(1, 238)] + [gm(i) for i in range(238, 249)]
    labels = {str(i): "Round 1 G1" for i in (238, 240)} | {"239": "Round 1 G2", "248": "Final G2"}
    labels |= {str(i): f"Misc {i}" for i in range(241, 248)}
    meta = {"playoff_ids": list(range(238, 249)), "playoff_labels": labels}
    assert find(gs, meta, "Game 37")[0]["id"] == 37
    assert find(gs, meta, "game 237")[0]["id"] == 237
    assert find(gs, meta, "Game 238") == []
    hits = find(gs, meta, "Round 1 G1")
    assert [h["key"] for h in hits] == ["p238", "p240"]
    assert "p238" in candidates(hits) and "p240" in candidates(hits) and "Team Vee 50-40" in candidates(hits)
    assert len(find(gs, meta, "Final G2")) == 1


def test_key_lookup_and_case():
    gs = [gm(1), gm(2)]
    meta = {"playoff_ids": [2], "playoff_labels": {"2": "Final G2"}}
    assert find(gs, meta, "  P2 ")[0]["id"] == 2
    assert find(gs, meta, "G1")[0]["id"] == 1
    assert find(gs, meta, "  GAME   1 ")[0]["id"] == 1
    assert find(gs, meta, "FINAL g2")[0]["id"] == 2
    assert find(gs, meta, "nope") == []


# apply()
META = {"s3": {"playoff_ids": [3, 4, 5], "playoff_labels": {"3": "Round 1 G1", "4": "Round 1 G1", "5": "Final G2"}}}


def make(games, meta=META, meta_error=False):
    ag = Agent(SimpleNamespace(user=SimpleNamespace(id=0)), SimpleNamespace(raw={}, current="3", games=lambda *a: [], standings=lambda *a: [], all_players=lambda: []))
    ag.gh_token = "x"
    ag.puts, ag.gets = [], []
    enc = lambda o: {"sha": "s", "content": base64.b64encode(json.dumps(o).encode()).decode()}

    async def _gh(method, path, **kw):
        if method == "GET":
            ag.gets.append(path)
            if path == "season_meta.json":
                if meta_error:
                    raise RuntimeError("boom")
                return enc(meta)
            return enc(games)
        ag.puts.append((path, json.loads(base64.b64decode(kw["json"]["content"]))))
        return {}
    ag._gh = _gh
    return ag


def run(ag, kind, **args):
    return asyncio.run(ag.apply({"kind": kind, "args": args}, "admin"))


def file_games():
    # file order: 1, 2, three playoff games (3,4,5), then regular games 6, 7
    return [gm(1), gm(2), gm(3), gm(4), gm(5), gm(6), gm(7)]


def test_grade_out_game_n_after_playoffs():
    ag = make(file_games())
    res = run(ag, "grade_out", label="Game 3", player="v6")
    assert res.committed and ag.gets[-1] == "season_meta.json" or "season_meta.json" in ag.gets
    path, body = ag.puts[0]
    assert path == "games_s3.json"
    assert body[5]["sides"][0]["players"][0]["g"] == "F" and body[5]["sides"][0]["players"][0]["pts"] == 0
    assert body[2]["sides"][0]["players"][0]["g"] == "A"  # the playoff game is untouched


def test_set_date_and_unique_playoff_label():
    ag = make(file_games())
    assert run(ag, "set_game_date", label="game 4", date="Dec 20").committed
    assert [g["date"] for g in ag.puts[0][1]].count("Dec 20") == 1 and ag.puts[0][1][6]["date"] == "Dec 20"
    ag = make(file_games())
    assert run(ag, "set_game_date", label="Final G2", date="Dec 21").committed
    assert ag.puts[0][1][4]["date"] == "Dec 21"
    ag = make(file_games())
    assert run(ag, "grade_out", label="p5", player="v5").committed


def test_ambiguous_and_unknown_commit_nothing():
    ag = make(file_games())
    res = run(ag, "set_game_date", label="Round 1 G1", date="Dec 20")
    assert not res.committed and not ag.puts and "p3" in res.message and "p4" in res.message
    res = run(ag, "set_game_date", label="Game 99", date="Dec 20")
    assert not res.committed and not ag.puts and "Couldn't find" in res.message
    res = run(ag, "grade_out", label="Game 1", player="nobody")
    assert not res.committed and not ag.puts


def test_meta_fetch_failure_keeps_approval_and_commits_nothing():
    ag = make(file_games(), meta_error=True)
    res = run(ag, "grade_out", label="Game 1", player="v1")
    assert not res.committed and res.keep_pending and not ag.puts
    assert "season_meta.json" in res.message and "retry" in res.message


def test_season_missing_from_meta_means_no_playoffs():
    ag = make(file_games(), meta={"s1": {}})
    assert run(ag, "set_game_date", label="Game 3", date="Dec 9").committed
    assert ag.puts[0][1][2]["date"] == "Dec 9"


def _new_game():
    return {"date": "Dec 8", "sides": [
        {"team": "Team Vee", "pts": 50, "players": [pl(f"a{i}") for i in range(5)]},
        {"team": "Team Mace", "pts": 40, "players": [pl(f"b{i}") for i in range(5)]}]}


def test_regular_season_add_game_only_writes_the_games_file():
    ag = make([gm(1, 60, 30)])
    res = run(ag, "add_game", **_new_game())
    assert res.committed and [p for p, _ in ag.puts] == ["games_s3.json"]


def test_after_the_regular_season_new_games_are_playoff_games():
    meta = {"s3": {"regular_season_final": True, "seeds": ["Team Vee", "Team Mace"], "playoff_ids": [],
                   "playoff_labels": {}, "series": [{"round": "Round 1 · #1 Vee vs #2 Mace", "ids": [], "a": "Team Vee", "b": "Team Mace"}]}}
    ag = make([gm(1, 60, 30)], meta=meta)
    res = run(ag, "add_game", **_new_game())
    assert res.committed and [p for p, _ in ag.puts] == ["season_meta.json", "games_s3.json"]
    saved = ag.puts[0][1]["s3"]
    assert saved["playoff_ids"] == [2] and saved["playoff_labels"] == {"2": "Round 1 G1"} and saved["series"][0]["ids"] == [2]


def test_add_game_meta_failure_keeps_approval():
    ag = make([gm(1, 60, 30)], meta_error=True)
    res = run(ag, "add_game", **_new_game())
    assert not res.committed and res.keep_pending and not ag.puts
