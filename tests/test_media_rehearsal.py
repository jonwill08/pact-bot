"""Pictures and columns with their switches on: problems found by rehearsing them on a copy of the bot and database."""
import asyncio
import io
import json

import httpx
import psycopg
import pytest
from PIL import Image

from pactbot import editorial, llm
from pactbot.data import League
from pactbot.editorial_facts import packet_for_game, packet_for_moves
from pactbot.graphics.templates import render_png, trade_sides
from tests import test_league_moves as L
from tests import test_transactions as T
from tests.test_approvals import game, make, propose, react
from tests.test_editorial_schema import MIG_008
from tests.test_graphics import game as finals
from tests.test_league_schema import LocalPostgres
from tests.test_my_pact_auth import AUTH_STUB, MIG_004, MIG_007

CFG = llm.AIConfig("xai", "test-key", "grok-test", "https://ai.test/v1/messages", "Grok")
GAME = {"id": 401, "label": "Game 1", "date": "Dec 22", **{k: v for k, v in finals().items() if k == "sides"}}


def writer(monkeypatch, *paragraphs):
    async def complete(http, cfg, system, user, max_tokens=1800, effort=None):
        return json.dumps({"headline": "x", "dek": "y", "paragraphs": [{"kind": "opinion", "text": t} for t in paragraphs]})
    monkeypatch.setattr(llm, "complete_text", complete)


def opinions(article):
    return [p["text"] for p in article["paragraphs"] if p["kind"] == "opinion"]


def test_one_bad_line_does_not_cost_the_column_its_voice(monkeypatch):
    facts = packet_for_game(GAME, "s4", 1)
    writer(monkeypatch, "Cut brought poor shooting and worse excuses.", "Season 4 starts with a statement.",
           "They scored 99 in the first half.", "Season 9 will remember this.", "Ace was a passenger.")
    got = asyncio.run(editorial.narrate("hater", facts, cfg=CFG))
    assert opinions(got) == ["Season 4 starts with a statement.", "Ace was a passenger."]
    assert not got.get("grounding_repaired")


def test_automatic_columns_lead_with_the_news():
    recap = editorial.fallback_article("reporter", packet_for_game({**GAME, "label": None}, "s4", 1))
    assert recap["dek"] == "Team Algorithm vs Team Cut · Dec 22"
    assert "JohnnyNoHands 30 pts, 10 reb, 8 ast" in recap["paragraphs"][1]["text"]
    move = {"id": "m1", "d": "Dec 17", "team": "Team Tre", "type": "Signed", "who": ["X-iEatBots-X"],
            "note": "Tre signs X-iEatBots-X to 1 year. Posted in transactions."}
    facts = packet_for_moves([move], "s4", 1)
    signing = asyncio.run(editorial.narrate("insider", facts, cfg=llm.AIConfig("xai", "", "", "", "Grok")))
    assert signing["headline"] == "Tre signs X-iEatBots-X to 1 year."


def test_a_requested_column_is_not_saved_when_the_writer_gives_nothing(monkeypatch):
    facts = packet_for_game(GAME, "s4", 1)

    async def down(*a, **k):
        return ""
    monkeypatch.setattr(llm, "complete_text", down)
    with pytest.raises(ValueError, match="Nothing was saved"):
        asyncio.run(editorial.narrate("reporter", facts, cfg=CFG, require_ai=True))
    assert asyncio.run(editorial.narrate("reporter", facts, cfg=CFG))["paragraphs"]  # local previews keep the facts


