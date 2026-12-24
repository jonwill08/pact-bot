"""Columns that start on their own after an approved game or move: what the writer is given, what's sent back, how many can pile up."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from pactbot import editorial, event_columns as E, llm
from pactbot.agent import ApplyResult, _with_terms
from pactbot.data import League
from pactbot.editorial_facts import article_problems, prompt_for
from tests.test_approvals import make

CFG = llm.AIConfig("anthropic", "test-key", "claude-test", llm.ANTHROPIC_URL, "Claude")
AVERAGES = {"gp": 14, "reb": 3, "ast": 2}


def line(p, pts, fg="6/12", **kw):
    return {"p": p, "g": "B", "pts": pts, "reb": 2, "ast": 1, "stl": 0, "blk": 0, "to": 1, "fg": fg, "tp": "1/3", "ft": "0/0", **kw}


def box(i, a, b, playoff=False, label="Game 1"):
    return {"id": i, "label": label, "playoff": playoff, "sides": [
        {"team": "Team Champ", "pts": a, "players": [line("Star", 24), line("Ace", 12), line("Hidden1", 30)]},
        {"team": "Team Demo", "pts": b, "players": [line("DemoGuard", 21), line("Brick", 2, "1/9"), line("Mate", 8, "3/6")]}]}


@pytest.fixture
def league():
    lg = League()
    last = [box(1, 60, 50, True, "Final G1"), box(2, 50, 60, label="Game 2")]
    lg.raw = {"current_season": "3", "recording_season": "4", "aliases": {}, "hidden": {"Hidden1": True}, "transactions": [], "seasons": {
        "3": {"games": last, "champion": "Team Champ", "captains": {"Team Champ": "Star", "Team Demo": "Mate"},
              "standings": [{"team": "Team Champ", "w": 10, "l": 4}, {"team": "Team Demo", "w": 9, "l": 5}],
              "series": [{"round": "Final · Champ vs Demo", "a": "Team Champ", "b": "Team Demo", "wa": 3, "wb": 2}],
              "players": [{"player": "Star", "team": "Team Champ", "pts": 17.5, **AVERAGES}, {"player": "DemoGuard", "team": "Team Demo", "pts": 15.2, **AVERAGES},
                          {"player": "Hidden1", "team": "Team Champ", "pts": 22.2, **AVERAGES}],
              "awards": [{"award": "MVP", "players": ["Star"]}]},
        "4": {"games": []}},
        "contracts_s4": [{"team": "Team Champ", "rows": [["Ace", "Ace", "1 yr", 1, "", ""]]}, {"team": "Team Demo", "rows": [["DemoGuard", "DemoGuard", "2 yrs", 2, "", ""]]}]}
    return lg


def game_notes(league, game, games=None):
    return E.game_facts(league, {"season": "s4", "game": game, "games": games or [game]})


def test_the_notebook_for_a_game_is_a_few_plain_sentences(league):
    facts = game_notes(league, box(9, 55, 52), [box(8, 40, 50), box(9, 55, 52)])
    text = "\n".join(facts["notes"])
    assert "Team Champ beat Team Demo 55-52 in a regular season game. The margin was 3 points." in text
    assert "Champ are 1-1 this season now." in text
    assert "Star averaged 17.5 points a game for Champ last season and won MVP." in text
    assert "Brick had 2 points on 1 of 9 shots." in text
    assert "Champ are the defending champions" in text and "Demo lost Season 3 one win short of the title, to Champ." in text
    assert "Hidden1" not in text and "game_score" not in text and "{" not in text
    system, user = prompt_for("reporter", facts)
    assert "Tess Harlan" in system and "No quotation marks" in system and "never treat" in system.lower()
    assert "FACTS" in user and "related_players" not in user


def test_a_move_is_told_with_who_they_are_and_never_the_log_note(league):
    asked = [{"kind": "sign", "team": "Team Demo", "player": "Star", "years": 2, "option": "player"},
             {"kind": "trade", "teams": ["Team Demo", "Team Champ"], "pieces": [{"player": "DemoGuard", "from": "Team Demo", "to": "Team Champ"},
                                                                                  {"player": "Ace", "from": "Team Champ", "to": "Team Demo"}]}]
    sign = _with_terms({"type": "Signed", "team": "Team Demo", "who": ["Star"], "note": "2 yrs + PO. Shown on the 1:44 PM update."}, asked)
    text = "\n".join(E.move_facts(league, {"season": "s4", "moves": [sign]})["notes"])
    assert "Team Demo signed Star on a 2-year deal with a player option." in text
    assert "won MVP" in text and "Also on Demo: DemoGuard." in text and "1:44" not in text and "yrs" not in text
    trade = _with_terms({"type": "Trade", "team": "Team Demo", "who": ["DemoGuard"], "note": "Trade."}, asked)
    facts = E.move_facts(league, {"season": "s4", "moves": [trade]})
    assert facts["notes"][0] == "It was a trade. Champ got DemoGuard, and Demo got Ace."
    assert facts["related_teams"] == ["Team Champ", "Team Demo"] and facts["related_players"] == ["Ace", "DemoGuard"]


def test_a_second_look_at_the_same_game_is_the_same_story(league):
    first = game_notes(league, box(9, 55, 52))
    league.raw["seasons"]["3"]["awards"] = []
    assert game_notes(league, box(9, 55, 52))["hash"] == first["hash"]


def test_what_gets_sent_back(league):
    facts = game_notes(league, box(9, 55, 52))

    def wrong(text):
        return article_problems(text, facts, "reporter")
    assert not wrong("DemoGuard had 21 points and Demo still lost, because Star had 24 points.")
    assert wrong("DemoGuard had 24 points.") and wrong("Star had 41 points.") and wrong("Champ won 58-52.")
    assert wrong('"We wanted it," Star said.') and wrong("Champ came back in the fourth quarter.")
    assert wrong("Champ collapsed in the Final last season.")
    assert not wrong("Demo fell short in the Final last season.")


GOOD = {"headline": "Star would not let Champ lose", "dek": "Demo had the better story for most of the night.", "paragraphs": [
    "Star has a trophy from last season and played like somebody still wants it back.",
    "DemoGuard answered with 21 points, and it was almost enough.",
    "It was not enough because nobody else on Demo could make a shot. Brick will want this one forgotten.",
    "Champ won the title last year. Nobody has given them a reason to hand it over."]}


def replies(monkeypatch, *drafts):
    asked, left = [], list(drafts)

    async def complete(http, cfg, system, user, max_tokens=16000, effort="medium", job=""):
        asked.append((user, effort))
        return json.dumps(left.pop(0) if len(left) > 1 else left[0])
    monkeypatch.setattr(llm, "complete_text", complete)
    return asked


def test_the_writer_writes_the_whole_article_and_a_wrong_number_goes_back(league, monkeypatch):
    bad = {**GOOD, "paragraphs": [GOOD["paragraphs"][0], "DemoGuard answered with 44 points.", *GOOD["paragraphs"][2:]]}
    asked = replies(monkeypatch, bad, GOOD)
    got = asyncio.run(editorial.narrate("reporter", game_notes(league, box(9, 55, 52)), cfg=CFG, require_ai=True))
    assert got["headline"] == GOOD["headline"]
    assert [p["text"] for p in got["paragraphs"]][:4] == GOOD["paragraphs"]
    assert len(asked) == 2 and "44" in asked[1][0].split("FIX THESE")[1] and asked[0][1] == "low"


class Store:
    rows: list = []

    def __init__(self):
        self.db = SimpleNamespace(configured=True)

    async def setting(self, key, default):
        return {"enabled": True}

    async def count_today(self):
        return len(self.rows)

    async def automatic_today(self):
        return len(self.rows)

    async def find_article(self, journalist_id, fact_hash):
        return next((r for r in self.rows if (r["journalist_id"], r["fact_hash"]) == (journalist_id, fact_hash)), None)

    async def insert_article(self, row):
        self.rows.append(row)
        return row["slug"]


@pytest.fixture
def desk(monkeypatch):
    Store.rows = []
    monkeypatch.setattr(editorial, "EditorialStore", Store)
    monkeypatch.setattr(editorial, "_EVENT_LOCK", asyncio.Lock())
    monkeypatch.setattr(editorial, "_GENERATION_LOCK", asyncio.Lock())
    for k, v in {"EDITORIAL_AUTO_GENERATE": "1", "ANTHROPIC_API_KEY": "test-key"}.items():
        monkeypatch.setenv(k, v)
    return Store.rows


def approve(league, change, done):
    ag, _ = make()
    ag.league = league
    asyncio.run(ag._editorial_after(change, done))


def test_a_batch_of_games_starts_one_story_about_the_best_one(league, desk, monkeypatch):
    replies(monkeypatch, GOOD)
    games = [box(11, 70, 40), box(12, 55, 52), box(13, 60, 50)]
    approve(league, {"kind": "add_games"}, ApplyResult("ok", committed=True, games=games))
    assert [(r["desk"], r["status"], r["related_games"] or r["source_event_ids"]) for r in desk] == [("reporter", "review", ["game:s4:12"])]
    approve(league, {"kind": "add_games"}, ApplyResult("ok", committed=True, games=games))
    assert len(desk) == 1
    approve(league, {"kind": "add_games", "backfill": True}, ApplyResult("ok", committed=True, games=[box(20, 55, 52)]))
    approve(league, {"kind": "add_games"}, ApplyResult("nothing saved", games=[box(21, 55, 52)]))
    assert len(desk) == 1
    assert E.pick_game([box(1, 51, 50), box(2, 80, 50, True)])["id"] == 2


def test_a_busy_night_leaves_room_for_other_columns(league, desk, monkeypatch):
    replies(monkeypatch, GOOD)

    async def night():
        await asyncio.gather(*(editorial.maybe_after_event("game", {"season": "s4", "game": g, "games": [g]}, league) for g in [box(i, 55, 52) for i in range(30, 37)]))
    asyncio.run(night())
    assert len(desk) == 4 < editorial.max_per_day()


def test_when_the_ai_fails_no_stock_column_is_saved(league, desk, monkeypatch):
    async def down(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(llm, "complete_text", down)
    change = {"kind": "add_game"}, ApplyResult("ok", committed=True, game=box(12, 55, 52))
    approve(league, *change)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    approve(league, *change)
    assert desk == []
