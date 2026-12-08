"""Offline tests: league data helpers, embeds, and the MCP endpoint (no Discord connection needed).

Run: python -m pytest -q   (or: python tests/test_bot.py)
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pactbot.data import League  # noqa: E402

league = League()
league.load()


def test_resolve_aliases_and_typos():
    assert league.resolve("Jonny Boy") == "omgimsobricked"
    assert league.resolve("flight") == "IvFlight"
    assert league.resolve("casper") == "B Evans 4"
    assert league.resolve("slummy") == "Slummyy20"
    assert league.resolve("nobody-here-xyz") is None


def test_season1_numbers():
    p = league.player_line("IICertifiedII", "1")
    assert p["gp"] == 10 and abs(p["pts"] - 19.0) < 0.05
    assert league.rank("IICertifiedII", "pts", "1") == (1, 25)
    assert league.leaders("pts", "1")[0]["player"] == "IICertifiedII"
    assert [t["team"] for t in league.standings("1")][:2] == ["Team Vee", "Team Tone"]


def test_awards_draft_rosters():
    assert "S1 MVP" in league.awards_for("IvFlight")
    assert league.draft_for("omgimsobricked") == "S1 pick 4 (round 1) by Team Ahmad"
    assert league.current_team("CashoutAC") == "Team Vee"
    assert league.current == "3" and len(league.games("3")) > 0


def test_boxscore_lookup():
    g = league.find_game("Finals G2", "1")
    assert g and {s["team"] for s in g["sides"]} == {"Team Tone", "Team Ahmad"}


def test_stats_embed_falls_back_to_last_season():
    from pactbot.commands import stats_embed
    e = stats_embed(league, "omgimsobricked", None, "https://example.com")
    assert e.description.startswith("Season 3")
    assert any("Regular season" in f.name for f in e.fields)


def test_mcp_endpoint_lists_tools():
    import httpx

    from pactbot.mcp_server import build

    class FakeClient:
        def get_guild(self, _):
            return None

    app = build(FakeClient(), 1, league, "s3cret").streamable_http_app()

    async def go():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
                h = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
                init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
                r = await c.post("/s3cret/mcp", json=init, headers=h)
                assert r.status_code == 200, r.text
                r = await c.post("/s3cret/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=h)
                body = r.text
                data = json.loads(body.split("data: ", 1)[1]) if body.startswith("event") else r.json()
                names = {t["name"] for t in data["result"]["tools"]}
                assert names == {"list_channels", "read_messages", "get_image", "league_snapshot"}, names
                r = await c.post("/wrong/mcp", json=init, headers=h)
                assert r.status_code == 404

    asyncio.run(go())


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