def test_fraud_watch_column_uses_the_published_board(monkeypatch):
    raw = {"current_season": "3", "seasons": {"3": {"games": [
        {**GAME, "id": i, "key": f"g{i}", "label": f"Game {i}"} for i in range(5)], "standings": [], "players": [{"player": "Ace"}]}},
        "graphics_data": {"3": {"boards": {"fraud": {"ready": True, "games": 5, "rows": [
            "Ace: Ace averages 22.0 points on Team Cut across 5 games. · Their teams are 0–5."]}}}}}
    monkeypatch.setattr("pactbot.data.League.load", lambda self: setattr(self, "raw", raw))
    facts = asyncio.run(editorial.facts_for_angle("fraud-watch"))
    assert facts["items"] == ["Ace averages 22.0 points on Team Cut across 5 games. Their teams are 0–5."]
    assert facts["related_players"] == ["Ace"]
    writer(monkeypatch, "Ace is a passenger with a jump shot.")
    column = asyncio.run(editorial.narrate("hater", facts, cfg=CFG))
    assert opinions(column) == ["Ace is a passenger with a jump shot."]  # no stock lines next to the real voice
    raw["graphics_data"]["3"]["boards"]["fraud"]["games"] = 4  # out of date: don't print it
    assert "Ace" not in str(asyncio.run(editorial.facts_for_angle("fraud-watch"))["items"])


def capture_files(chan):
    files, send = [], chan.send

    async def keep(text, **kw):
        if kw.get("file"):
            files.append(kw["file"].fp.read())
        return await send(text, **kw)
    chan.send = keep
    return files


def test_an_approved_game_posts_one_picture(monkeypatch):
    monkeypatch.setenv("GRAPHICS_ANNOUNCE", "1")
    ag, chan = make()
    files = capture_files(chan)
    propose(ag, [game()])
    asyncio.run(react(ag, "✅"))
    asyncio.run(react(ag, "✅"))
    assert len(files) == 1
    assert Image.open(io.BytesIO(files[0])).size[0] == 1080


def test_an_approved_trade_posts_both_teams_and_drafts_a_column(monkeypatch):
    monkeypatch.setenv("GRAPHICS_ANNOUNCE", "1")
    monkeypatch.setenv("EDITORIAL_AUTO_GENERATE", "1")
    monkeypatch.setenv("AI_PROVIDER", "xai")
    monkeypatch.setenv("XAI_API_KEY", "test-key")
    writer(monkeypatch, "Demo wanted a different look.", "DemoGuard is on Champ now.", "Somebody has to replace that.")
    drawn = []
    monkeypatch.setattr("pactbot.graphics_post.render_png", lambda p: drawn.append(p) or render_png(p))
    trade = {"kind": "trade", "teams": ["Team Demo", "Team Champ"],
             "pieces": [{"player": "DemoGuard", "from": "Team Demo", "to": "Team Champ"}]}
    with LocalPostgres() as db:
        L.apply_schema(db.uri)
        with psycopg.connect(db.uri, autocommit=True) as conn:
            for role in ("anon", "authenticated", "service_role"):
                conn.execute(f"DO $$ BEGIN CREATE ROLE {role}; EXCEPTION WHEN duplicate_object THEN NULL; END $$")
            for sql in (AUTH_STUB, MIG_004, MIG_007, MIG_008):
                conn.execute(sql)
            conn.execute("UPDATE pact_private.editorial_settings SET value='{\"enabled\": true}' WHERE key='auto_generate'")
        L.enable_db(monkeypatch, db.uri)
        monkeypatch.setenv("PACT_DATABASE_URL", db.uri)
        ag, chan = L.make_agent(db.uri)
        raw, ag.league = ag.league.raw, League()
        ag.league.raw = raw
        files = capture_files(chan)
        _, mid = L.post_sign(ag, chan, [json.dumps({"moves": [trade]})], text="Demo trades DemoGuard to Champ")

        async def approve():
            await T.react(ag, mid, "✅")
            await asyncio.gather(*(t for t in asyncio.all_tasks() if t is not asyncio.current_task()))
        asyncio.run(approve())
        with psycopg.connect(db.uri) as conn:
            rows = conn.execute("SELECT desk, status, body FROM pact_private.editorial_articles").fetchall()
        assert asyncio.run(editorial.EditorialStore().automatic_today()) == 1
    assert len(files) == 1 and drawn[0]["teams"] == ["Team Demo", "Team Champ"], chan.sent + chan.edits
    assert trade_sides(drawn[0]) == [("Team Demo", []), ("Team Champ", ["DemoGuard"])]
    assert [(d, s) for d, s, _ in rows] == [("insider", "review")]
    assert "Demo wanted a different look." in rows[0][2]


