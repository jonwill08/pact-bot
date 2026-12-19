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
