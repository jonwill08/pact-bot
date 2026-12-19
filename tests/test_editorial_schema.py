"""Editorial migration on disposable Postgres. Never the production project."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests.test_league_schema import LocalPostgres, connect
from tests.test_my_pact_auth import (
    DISCORD_PLAYER,
    USER_PLAYER,
    apply_auth_stack,
    as_user,
    seed_auth_users,
    seed_links,
)

ROOT = Path(__file__).resolve().parents[1]
MIG_008 = (ROOT / "migrations/008_editorial_articles.sql").read_text()
MIG_008_DOWN = (ROOT / "migrations/008_editorial_articles_rollback.sql").read_text()
SAMPLES = json.loads((ROOT / "pactbot/data/editorial_samples.json").read_text())


def test_editorial_schema_and_rls():
    with LocalPostgres() as pg:
        asyncio.run(exercise(pg.uri))


async def exercise(uri):
    conn = await connect(uri)
    await apply_auth_stack(conn, league=False)
    await seed_auth_users(conn)
    await seed_links(conn)
    await conn.execute(
        "INSERT INTO pact_private.site_admins(discord_id) VALUES (%s) ON CONFLICT DO NOTHING",
        (DISCORD_PLAYER,),
    )
    await conn.execute(MIG_008)

    cur = await conn.execute("SELECT count(*) FROM pact_private.editorial_journalists")
    assert (await cur.fetchone())[0] == 5
    cur = await conn.execute("SELECT value FROM pact_private.editorial_settings WHERE key='auto_publish'")
    assert (await cur.fetchone())[0] == {"enabled": False}

    sample = SAMPLES[0]
    await conn.execute(
        """INSERT INTO pact_private.editorial_articles (
            article_id, slug, journalist_id, season, desk, headline, dek, body, paragraphs,
            related_players, related_teams, related_games, source_event_ids, league_revision,
            sample_size_note, grounding, fact_hash, status, auto_generated
        ) VALUES (
            %s::uuid, %s, %s, %s, %s, %s, %s, %s, %s::jsonb,
            %s, %s, %s, %s, %s, %s, %s::jsonb, %s, 'review', true
        )""",
        (
            sample["article_id"], sample["slug"][:80], sample["journalist_id"], sample["season"], sample["desk"],
            sample["headline"], sample["dek"], sample["body"], json.dumps(sample["paragraphs"]),
            sample.get("related_players") or [], sample.get("related_teams") or [],
            sample.get("related_games") or [], sample.get("source_event_ids") or ["t"],
            sample.get("league_revision"), sample.get("sample_size_note") or "n",
            json.dumps(sample.get("grounding") or {"ok": True}), sample["fact_hash"],
        ),
    )

    await as_user(conn, None, "anon")
    cur = await conn.execute("SELECT public.published_editorial_articles(NULL)")
    assert (await cur.fetchone())[0] == []
    with pytest.raises(Exception):
        await conn.execute("SELECT public.editorial_admin_queue()")

    payload = await _admin_queue(conn)
    assert len(payload) == 1
    slug = payload[0]["id"]
    await as_user(conn, USER_PLAYER)
    cur = await conn.execute("SELECT public.editorial_set_status(%s,'published')", (slug,))
    published = (await cur.fetchone())[0]
    assert published["status"] == "published"
    await conn.execute("RESET ROLE")

    await as_user(conn, None, "anon")
    cur = await conn.execute("SELECT public.published_editorial_articles(%s)", ("s4",))
    vis = (await cur.fetchone())[0]
    assert len(vis) == 1
    assert vis[0]["headline"] == sample["headline"]
    assert vis[0]["authorId"] == sample["journalist_id"]

    await as_user(conn, USER_PLAYER)
    await conn.execute("SELECT public.editorial_set_status(%s,'retracted')", (slug,))
    await conn.execute("RESET ROLE")
    await as_user(conn, None, "anon")
    cur = await conn.execute("SELECT public.published_editorial_articles(NULL)")
    assert (await cur.fetchone())[0] == []
    await conn.execute("RESET ROLE")

    await conn.execute(MIG_008_DOWN)
    cur = await conn.execute("SELECT to_regclass('pact_private.editorial_articles')")
    assert await cur.fetchone() == (None,)
    await conn.close()


async def _admin_queue(conn):
    await as_user(conn, USER_PLAYER)
    try:
        cur = await conn.execute("SELECT public.editorial_admin_queue()")
        return (await cur.fetchone())[0]
    finally:
        await conn.execute("RESET ROLE")


def test_live_drafts_use_database_revision_and_cap(monkeypatch):
    from pactbot import editorial
    from pactbot.editorial_facts import packet_for_moves
    from types import SimpleNamespace

    async def exercise_live(uri):
        conn = await connect(uri)
        await apply_auth_stack(conn)
        await conn.execute(MIG_008)
        await conn.execute("INSERT INTO pact_private.seasons(season,status,published) VALUES ('s4','offseason',true)")
        for i in range(8):
            await conn.execute("INSERT INTO pact_private.teams(team_id,name) VALUES (%s,%s)", (f"t{i}", f"Team {i}"))
            await conn.execute("INSERT INTO pact_private.team_seasons(team_id,season,name,cap,used) VALUES (%s,'s4',%s,12,0)", (f"t{i}", f"Team {i}"))
        await conn.execute("INSERT INTO pact_private.players(player_id,gamertag) VALUES ('p1','LiveFreeAgent')")
        await conn.execute("INSERT INTO pact_private.availability(season,player_id,status) VALUES ('s4','p1','available')")
        await conn.execute("SELECT pact_private.publish_league_snapshot('s4')")
        monkeypatch.setenv("PACT_DATABASE_MOVES", "1")
        monkeypatch.setenv("PACT_LEAGUE_DATABASE_URL", uri)
        monkeypatch.setenv("LEAGUE_DATA_URL", "https://site.test/league.json")
        monkeypatch.setenv("EDITORIAL_AUTO_PUBLISH", "1")  # still only drafts
        monkeypatch.setenv("EDITORIAL_MAX_PER_DAY", "1")

        league = {"recording_season": "4", "seasons": {
            "4": {"status": "not started", "games": []},
            "3": {"champion": "Team Algorithm", "awards": [
                {"award": "MVP", "players": ["JohnnyNoHands"]},
                {"award": "Finals MVP", "players": ["JohnnyNoHands"]}]}}}
        class FakeHTTP:
            async def __aenter__(self): return self
            async def __aexit__(self, *_): pass
            async def get(self, *_a, **_k):
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: league)
        monkeypatch.setattr(editorial.httpx, "AsyncClient", lambda **kwargs: FakeHTTP())
        facts = await editorial.current_offseason_facts("remaining-free-agents")
        assert facts["count"] == 1
        assert facts["league_revision"] == 1
        assert facts["free_agents"][0]["gamertag"] == "LiveFreeAgent"
        store = editorial.EditorialStore(uri)
        calls = []
        async def narrate(desk, packet, **kwargs):
            calls.append(desk)
            return editorial.fallback_article(desk, packet)
        monkeypatch.setattr(editorial, "narrate", narrate)
        row, duplicate = await asyncio.gather(editorial.generate_for_facts("insider", facts, store),
                                             editorial.generate_for_facts("insider", facts, store))
        assert row["status"] == duplicate["status"] == "review"
        assert row["slug"] == duplicate["slug"]
        assert duplicate.get("duplicate") and len(calls) == 1
        with pytest.raises(ValueError, match="daily draft limit"):
            await editorial.generate_for_facts("analyst", facts, store)
        assert len(calls) == 1
        await as_user(conn, None, "anon")
        assert (await (await conn.execute("SELECT public.published_editorial_articles(NULL)")).fetchone())[0] == []
        await conn.execute("RESET ROLE")
        league["seasons"]["4"]["games"].append({"id": 401})
        with pytest.raises(ValueError, match="offseason"):
            await editorial.current_offseason_facts("remaining-free-agents")
        await conn.close()

    with LocalPostgres() as pg:
        asyncio.run(exercise_live(pg.uri))
