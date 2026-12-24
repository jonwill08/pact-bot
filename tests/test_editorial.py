"""Editorial generation, grounding, limits, and failure recovery. No production database."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from pactbot import editorial, journalists, llm
from pactbot.editorial_facts import (
    packet_for_game,
    packet_for_moves,
    season4_offseason_packets,
    validate_article,
)

ROOT = Path(__file__).resolve().parents[1]
SRC = json.loads((ROOT / "pactbot/data/season4_editorial_source.json").read_text())


def test_five_journalists():
    assert len(journalists.JOURNALISTS) == 5
    desks = {j["desk"] for j in journalists.JOURNALISTS}
    assert desks == {"insider", "analyst", "hater", "historian", "reporter"}
    names = {j["name"] for j in journalists.JOURNALISTS}
    assert len(names) == 5
    for j in journalists.public_journalists():
        assert "voice" not in j
        assert j["bio"]


def test_auto_flags_default_off(monkeypatch):
    monkeypatch.delenv("EDITORIAL_AUTO_GENERATE", raising=False)
    monkeypatch.delenv("EDITORIAL_AUTO_PUBLISH", raising=False)
    assert editorial.auto_generate_enabled() is False
    assert editorial.auto_publish_enabled() is False


def test_offseason_packets_cover_requested_angles():
    packets = season4_offseason_packets(SRC["TX"], SRC["CONTRACTS4"], SRC["FREE_AGENTS"])
    angles = {p["angle"] for p in packets}
    assert angles == {
        "algorithm-repeat", "ivflight-trade", "remaining-free-agents",
        "roster-construction", "most-to-prove",
    }
    flight = next(p for p in packets if p["angle"] == "ivflight-trade")
    assert "IvFlight" in flight["move"]["who"]
    assert "IICertifiedII" in flight["move"]["who"]
    fa = next(p for p in packets if p["angle"] == "remaining-free-agents")
    assert fa["count"] == 17
    algo = next(p for p in packets if p["angle"] == "algorithm-repeat")
    assert algo["champion"] == "Team Algorithm"
    assert algo["mvp"] == "JohnnyNoHands"


def test_grounding_rejects_invented_stats_and_quotes():
    facts = packet_for_moves([{
        "d": "Dec 17", "team": "Team EJ", "type": "Trade",
        "who": ["IvFlight"], "note": "Posted trade.",
    }], "s4", 1)
    bad = {
        "headline": "IvFlight averages 40.",
        "dek": "A rumor says Vee wanted out.",
        "paragraphs": [{"kind": "fact", "text": 'Coach said "we had to move him" after an injury.'}],
    }
    errors = validate_article(bad, facts, "insider")
    assert any("ungrounded number 40" in e for e in errors)
    assert any("forbidden" in e for e in errors)
    assert any("quote" in e for e in errors)


def test_hater_cannot_leave_the_court():
    facts = next(p for p in season4_offseason_packets(SRC["TX"], SRC["CONTRACTS4"], SRC["FREE_AGENTS"]) if p["angle"] == "most-to-prove")
    bad = {
        "headline": "IvFlight's family.",
        "dek": facts["sample_size"],
        "paragraphs": [{"kind": "opinion", "text": "His family and job are the story."}],
    }
    assert any("hater left the court" in e for e in validate_article(bad, facts, "hater"))


@pytest.mark.asyncio
async def test_fallback_narration_is_grounded():
    packets = season4_offseason_packets(SRC["TX"], SRC["CONTRACTS4"], SRC["FREE_AGENTS"])
    cfg = llm.AIConfig("anthropic", "", "claude-test", llm.ANTHROPIC_URL, "Claude")
    mapping = {
        "algorithm-repeat": "historian",
        "ivflight-trade": "insider",
        "remaining-free-agents": "insider",
        "roster-construction": "analyst",
        "most-to-prove": "hater",
    }
    for angle, desk in mapping.items():
        draft = await editorial.narrate(desk, next(p for p in packets if p["angle"] == angle), cfg=cfg)
        assert not validate_article(draft, next(p for p in packets if p["angle"] == angle), desk)
        assert draft["headline"]
        assert any(p["kind"] in ("fact", "opinion") for p in draft["paragraphs"])


@pytest.mark.asyncio
async def test_ai_failure_uses_fallback(monkeypatch):
    facts = packet_for_game({
        "id": 1, "key": "g1", "label": "Game 1", "date": "Dec 19", "playoff": False,
        "sides": [
            {"team": "Team Cut", "pts": 60, "players": [{"p": "CashoutAC", "pts": 20, "reb": 4, "ast": 3, "stl": 1, "blk": 0, "to": 1, "fg": "8/16", "tp": "1/4", "ft": "2/2"}]},
            {"team": "Team EJ", "pts": 55, "players": [{"p": "IvFlight", "pts": 18, "reb": 3, "ast": 5, "stl": 0, "blk": 0, "to": 2, "fg": "7/14", "tp": "0/3", "ft": "4/4"}]},
        ],
    }, "s4", 2)
    cfg = llm.AIConfig("anthropic", "k", "claude-test", llm.ANTHROPIC_URL, "Claude")

    async def boom(*_a, **_k):
        raise httpx.TransportError("down")

    monkeypatch.setattr(llm, "complete_text", boom)
    draft = await editorial.narrate("reporter", facts, cfg=cfg)
    assert draft["headline"]
    assert not validate_article(draft, facts, "reporter")


@pytest.mark.asyncio
async def test_after_event_noop_when_auto_generate_off(monkeypatch):
    monkeypatch.delenv("PACT_DATABASE_URL", raising=False)
    monkeypatch.setenv("EDITORIAL_AUTO_GENERATE", "0")
    out = await editorial.maybe_after_event("game", {"game": {"sides": []}})
    assert out == []


@pytest.mark.asyncio
async def test_after_event_swallows_errors(monkeypatch):
    monkeypatch.delenv("PACT_DATABASE_URL", raising=False)
    monkeypatch.setenv("EDITORIAL_AUTO_GENERATE", "1")

    async def boom(*_a, **_k):
        raise RuntimeError("nope")

    monkeypatch.setattr(editorial, "generate_for_facts", boom)
    out = await editorial.maybe_after_event("moves", {"moves": [{"team": "Team Cut", "type": "Signed", "who": ["CashoutAC"], "d": "Dec 17"}]})
    assert out == [] or isinstance(out, list)


@pytest.mark.asyncio
async def test_dedupe_slug_stable():
    facts = packet_for_moves([{
        "d": "Dec 17", "team": "Team EJ", "type": "Trade",
        "who": ["IvFlight", "IICertifiedII"], "note": "Posted.",
    }], "s4", None)
    cfg = llm.AIConfig("anthropic", "", "claude-test", llm.ANTHROPIC_URL, "Claude")
    a = await editorial.generate_for_facts("insider", facts, store=None, cfg=cfg)
    b = await editorial.generate_for_facts("insider", facts, store=None, cfg=cfg)
    assert a["fact_hash"] == b["fact_hash"]
    assert a["journalist_id"] == b["journalist_id"]
    assert a["status"] == "review"


@pytest.mark.asyncio
async def test_season4_sample_set(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    rows = await editorial.draft_season4_samples(SRC["TX"], SRC["CONTRACTS4"], SRC["FREE_AGENTS"])
    desks = {r["desk"] for r in rows}
    assert desks >= {"insider", "analyst", "hater", "historian", "reporter"}
    assert all(r["status"] == "review" for r in rows)
    assert all(r["source_event_ids"] for r in rows)
    assert all(r["sample_size_note"] for r in rows)


@pytest.mark.asyncio
async def test_model_cannot_replace_verified_facts(monkeypatch):
    facts = packet_for_moves([{"id": "tx999", "date": "Dec 19", "team": "Team Cut",
                              "type": "Signed", "who": ["DemoGuard"], "note": "Posted."}], "s4", 2)
    cfg = llm.AIConfig("anthropic", "k", "claude-test", llm.ANTHROPIC_URL, "Claude")
    async def invented(*args, **kwargs):
        return json.dumps({"headline": "DemoGuard signed for 999 years", "dek": "Invented",
                           "paragraphs": [{"kind": "fact", "text": "DemoGuard signed for 999 years."},
                                          {"kind": "opinion", "text": "Interesting roster construction."}]})
    monkeypatch.setattr(llm, "complete_text", invented)
    async with httpx.AsyncClient(trust_env=False) as http:
        row = await editorial.narrate("insider", facts, http=http, cfg=cfg)
    assert "999 years" not in json.dumps(row)
    assert any(p["kind"] == "opinion" for p in row["paragraphs"])


@pytest.mark.asyncio
async def test_http_rejects_client_supplied_facts(monkeypatch):
    from starlette.applications import Starlette
    from pactbot import editorial_http
    async def admin(_request):
        return True
    async def unexpected(*args):
        pytest.fail("Unverified facts reached generation")
    monkeypatch.setattr(editorial_http, "admin_ok", admin)
    monkeypatch.setattr(editorial, "current_offseason_facts", unexpected)
    app = Starlette(routes=editorial_http.routes())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://bot.test", trust_env=False) as http:
        r = await http.post("/editorial/generate", json={"angle": "remaining-free-agents", "free_agents": ["Fake"]})
        assert r.status_code == 400
        r = await http.post("/editorial/generate", json={"kind": "game", "game": {}})
        assert r.status_code == 400
        r = await http.post("/editorial/generate", headers={"Origin": "https://evil.test"}, json={"angle": "remaining-free-agents"})
        assert r.status_code == 403


def test_dedupe_event_ignores_unrelated_revision():
    move = {"id": "tx999", "date": "Dec 19", "team": "Team Cut", "type": "Signed", "who": ["DemoGuard"]}
    assert packet_for_moves([move], "s4", 2)["hash"] == packet_for_moves([move], "s4", 4)["hash"]
