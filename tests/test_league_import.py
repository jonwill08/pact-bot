"""B2 dry-run import and rule fixtures. Disposable local Postgres only."""
import json
import shutil
import subprocess
from pathlib import Path

import psycopg
import pytest

from pactbot.league_import import (
    ImportError_,
    comparison_view,
    require_local_database,
    run_import,
    verify_pin,
)
from pactbot.league_rules import evaluate_team
from tests.test_league_schema import LocalPostgres

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tests/fixtures/league_import_source"
RULES = json.loads((ROOT / "tests/fixtures/league_rule_fixtures.json").read_text())
SYNTHETIC_REV = "synthetic-b2-fixture"


def _codes(findings):
    return [item["code"] for item in findings]


def test_rule_fixtures_match_expected_codes():
    for case in RULES["cases"]:
        context = dict(case["context"])
        context["award_names"] = set(context.get("award_names") or [])
        context["box_players"] = set(context.get("box_players") or [])
        findings = evaluate_team(case["team"], context)
        assert _codes(findings) == case["expect_codes"], case["id"]


def test_alias_match_happens_before_rookie_classification():
    case = next(c for c in RULES["cases"] if c["id"] == "alias-before-rookie")
    context = dict(case["context"])
    context["award_names"] = set()
    context["box_players"] = set(context["box_players"])
    codes = _codes(evaluate_team(case["team"], context))
    assert "alias_matched" in codes
    assert "rookie_not_reserve" not in codes
    assert "unverified_identity" not in codes


def test_unmatched_identity_is_not_classified_as_a_rookie():
    case = next(c for c in RULES["cases"] if c["id"] == "unmatched-stays-unverified")
    context = dict(case["context"])
    context["award_names"] = set()
    context["box_players"] = set()
    codes = _codes(evaluate_team(case["team"], context))
    assert "unverified_identity" in codes
    assert "rookie_not_reserve" not in codes


def test_refuses_non_local_database():
    with pytest.raises(ImportError_):
        require_local_database("postgresql://example.supabase.co/postgres")


def test_production_import_stays_closed_without_owner_open(monkeypatch):
    prod = "postgresql://owner@db.feysahzjwqfyeaqbvojo.supabase.co:5432/postgres"
    monkeypatch.delenv("PACT_ALLOW_PRODUCTION_IMPORT", raising=False)
    with pytest.raises(ImportError_, match="non-local"):
        require_local_database(prod)
    with pytest.raises(ImportError_, match="non-local"):
        require_local_database(prod, allow_production_import=True)
    monkeypatch.setenv("PACT_ALLOW_PRODUCTION_IMPORT", "1")
    with pytest.raises(ImportError_, match="non-local"):
        require_local_database(prod)
    with pytest.raises(ImportError_, match="non-local"):
        require_local_database(
            "postgresql://owner@db.example.supabase.co:5432/postgres",
            allow_production_import=True,
        )
    require_local_database(prod, allow_production_import=True)


def test_production_import_refuses_reapplying_migrations(monkeypatch):
    monkeypatch.setenv("PACT_ALLOW_PRODUCTION_IMPORT", "1")
    with pytest.raises(ImportError_, match="must not re-apply migrations"):
        run_import(
            SOURCE,
            SYNTHETIC_REV,
            "postgresql://owner@db.feysahzjwqfyeaqbvojo.supabase.co:5432/postgres",
            apply=True,
            allow_production_import=True,
        )


