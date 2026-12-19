"""B3 database-backed moves behind a disabled switch. Disposable local Postgres only."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

from pactbot import moves as M
from pactbot.agent import Agent
from pactbot.league_moves_db import (
    apply_database_moves,
    database_moves_enabled,
    require_local_league_database,
    retry_league_notifications,
)
from pactbot.league_import import ImportError_, require_local_database
from tests.state_fakes import MemoryState
from tests.test_league_schema import LocalPostgres
from tests import test_transactions as T

ROOT = Path(__file__).resolve().parents[1]
MIG_001 = (ROOT / "migrations/001_bot_state.sql").read_text()
MIG_002 = (ROOT / "migrations/002_league_schema.sql").read_text()
MIG_003 = (ROOT / "migrations/003_database_moves.sql").read_text()
MIG_003_DOWN = (ROOT / "migrations/003_database_moves_rollback.sql").read_text()

SIGN_DEMO = json.dumps({"moves": [{
    "kind": "sign", "team": "Team Demo", "player": "FreeOne", "years": 1, "reserve": True,
}]})
SIGN_CHAMP = json.dumps({"moves": [{
    "kind": "sign", "team": "Team Champ", "player": "FreeOne", "years": 1, "reserve": True,
}]})
SIGN_WARN = json.dumps({"moves": [{
    "kind": "sign", "team": "Team Demo", "player": "FreeOne", "years": 11, "reserve": True,
}]})
FIXED = json.dumps({"moves": [{
    "kind": "sign", "team": "Team Demo", "player": "FreeOne", "years": 2,
}]})


def apply_schema(uri):
    with psycopg.connect(uri, autocommit=True) as conn:
        conn.execute(MIG_001)
        conn.execute(MIG_002)
        conn.execute(MIG_003)
        seed(conn)


def seed(conn):
    conn.execute(
        "INSERT INTO pact_private.players(player_id, gamertag, display_name) VALUES "
        "('p-demo', 'DemoGuard', 'DemoGuard'), ('p-champ', 'ChampCap', 'ChampCap'), "
        "('p-free', 'FreeOne', 'FreeOne'), ('p-cap', 'DemoCap', 'DemoCap')"
    )
    conn.execute("INSERT INTO pact_private.teams(team_id, name) VALUES ('team-demo', 'Team Demo'), ('team-champ', 'Team Champ')")
    conn.execute(
        "INSERT INTO pact_private.seasons(season, status, published, schema_version, revision) "
        "VALUES ('s4', 'offseason', true, 1, 0)"
    )
    conn.execute(
        "INSERT INTO pact_private.team_seasons"
        "(season, team_id, name, cap, used, captain_player_id, captain_gamertag) VALUES "
        "('s4', 'team-demo', 'Team Demo', 12, 2, 'p-cap', 'DemoCap'), "
        "('s4', 'team-champ', 'Team Champ', 12, 0, 'p-champ', 'ChampCap')"
    )
    conn.execute(
        "INSERT INTO pact_private.contracts("
        "contract_id, season, player_id, team_id, years_left, status, roster_status"
        ") VALUES ('s4:p-demo', 's4', 'p-demo', 'team-demo', 2, 'active', 'roster')"
    )
    conn.execute(
        "INSERT INTO pact_private.availability(season, player_id, status) VALUES "
        "('s4', 'p-demo', 'signed'), ('s4', 'p-champ', 'signed'), "
        "('s4', 'p-cap', 'signed'), ('s4', 'p-free', 'available')"
    )
    conn.execute("SELECT pact_private.publish_league_snapshot('s4')")


def counts(uri):
    with psycopg.connect(uri) as conn:
        revision = conn.execute("SELECT revision FROM pact_private.seasons WHERE season='s4'").fetchone()[0]
        applied = conn.execute("SELECT count(*) FROM pact_private.applied_moves WHERE season='s4'").fetchone()[0]
        signed = conn.execute(
            "SELECT team_id, status FROM pact_private.contracts WHERE player_id='p-free'"
        ).fetchone()
        used = dict(conn.execute("SELECT team_id, used FROM pact_private.team_seasons WHERE season='s4'").fetchall())
        avail = conn.execute("SELECT status FROM pact_private.availability WHERE player_id='p-free'").fetchone()[0]
        outbox = conn.execute(
            "SELECT revision, delivered_at IS NOT NULL, delivery_attempts FROM pact_private.league_outbox "
            "WHERE season='s4' ORDER BY revision"
        ).fetchall()
        snapshot = conn.execute("SELECT revision FROM public.league_snapshots WHERE season='s4'").fetchone()[0]
        return {
            "revision": revision,
            "applied": applied,
            "signed": signed,
            "used": used,
            "avail": avail,
            "outbox": outbox,
            "snapshot": snapshot,
        }


def enable_db(monkeypatch, uri):
    monkeypatch.setenv("PACT_DATABASE_MOVES", "1")
    monkeypatch.setenv("PACT_LEAGUE_DATABASE_URL", uri)
    monkeypatch.setenv("PACT_LEAGUE_SEASON", "s4")
    monkeypatch.delenv("PACT_DATABASE_URL", raising=False)


def make_agent(uri):
    chan = T.Chan()
    league = SimpleNamespace(raw={"seasons": {}, "aliases": {}}, current="4", games=lambda *a: [],
                             standings=lambda *a: [], all_players=lambda: ["FreeOne", "DemoGuard"])
    ag = Agent(T.Client(chan), league)
    ag.gh_token = ""
    ag.state = MemoryState()
    ag.puts = []

    async def _gh(method, path, **kw):
        ag.puts.append((method, path))
        raise AssertionError("GitHub league writer must stay unused while the database switch is on")

    ag._gh = _gh
    return ag, chan


def watcher(ag, replies):
    return T.watcher(ag, replies, [])


def post_sign(ag, chan, replies, text="Demo signs FreeOne, 1 yr reserve"):
    w = watcher(ag, replies)
    asyncio.run(w.on_message(T.Msg(chan, text)))
    return w, next(iter(ag.pending))


def test_switch_defaults_off_and_github_stays_the_writer(monkeypatch):
    monkeypatch.delenv("PACT_DATABASE_MOVES", raising=False)
    assert database_moves_enabled() is False
    assert database_moves_enabled({"PACT_DATABASE_MOVES": "0"}) is False
    ag, chan = T.make()
    w = T.watcher(ag, [T.SIGN_REPLY], [])
    asyncio.run(w.on_message(T.Msg(chan, "Mace signs Gucci, 1 yr reserve")))
    mid = next(iter(ag.pending))
    asyncio.run(T.react(ag, mid, "✅"))
    assert len(ag.puts) == 1


def test_refuses_non_local_league_database():
    with pytest.raises(Exception, match="non-local"):
        require_local_league_database("postgresql://example.supabase.co/postgres")
    with pytest.raises(ImportError_):
        require_local_database("postgresql://example.supabase.co/postgres")


def test_production_league_writes_stay_closed_without_owner_open(monkeypatch):
    prod = "postgresql://owner@db.feysahzjwqfyeaqbvojo.supabase.co:5432/postgres"
    monkeypatch.delenv("PACT_ALLOW_PRODUCTION_LEAGUE_WRITES", raising=False)
    with pytest.raises(Exception, match="non-local"):
        require_local_league_database(prod)
    monkeypatch.setenv("PACT_ALLOW_PRODUCTION_LEAGUE_WRITES", "1")
    with pytest.raises(Exception, match="non-local"):
        require_local_league_database("postgresql://owner@db.example.supabase.co:5432/postgres")
    require_local_league_database(prod)
    require_local_league_database("postgresql://pact@127.0.0.1:5432/pact")


def test_database_signing_updates_roster_budget_snapshot_and_outbox(monkeypatch):
    with LocalPostgres() as pg:
        apply_schema(pg.uri)
        enable_db(monkeypatch, pg.uri)
        ag, chan = make_agent(pg.uri)
        _, mid = post_sign(ag, chan, [SIGN_DEMO])
        asyncio.run(T.react(ag, mid, "✅"))
        got = counts(pg.uri)
        assert got["signed"] == ("team-demo", "reserve")
        assert got["avail"] == "signed"
        assert got["used"]["team-demo"] == 3
        assert got["revision"] == got["snapshot"] == 2
        assert got["applied"] == 1
        assert got["outbox"][-1][0] == 2
        assert not ag.puts
        assert mid not in ag.pending


def test_two_competing_claims_need_a_fresh_approval(monkeypatch):
    with LocalPostgres() as pg:
        apply_schema(pg.uri)
        enable_db(monkeypatch, pg.uri)
        ag, chan = make_agent(pg.uri)
        w = watcher(ag, [SIGN_DEMO, SIGN_CHAMP])
        asyncio.run(w.on_message(T.Msg(chan, "Demo signs FreeOne, 1 yr reserve")))
        asyncio.run(w.on_message(T.Msg(chan, "Champ signs FreeOne, 1 yr reserve")))
        first, second = list(ag.pending)
        asyncio.run(T.react(ag, first, "✅"))
        asyncio.run(T.react(ag, second, "✅"))
        got = counts(pg.uri)
        assert got["signed"][0] == "team-demo"
        assert got["applied"] == 1
        assert second not in ag.pending
        fresh, = ag.pending
        assert fresh != second
        assert "Facts changed" in chan.sent[-1]
        asyncio.run(T.react(ag, second, "✅"))
        assert counts(pg.uri)["applied"] == 1
        # Commissioner discretion: a fresh ✅ on the rewritten preview can still save.
        asyncio.run(T.react(ag, fresh, "✅"))
        after = counts(pg.uri)
        assert after["applied"] == 2
        assert after["signed"][0] == "team-champ"
        assert after["used"]["team-demo"] == 2
        assert after["used"]["team-champ"] == 1


def test_cancellation_writes_nothing(monkeypatch):
    with LocalPostgres() as pg:
        apply_schema(pg.uri)
        enable_db(monkeypatch, pg.uri)
        before = counts(pg.uri)
        ag, chan = make_agent(pg.uri)
        _, mid = post_sign(ag, chan, [SIGN_DEMO])
        asyncio.run(T.react(ag, mid, "❌"))
        after = counts(pg.uri)
        assert mid not in ag.pending
        assert after["revision"] == before["revision"]
        assert after["applied"] == before["applied"]
        assert after["signed"] is None
        asyncio.run(T.react(ag, mid, "✅"))
        assert counts(pg.uri)["applied"] == before["applied"]


def test_replay_after_restart_does_not_apply_twice(monkeypatch):
    with LocalPostgres() as pg:
        apply_schema(pg.uri)
        enable_db(monkeypatch, pg.uri)
        ag, chan = make_agent(pg.uri)
        _, mid = post_sign(ag, chan, [SIGN_DEMO])
        change = dict(ag.pending[mid])
        change["args"] = dict(change["args"])
        asyncio.run(T.react(ag, mid, "✅"))
        first = counts(pg.uri)
        ag.pending[mid] = change
        ag._completed.clear()
        asyncio.run(T.react(ag, mid, "✅"))
        second = counts(pg.uri)
        assert first["revision"] == second["revision"]
        assert second["applied"] == 1
        assert "Already saved" in chan.edits[-1]


def test_failed_commit_rolls_back_contract_and_budget(monkeypatch):
    with LocalPostgres() as pg:
        apply_schema(pg.uri)
        enable_db(monkeypatch, pg.uri)
        before = counts(pg.uri)
        ag, chan = make_agent(pg.uri)
        _, mid = post_sign(ag, chan, [SIGN_DEMO])
        ag.league_fail_after = "contract"
        asyncio.run(T.react(ag, mid, "✅"))
        failed = counts(pg.uri)
        assert mid in ag.pending
        assert failed["revision"] == before["revision"]
        assert failed["applied"] == before["applied"]
        assert failed["signed"] is None
        assert failed["used"] == before["used"]
        assert failed["snapshot"] == before["snapshot"]
        ag.league_fail_after = None
        asyncio.run(T.react(ag, mid, "✅"))
        ok = counts(pg.uri)
        assert ok["applied"] == 1 and ok["signed"][0] == "team-demo"
        assert ok["used"]["team-demo"] == 3


def test_delayed_notifications_retry_without_replaying_the_move(monkeypatch):
    with LocalPostgres() as pg:
        apply_schema(pg.uri)
        enable_db(monkeypatch, pg.uri)
        ag, chan = make_agent(pg.uri)
        _, mid = post_sign(ag, chan, [SIGN_DEMO])

        def boom(_payload):
            raise RuntimeError("notifier down")

        ag.league_notifier = boom
        asyncio.run(T.react(ag, mid, "✅"))
        delayed = counts(pg.uri)
        assert delayed["applied"] == 1
        assert delayed["revision"] == 2
        assert delayed["outbox"][-1][1] is False
        asyncio.run(retry_league_notifications(pg.uri, notifier=boom))
        still = counts(pg.uri)
        assert still["applied"] == 1 and still["revision"] == 2
        assert still["outbox"][-1][1] is False
        delivered = asyncio.run(retry_league_notifications(pg.uri, notifier=lambda payload: None))
        done = counts(pg.uri)
        assert delivered["delivered"] >= 1
        assert done["applied"] == 1 and done["revision"] == 2
        assert done["outbox"][-1][1] is True


def test_warnings_do_not_block_commissioner_approval(monkeypatch):
    with LocalPostgres() as pg:
        apply_schema(pg.uri)
        enable_db(monkeypatch, pg.uri)
        ag, chan = make_agent(pg.uri)
        _, mid = post_sign(ag, chan, [SIGN_WARN], text="Demo signs FreeOne, 11 yr reserve")
        warns = ag.pending[mid]["args"]["warnings"][0]
        assert any("over its cap" in w for w in warns), warns
        asyncio.run(T.react(ag, mid, "✅"))
        got = counts(pg.uri)
        assert got["applied"] == 1
        assert got["used"]["team-demo"] == 13


def test_correction_keeps_a_fresh_discord_message_id(monkeypatch):
    with LocalPostgres() as pg:
        apply_schema(pg.uri)
        enable_db(monkeypatch, pg.uri)
        ag, chan = make_agent(pg.uri)
        w, mid = post_sign(ag, chan, [SIGN_DEMO, FIXED])
        admin = SimpleNamespace(id=2, name="cutcarter", display_name="Cut", bot=False)
        fix = T.Msg(chan, "nah it's 2 years, not a reserve", author=admin,
                    reference=SimpleNamespace(message_id=mid, resolved=None))
        assert asyncio.run(w.on_message(fix)) is True
        assert mid not in ag.pending
        fresh, = ag.pending
        assert fresh != mid
        assert ag.pending[fresh]["args"]["moves"][0]["years"] == 2
        asyncio.run(T.react(ag, mid, "✅"))
        assert counts(pg.uri)["applied"] == 0
        asyncio.run(T.react(ag, fresh, "✅"))
        got = counts(pg.uri)
        assert got["applied"] == 1
        years = None
        with psycopg.connect(pg.uri) as conn:
            years = conn.execute(
                "SELECT years_left FROM pact_private.contracts WHERE player_id='p-free'"
            ).fetchone()[0]
        assert years == 2


def test_wrong_approver_or_changed_terms_do_not_commit(monkeypatch):
    with LocalPostgres() as pg:
        apply_schema(pg.uri)
        enable_db(monkeypatch, pg.uri)
        ag, chan = make_agent(pg.uri)
        _, mid = post_sign(ag, chan, [SIGN_DEMO])
        change = dict(ag.pending[mid])
        change["args"] = dict(change["args"])
        change["message_id"] = mid
        denied = asyncio.run(apply_database_moves(ag, change, ""))
        assert denied.keep_pending and counts(pg.uri)["applied"] == 0
        change["args"]["moves"] = [M.clean_move({
            "kind": "sign", "team": "Team Champ", "player": "FreeOne", "years": 1, "reserve": True,
        })]
        mismatch = asyncio.run(apply_database_moves(ag, change, "cutcarter"))
        assert "terms" in mismatch.message.lower()
        assert counts(pg.uri)["applied"] == 0


def test_rollback_sql_drops_retry_columns_only():
    with LocalPostgres() as pg:
        apply_schema(pg.uri)
        with psycopg.connect(pg.uri, autocommit=True) as conn:
            conn.execute(MIG_003_DOWN)
            cols = [r[0] for r in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='pact_private' AND table_name='league_outbox'"
            )]
            assert "delivery_attempts" not in cols
            assert conn.execute("SELECT count(*) FROM pact_private.bot_state").fetchone()[0] == 0
            assert conn.execute("SELECT season FROM pact_private.seasons WHERE season='s4'").fetchone()[0] == "s4"


def test_confirmed_bench_refunds_tokens_and_survives_another_signing(monkeypatch):
    from pactbot.league_moves_db import load_sheet

    with LocalPostgres() as pg:
        apply_schema(pg.uri)
        enable_db(monkeypatch, pg.uri)
        with psycopg.connect(pg.uri) as conn:
            conn.execute("UPDATE pact_private.contracts SET status='benched', "
                         "roster_status='bench', bench_status='commissioner_benched' "
                         "WHERE player_id='p-demo'")
        sheet = asyncio.run(load_sheet(pg.uri))
        team = M.team_obj(sheet, "Team Demo")
        assert M.limits(team, "DemoCap")["players"] == 0
        assert M.tokens_used(team, "DemoCap") == 0
        ag, chan = make_agent(pg.uri)
        _, mid = post_sign(ag, chan, [SIGN_DEMO])
        asyncio.run(T.react(ag, mid, "✅"))
        assert counts(pg.uri)["used"]["team-demo"] == 1
        with psycopg.connect(pg.uri) as conn:
            assert conn.execute(
                "SELECT status, roster_status, bench_status, years_left "
                "FROM pact_private.contracts WHERE player_id='p-demo'"
            ).fetchone() == ("benched", "bench", "commissioner_benched", 2)