def test_the_writer_gets_time_and_room_to_reason(monkeypatch):
    """Grok took longer than the old 45 seconds on the first live column, three times in a row."""
    seen = {}

    async def refused(http, cfg, system, user, max_tokens, effort):
        seen["effort"] = effort
    monkeypatch.setattr(llm, "_complete_with_effort", refused)

    async def post(http, cfg, body):
        seen.update(timeout=http.timeout.read, max_tokens=body["max_tokens"])
        reply = {"paragraphs": [{"kind": "opinion", "text": "Ace was a passenger."}]}
        return httpx.Response(200, json={"stop_reason": "end_turn", "content": [
            {"type": "thinking", "thinking": "..."}, {"type": "text", "text": json.dumps(reply)}]})
    monkeypatch.setattr(llm, "post_with_retry", post)
    got = asyncio.run(editorial.narrate("hater", packet_for_game(GAME, "s4", 1), cfg=CFG, require_ai=True))
    assert "Ace was a passenger." in opinions(got)
    assert seen["timeout"] >= 600 and seen["effort"] == "medium" and seen["max_tokens"] >= 4000


def test_every_voice_is_told_what_the_filter_throws_away():
    """A rule the writer isn't told about silently costs the column its paragraphs."""
    from pactbot.editorial_facts import FORBIDDEN_HINTS, HATER_OFF_LIMITS, prompt_for
    from pactbot.journalists import JOURNALISTS
    for j in JOURNALISTS:
        system, user = prompt_for(j["desk"], packet_for_game(GAME, "s4", 1))
        assert j["name"] in system and "FACTS" in user
        assert "No digits" in system and "No quotation marks" in system
        assert all(w in system for w in FORBIDDEN_HINTS)
        assert (", ".join(HATER_OFF_LIMITS) in system) == (j["desk"] == "hater")


SEASON3 = {
    "champion": "Team Algorithm",
    "standings": [{"team": "Team Algorithm", "w": 10, "l": 4}, {"team": "Team Vee", "w": 9, "l": 5}],
    "players": [{"player": "JohnnyNoHands", "team": "Team Algorithm", "gp": 14, "pts": 13.5, "reb": 5, "ast": 3},
                {"player": "IvFlight", "team": "Team Vee", "gp": 14, "pts": 10.6, "reb": 1.4, "ast": 5.1}],
    "po_players": [{"player": "IvFlight", "team": "Team Vee", "gp": 7, "pts": 10.9}],
    "awards": [{"award": "MVP", "players": ["JohnnyNoHands"], "note": "47 points"}],
}


def test_most_to_prove_hands_the_writer_real_season_3_facts(monkeypatch):
    from pactbot.editorial_facts import season4_offseason_packets
    sheets = [{"team": "Team Algorithm", "rows": [["JohnnyNoHands", "JohnnyNoHands", "2 yrs", 3]]},
              {"team": "Team EJ", "rows": [["IvFlight", "IvFlight", "2 yrs", 3]]}]

    def packet(season3):
        return next(p for p in season4_offseason_packets([], sheets, [], season3=season3) if p["angle"] == "most-to-prove")
    facts = packet(SEASON3)
    flight = facts["season3"]["IvFlight"]
    assert (flight["team"], flight["team_record"], flight["season4_team"]) == ("Team Vee", "9-5", "Team EJ")
    assert flight["playoffs"]["points"] == 10.9 and not flight["won_title"]
    assert facts["season3"]["JohnnyNoHands"]["awards"] == ["MVP"] and facts["season3"]["JohnnyNoHands"]["won_title"]
    assert facts["hash"] != packet(None)["hash"]  # so the thin draft doesn't block a new one

    writer(monkeypatch, "IvFlight left a contender and brought the turnovers along. JohnnyNoHands has the trophies.")
    column = asyncio.run(editorial.narrate("hater", facts, cfg=CFG, require_ai=True))
    text = " ".join(p["text"] for p in column["paragraphs"])
    assert "13.5 points, 5 rebounds and 3 assists in 14 games. Awards: MVP. Season 4 deal: Team Algorithm, 2 yrs." in text
    assert "games logged: 0" not in text and len(opinions(column)) == 1