def test_import_twice_does_not_replay_historical_moves():
    with LocalPostgres() as pg:
        first = run_import(SOURCE, SYNTHETIC_REV, pg.uri, apply=True)
        second = run_import(SOURCE, SYNTHETIC_REV, pg.uri, apply=False)
        assert first["result"]["imported"] is True
        assert second["result"]["imported"] is False
        assert first["counts"] == second["counts"]
        assert first["comparison"] == second["comparison"]
        assert first["counts"]["teams"] == 8
        assert first["counts"]["moves"] == first["counts"]["applied"] == 2
        assert first["snapshot_revision"] == second["snapshot_revision"] == 1
        assert first["comparison"]["transactions"] == ["tx001", "tx002"]

        with psycopg.connect(pg.uri) as conn:
            assert conn.execute(
                "SELECT status FROM pact_private.seasons WHERE season = 's4'"
            ).fetchone() == ("offseason",)
            years = conn.execute(
                "SELECT years_left FROM pact_private.contracts WHERE season = 's4' AND unresolved_flags @> ARRAY['pending_resign']"
            ).fetchone()
            assert years == (1,)
            unverified = conn.execute(
                "SELECT count(*) FROM pact_private.contracts WHERE season = 's4' AND unresolved_flags @> ARRAY['unverified_identity']"
            ).fetchone()[0]
            assert unverified == 1
            pending_option = conn.execute(
                "SELECT count(*) FROM pact_private.contracts WHERE season = 's4' AND unresolved_flags @> ARRAY['pending_prior_option']"
            ).fetchone()[0]
            assert pending_option == 1
            alias = conn.execute(
                "SELECT p.gamertag FROM pact_private.contracts c JOIN pact_private.players p ON p.player_id = c.player_id "
                "WHERE c.season = 's4' AND p.gamertag = 'KnownWing'"
            ).fetchone()
            assert alias == ("KnownWing",)
            # Historical signing was recorded, not applied again: DemoGuard stays at 2 years.
            guard = conn.execute(
                "SELECT c.years_left FROM pact_private.contracts c JOIN pact_private.players p ON p.player_id = c.player_id "
                "WHERE p.gamertag = 'DemoGuard'"
            ).fetchone()
            assert guard == (2,)
            raw = conn.execute("SELECT raw_record FROM pact_private.moves WHERE public_id = 'tx001'").fetchone()[0]
            assert raw["who"] == ["DemoGuard"]
            public = conn.execute(
                "SELECT transactions FROM public.league_snapshots WHERE season = 's4'"
            ).fetchone()[0]
            blob = json.dumps(public)
            assert "raw_record" not in blob
            assert "proposal_id" not in blob


def test_source_view_lists_eight_teams_and_options():
    from pactbot.league_import import build_facts
    facts = build_facts(SOURCE, SYNTHETIC_REV)
    view = comparison_view({
        "teams": facts["teams"],
        "free_agents": facts["free_agents"],
        "transactions": facts["transactions"],
    })
    assert len(view["teams"]) == 8
    champ = next(t for t in view["teams"] if t["name"] == "Team Champ")
    assert champ["options"]
    assert view["free_agents"]


def test_returning_deal_text_stays_pending(tmp_path):
    from pactbot.league_import import build_facts

    source = tmp_path / "source"
    shutil.copytree(SOURCE, source)
    moves_path = source / "league_moves.json"
    moves = json.loads(moves_path.read_text())
    for sheet in moves["CONTRACTS4"]:
        for row in sheet["rows"]:
            if row[1] == "Returner":
                row[2] = "1 yr (back from retirement)"
                row[5] = "Returned to the roster."
    moves_path.write_text(json.dumps(moves))
    facts = build_facts(source, SYNTHETIC_REV)
    row = next(
        contract
        for team in facts["teams"]
        for contract in team["contracts"]
        if contract["gamertag"] == "Returner"
    )
    assert "pending_resign" in row["unresolved"]


def test_pin_rejects_staged_and_unstaged_source_changes(tmp_path):
    source = shutil.copytree(SOURCE, tmp_path / "stats")

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(source), *args], check=True, capture_output=True, text=True,
        ).stdout.strip()

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "Pinned source")
    revision = git("rev-parse", "HEAD")
    (source / "unrelated.txt").write_text("ignored")
    assert verify_pin(source, revision)["league_moves.json"]

    with (source / "league_moves.json").open("a") as file:
        file.write("\n")
    with pytest.raises(ImportError_, match="league_moves.json"):
        verify_pin(source, revision)
    git("add", "league_moves.json")
    with pytest.raises(ImportError_, match="league_moves.json"):
        verify_pin(source, revision)
