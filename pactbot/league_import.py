"""Dry-run import of one pinned pact-stats revision into a local league database.

Sheets already reflect historical moves. This importer records those transactions as
already applied and does not replay them onto contracts. A second import of the same
pin is a no-op. Local databases only. Does not switch live writers.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

import psycopg

from pactbot.league_rules import (
    DEFAULT_TITLES,
    award_names,
    evaluate_league,
    is_no_trade,
    is_reserve,
    is_returning_expired,
    is_starter,
    option_exercised,
    option_kind,
    resolve_name,
    years_left,
)
from pactbot.moves import GONE, load_moves, norm, parse_tx_date

PINNED_SOURCE_REV = "b18f6d9414564bfaf3762cc4b02673e24397fb5d"
PINNED_SOURCE_REPO = "jonwill08/pact-stats"
SEASON = "s4"
IMPORT_CASE = "import-pin-s4"
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
# Direct database host for production project pact-elite. Pooler hosts stay refused.
PRODUCTION_IMPORT_HOSTS = {"db.feysahzjwqfyeaqbvojo.supabase.co"}
SOURCE_FILES = (
    "league_moves.json",
    "knowledge/aliases.json",
    "tpl.html",
    "games.json",
    "games_s2.json",
    "games_s3.json",
    "games_s4.json",
)
KIND = {
    "Signed": "sign",
    "Waived": "release",
    "Released": "release",
    "Cut": "release",
    "Trade": "trade",
    "Re-signed": "contract_change",
    "Extension": "contract_change",
    "Option": "contract_change",
}
CHAMPION_TEAMS = {
    "s1": "Team Tone",
    "s2": "Team EJ",
    "s3": "Team Algorithm",
}


class ImportError_(Exception):
    pass


def production_import_opened() -> bool:
    return (os.environ.get("PACT_ALLOW_PRODUCTION_IMPORT") or "").strip() == "1"


def require_local_database(url: str, *, allow_production_import: bool = False) -> None:
    if not url:
        raise ImportError_("database URL is required")
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    configured = os.environ.get("PACT_DATABASE_URL") or ""
    if host in LOCAL_HOSTS:
        if configured and url.strip() == configured.strip():
            raise ImportError_("refusing the configured production database URL")
        return
    # Accidental production use stays refused until the owner opens this path
    # with both the CLI flag and PACT_ALLOW_PRODUCTION_IMPORT=1.
    if not allow_production_import or not production_import_opened():
        raise ImportError_("refusing a non-local database")
    if host not in PRODUCTION_IMPORT_HOSTS:
        raise ImportError_("refusing a non-local database")
    # League schema lives on the same project as bot state, so the configured
    # production URL is allowed only after that owner-opened path.


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def source_hashes(source_dir: Path) -> dict[str, str]:
    hashes = {}
    for rel in SOURCE_FILES:
        path = source_dir / rel
        if not path.is_file():
            raise ImportError_(f"pinned source is missing {rel}")
        hashes[rel] = file_sha256(path)
    return hashes


def checkout_revision(source_dir: Path) -> str | None:
    git_dir = source_dir / ".git"
    if not git_dir.exists():
        return None
    result = subprocess.run(
        ["git", "-C", str(source_dir), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    )
    return result.stdout.strip()


def verify_pin(source_dir: Path, source_rev: str) -> dict[str, str]:
    head = checkout_revision(source_dir)
    if head and head != source_rev:
        raise ImportError_("source checkout does not match the pinned revision")
    if not head and source_rev == PINNED_SOURCE_REV:
        raise ImportError_("pinned live source must be a git checkout of the recorded revision")
    hashes = source_hashes(source_dir)
    if head:
        # Compare the actual import bytes against the commit, independent of the index.
        for rel, digest in hashes.items():
            blob = subprocess.run(
                ["git", "-C", str(source_dir), "cat-file", "blob", f"{head}:{rel}"],
                capture_output=True,
            )
            if blob.returncode or hashlib.sha256(blob.stdout).hexdigest() != digest:
                raise ImportError_(f"source file differs from pinned revision: {rel}")
    return hashes


def _extract_const(source: str, name: str):
    marker = f"const {name}="
    start = source.find(marker)
    if start < 0:
        raise ImportError_(f"pinned source is missing {name}")
    i = start + len(marker)
    while i < len(source) and source[i].isspace():
        i += 1
    if i >= len(source) or source[i] not in "[{":
        raise ImportError_(f"could not read {name}")
    opener = source[i]
    closer = "]" if opener == "[" else "}"
    depth = 0
    in_str = None
    escape = False
    for j in range(i, len(source)):
        ch = source[j]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ("'", '"'):
            in_str = ch
            continue
        if ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                literal = source[i:j + 1]
                script = "process.stdout.write(JSON.stringify((" + literal + ")))"
                result = subprocess.run(
                    ["node", "-e", script],
                    check=True, capture_output=True, text=True,
                )
                return json.loads(result.stdout)
    raise ImportError_(f"could not read {name}")


def load_awards(tpl_text: str) -> dict:
    raw = {
        "s1": _extract_const(tpl_text, "AW"),
        "s2": _extract_const(tpl_text, "AW2O"),
        "s3": _extract_const(tpl_text, "AW3O"),
    }
    awards = {}
    for season, rows in raw.items():
        parsed = []
        for row in rows or []:
            if row.get("pending"):
                continue
            players = []
            if row.get("w"):
                players = list(row["w"])
            for player in row.get("players") or []:
                if isinstance(player, (list, tuple)) and player:
                    players.append(player[0])
                elif isinstance(player, str):
                    players.append(player)
            parsed.append({"name": row.get("name"), "players": players, "team": row.get("team")})
        awards[season] = parsed
    return awards


def load_box_players(source_dir: Path) -> set[str]:
    names = set()
    for rel in ("games.json", "games_s2.json", "games_s3.json", "games_s4.json"):
        games = json.loads((source_dir / rel).read_text())
        for game in games or []:
            for side in game.get("sides") or []:
                for player in side.get("players") or []:
                    if player.get("p"):
                        names.add(norm(player["p"]))
    return names


def load_aliases(source_dir: Path) -> dict[str, str]:
    raw = json.loads((source_dir / "knowledge/aliases.json").read_text())
    aliases = raw.get("aliases") if isinstance(raw, dict) and "aliases" in raw else raw
    out = {}
    for alias, tag in (aliases or {}).items():
        if isinstance(tag, str) and tag:
            out[norm(alias)] = tag
    return out


def titles_from_captains(captains: dict) -> dict[str, int]:
    titles = {team: 0 for team in captains}
    for team in CHAMPION_TEAMS.values():
        titles[team] = titles.get(team, 0) + 1
    # Keep the documented default if a champion team is absent from this pin.
    for team, count in DEFAULT_TITLES.items():
        titles.setdefault(team, count)
    return titles


def player_key(gamertag: str | None, display: str, identity: str) -> tuple[str, str, bool]:
    if identity != "unverified" and gamertag:
        key = norm(gamertag)
        return "p" + hashlib.sha256(key.encode()).hexdigest()[:16], gamertag, True
    key = "unverified:" + norm(display or gamertag or "unknown")
    label = display or gamertag or "unknown"
    return "u" + hashlib.sha256(key.encode()).hexdigest()[:16], label, False


def active_row(row: list) -> bool:
    return str(row[0]) not in GONE and "expired" not in str(row[2] or "")


def team_id_for(name: str) -> str:
    return "team-" + norm(name).removeprefix("team")


def build_facts(source_dir: Path, source_rev: str) -> dict:
    hashes = verify_pin(source_dir, source_rev)
    moves = load_moves((source_dir / "league_moves.json").read_text())
    aliases = load_aliases(source_dir)
    awards = load_awards((source_dir / "tpl.html").read_text())
    box_players = load_box_players(source_dir)
    captains = moves.get("CAPT3") or {}
    titles = titles_from_captains(captains)
    book = moves.get("CONTRACTS4") or []
    if len(book) != 8:
        raise ImportError_("pinned source does not have eight Season 4 teams")

    players = {}
    teams = []
    contracts = []
    prior_team = {}
    for sheet in book:
        team_name = sheet["team"]
        tid = team_id_for(team_name)
        captain = captains.get(team_name)
        captain_id = None
        if captain:
            pid, label, verified = player_key(captain, captain, "verified")
            players[pid] = {"player_id": pid, "gamertag": label, "display_name": captain, "verified": verified}
            captain_id = pid
        for row in sheet.get("rows") or []:
            display = row[1] or row[0]
            if not active_row(row):
                resolved, identity = resolve_name(row[0], row[1], aliases)
                pid, label, verified = player_key(resolved, str(display), identity)
                players.setdefault(pid, {
                    "player_id": pid, "gamertag": label, "display_name": row[0], "verified": verified,
                })
                prior_team[pid] = tid
                continue
            resolved, identity = resolve_name(row[0], row[1], aliases)
            pid, label, verified = player_key(resolved, str(row[0]), identity)
            players[pid] = {
                "player_id": pid,
                "gamertag": label,
                "display_name": row[0],
                "verified": verified,
            }
            deal = str(row[2] or "")
            flags = []
            if not verified:
                flags.append("unverified_identity")
            if row[4] in ("warn", "bad"):
                flags.append("sheet_warning")
            if option_exercised(deal) or "option year" in str(row[5] or "").lower():
                flags.append("pending_prior_option")
            note = str(row[5] or "")
            if is_returning_expired(note, deal):
                flags.append("pending_resign")
            reserve = is_reserve(deal)
            contracts.append({
                "contract_id": f"{SEASON}:{pid}",
                "player_id": pid,
                "team_id": tid,
                "team": team_name,
                "display": row[0],
                "gamertag": resolved if verified else None,
                "deal": deal,
                "years_left": years_left(row),
                "status": "reserve" if reserve else "active",
                "option": option_kind(deal),
                "no_trade": is_no_trade(deal),
                "guaranteed_starter": is_starter(deal),
                "reserve": reserve,
                "roster_status": "roster",
                "bench_status": None,
                "note": note,
                "sheet_status": row[4],
                "unresolved": flags,
                "identity": identity,
            })
        teams.append({
            "team_id": tid,
            "team": team_name,
            "name": team_name,
            "cap": sheet.get("cap"),
            "used": sheet.get("used"),
            "captain": captain,
            "captain_player_id": captain_id,
            "note": sheet.get("note"),
            "fix": sheet.get("fix"),
            "contracts": [c for c in contracts if c["team_id"] == tid],
        })

    free_agents = []
    for row in moves.get("FREE_AGENTS") or []:
        display, gamertag, note = row[0], row[1] if len(row) > 1 else None, row[2] if len(row) > 2 else ""
        resolved, identity = resolve_name(display, gamertag, aliases)
        pid, label, verified = player_key(resolved, str(display), identity)
        players.setdefault(pid, {
            "player_id": pid, "gamertag": label, "display_name": display, "verified": verified,
        })
        flags = [] if verified else ["unverified_identity"]
        free_agents.append({
            "player_id": pid,
            "display": display,
            "gamertag": resolved if verified else None,
            "note": note,
            "unresolved": flags,
            "prior_team_id": prior_team.get(pid),
        })

    transactions = []
    ref = dt.date(2026, 12, 18)
    for index, entry in enumerate(moves.get("TX") or [], start=1):
        public_id = f"tx{index:03d}"
        who = entry.get("who") or []
        first = who[0] if len(who) == 1 else None
        pid = None
        if first:
            # Log names are display text. Match an imported player or an alias. Do not treat the log name as a verified gamertag.
            existing = next(
                (p for p in players.values() if norm(p["gamertag"]) == norm(first) or norm(p.get("display_name")) == norm(first)),
                None,
            )
            if existing:
                pid = existing["player_id"]
            else:
                resolved, identity = resolve_name(first, None, aliases)
                if identity == "alias" and resolved:
                    pid, label, verified = player_key(resolved, str(first), identity)
                    players.setdefault(pid, {
                        "player_id": pid,
                        "gamertag": label,
                        "display_name": first,
                        "verified": verified,
                    })
        team_name = entry.get("team")
        tid = team_id_for(team_name) if team_name and team_name != "League" else None
        flags = []
        note = entry.get("note") or ""
        if "disputed" in note.lower() or "pending" in note.lower():
            flags.append("sheet_warning")
        transactions.append({
            "proposal_id": f"import:{source_rev}:{public_id}",
            "public_id": public_id,
            "kind": KIND.get(entry.get("type"), str(entry.get("type") or "note").lower()),
            "player_id": pid,
            "team_id": tid,
            "occurred_on": parse_tx_date(entry.get("d") or "", ref),
            "display_date": entry.get("d"),
            "display": f"{team_name} {entry.get('type')} {', '.join(who)}".strip(),
            "note": note or None,
            "unresolved": flags,
            "raw": entry,
        })

    context = {
        "aliases": aliases,
        "award_names": award_names(awards, aliases),
        "box_players": box_players,
        "titles": titles,
    }
    findings = evaluate_league(teams, context)
    return {
        "source_repo": PINNED_SOURCE_REPO,
        "source_rev": source_rev,
        "hashes": hashes,
        "season": SEASON,
        "players": players,
        "aliases": aliases,
        "teams": teams,
        "contracts": contracts,
        "free_agents": free_agents,
        "transactions": transactions,
        "awards": awards,
        "titles": titles,
        "findings": findings,
        "box_player_count": len(box_players),
    }


def comparison_view(facts_or_snapshot: dict) -> dict:
    """Comparable slice: eight teams, active rows, cap usage, options, free agents, transaction IDs."""
    if "teams" in facts_or_snapshot and facts_or_snapshot["teams"] and "team_id" in facts_or_snapshot["teams"][0]:
        teams = []
        for team in sorted(facts_or_snapshot["teams"], key=lambda t: t["team_id"]):
            active = []
            for row in team.get("contracts") or []:
                active.append({
                    "player_id": row["player_id"],
                    "gamertag": row.get("gamertag"),
                    "display": row.get("display"),
                    "years_left": row.get("years_left"),
                    "option": row.get("option"),
                    "status": row.get("status"),
                    "unresolved": sorted(row.get("unresolved") or []),
                })
            teams.append({
                "id": team["team_id"],
                "name": team["name"],
                "cap": team.get("cap"),
                "used": team.get("used"),
                "captain": team.get("captain"),
                "active": sorted(active, key=lambda r: r["player_id"]),
                "options": sorted(
                    f"{r['player_id']}:{r['option']}" for r in active if r.get("option")
                ),
            })
        free_agents = sorted(f["player_id"] for f in facts_or_snapshot.get("free_agents") or [])
        transactions = [t["public_id"] for t in facts_or_snapshot.get("transactions") or []]
        return {"teams": teams, "free_agents": free_agents, "transactions": transactions}

    # Public snapshot shape.
    teams = []
    contracts = facts_or_snapshot.get("contracts") or []
    for team in sorted(facts_or_snapshot.get("teams") or [], key=lambda t: t["id"]):
        active = []
        for row in contracts:
            if row.get("team_id") != team["id"]:
                continue
            active.append({
                "player_id": row["player_id"],
                "gamertag": row.get("gamertag"),
                "years_left": row.get("years_left"),
                "option": row.get("option"),
                "status": row.get("status"),
                "unresolved": sorted(row.get("unresolved") or []),
            })
        teams.append({
            "id": team["id"],
            "name": team["name"],
            "cap": team.get("cap"),
            "used": team.get("used"),
            "captain": team.get("captain_gamertag"),
            "active": sorted(active, key=lambda r: r["player_id"]),
            "options": sorted(
                f"{r['player_id']}:{r['option']}" for r in active if r.get("option")
            ),
        })
    return {
        "teams": teams,
        "free_agents": sorted(r["player_id"] for r in facts_or_snapshot.get("free_agents") or []),
        "transactions": [r["id"] for r in facts_or_snapshot.get("transactions") or []],
    }


def _connect(url: str, *, allow_production_import: bool = False):
    require_local_database(url, allow_production_import=allow_production_import)
    return psycopg.connect(url, autocommit=False)


def apply_migrations(conn) -> None:
    root = Path(__file__).resolve().parents[1]
    for name in ("001_bot_state.sql", "002_league_schema.sql"):
        conn.execute((root / "migrations" / name).read_text())
    conn.commit()


def _existing_pin(conn) -> str | None:
    row = conn.execute(
        "SELECT private_note FROM pact_private.unresolved_cases WHERE case_id = %s",
        (IMPORT_CASE,),
    ).fetchone()
    return row[0] if row else None


def import_facts(conn, facts: dict) -> dict:
    pin_note = json.dumps({
        "source_repo": facts["source_repo"],
        "source_rev": facts["source_rev"],
        "hashes": facts["hashes"],
    }, sort_keys=True)
    existing = _existing_pin(conn)
    if existing:
        if existing != pin_note:
            raise ImportError_("database already holds a different source pin")
        return {"imported": False, "reason": "same pin already imported"}

    cur = conn.cursor()
    cur.execute(
        "INSERT INTO pact_private.seasons(season, status, published, schema_version, revision) "
        "VALUES (%s, 'offseason', false, 1, 0)",
        (SEASON,),
    )
    for player in facts["players"].values():
        cur.execute(
            "INSERT INTO pact_private.players(player_id, gamertag, display_name) VALUES (%s, %s, %s) "
            "ON CONFLICT (gamertag) DO NOTHING",
            (player["player_id"], player["gamertag"], player.get("display_name")),
        )
        stored = cur.execute(
            "SELECT player_id FROM pact_private.players WHERE gamertag = %s",
            (player["gamertag"],),
        ).fetchone()
        if stored and stored[0] != player["player_id"]:
            raise ImportError_("two player IDs resolved to the same gamertag")
    for alias, tag in facts["aliases"].items():
        match = next((p for p in facts["players"].values() if norm(p["gamertag"]) == norm(tag)), None)
        if not match:
            continue
        cur.execute(
            "INSERT INTO pact_private.player_aliases(alias, alias_norm, player_id) VALUES (%s, %s, %s) "
            "ON CONFLICT (alias) DO NOTHING",
            (alias, alias, match["player_id"]),
        )
    for team in facts["teams"]:
        cur.execute(
            "INSERT INTO pact_private.teams(team_id, name) VALUES (%s, %s) ON CONFLICT (team_id) DO NOTHING",
            (team["team_id"], team["name"]),
        )
        cur.execute(
            "INSERT INTO pact_private.team_seasons"
            "(season, team_id, name, cap, used, captain_player_id, captain_gamertag) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (SEASON, team["team_id"], team["name"], team.get("cap"), team.get("used"),
             team.get("captain_player_id"), team.get("captain")),
        )
    prior = {}
    for agent in facts["free_agents"]:
        if agent.get("prior_team_id"):
            prior[agent["player_id"]] = agent["prior_team_id"]
    for row in facts["contracts"]:
        cur.execute(
            "INSERT INTO pact_private.contracts("
            "contract_id, season, player_id, team_id, years_left, status, option_type, no_trade, "
            "guaranteed_starter, reserve, roster_status, bench_status, prior_team_id, unresolved_flags"
            ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                row["contract_id"], SEASON, row["player_id"], row["team_id"], row.get("years_left"),
                row["status"], row.get("option"), row.get("no_trade"), row.get("guaranteed_starter"),
                row.get("reserve"), row.get("roster_status"), row.get("bench_status"),
                prior.get(row["player_id"]), row.get("unresolved") or [],
            ),
        )
        cur.execute(
            "INSERT INTO pact_private.availability(season, player_id, status, prior_team_id, unresolved_flags) "
            "VALUES (%s, %s, 'signed', %s, %s)",
            (SEASON, row["player_id"], prior.get(row["player_id"]), row.get("unresolved") or []),
        )
    signed = {row["player_id"] for row in facts["contracts"]}
    for agent in facts["free_agents"]:
        if agent["player_id"] in signed:
            continue
        cur.execute(
            "INSERT INTO pact_private.availability(season, player_id, status, prior_team_id, unresolved_flags) "
            "VALUES (%s, %s, 'available', %s, %s) "
            "ON CONFLICT (season, player_id) DO NOTHING",
            (SEASON, agent["player_id"], agent.get("prior_team_id"), agent.get("unresolved") or []),
        )
    # Historical transactions are already reflected on the sheets. Record them as applied.
    # Do not call apply_move.
    for tx in facts["transactions"]:
        cur.execute(
            "INSERT INTO pact_private.moves("
            "proposal_id, season, public_id, kind, player_id, team_id, occurred_on, display_date, "
            "display_text, display_note, applied, unresolved_flags, raw_record"
            ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s, %s::jsonb)",
            (
                tx["proposal_id"], SEASON, tx["public_id"], tx["kind"], tx.get("player_id"), tx.get("team_id"),
                tx.get("occurred_on"), tx.get("display_date"), tx.get("display"), tx.get("note"),
                tx.get("unresolved") or [], json.dumps(tx["raw"]),
            ),
        )
        cur.execute(
            "INSERT INTO pact_private.applied_moves(proposal_id, season) VALUES (%s, %s)",
            (tx["proposal_id"], SEASON),
        )
    for team in facts["teams"]:
        if team.get("fix"):
            cur.execute(
                "INSERT INTO pact_private.unresolved_cases(case_id, season, subject, flags, private_note) "
                "VALUES (%s, %s, %s, %s, %s)",
                (f"sheet-fix:{team['team_id']}", SEASON, team["name"], ["sheet_warning"], team["fix"]),
            )
    for team_name, findings in facts["findings"].items():
        pending = [f for f in findings if f["code"] in ("pending_prior_option", "pending_resign", "unverified_identity")]
        if not pending:
            continue
        cur.execute(
            "INSERT INTO pact_private.unresolved_cases(case_id, season, subject, flags, private_note) "
            "VALUES (%s, %s, %s, %s, %s)",
            (
                f"rules:{team_id_for(team_name)}",
                SEASON,
                team_name,
                sorted({f["code"] for f in pending}),
                json.dumps(pending),
            ),
        )
    cur.execute(
        "INSERT INTO pact_private.unresolved_cases(case_id, season, subject, flags, private_note) "
        "VALUES (%s, %s, %s, %s, %s)",
        (IMPORT_CASE, SEASON, "source pin", ["import_pin"], pin_note),
    )
    cur.execute("UPDATE pact_private.seasons SET published = true WHERE season = %s", (SEASON,))
    cur.execute("SELECT pact_private.publish_league_snapshot(%s)", (SEASON,))
    conn.commit()
    return {"imported": True, "reason": "first import of pin"}


def read_snapshot(conn) -> dict:
    row = conn.execute(
        "SELECT schema_version, season, revision, updated_at, teams, contracts, free_agents, transactions "
        "FROM public.league_snapshots WHERE season = %s",
        (SEASON,),
    ).fetchone()
    if not row:
        raise ImportError_("published snapshot is missing")
    return {
        "schema_version": row[0],
        "season": row[1],
        "revision": row[2],
        "updated_at": row[3].isoformat(),
        "teams": row[4],
        "contracts": row[5],
        "free_agents": row[6],
        "transactions": row[7],
    }


def counts(conn) -> dict:
    def n(sql):
        return conn.execute(sql).fetchone()[0]
    return {
        "teams": n("SELECT count(*) FROM pact_private.team_seasons WHERE season = 's4'"),
        "contracts": n("SELECT count(*) FROM pact_private.contracts WHERE season = 's4'"),
        "free_agents": n("SELECT count(*) FROM pact_private.availability WHERE season = 's4' AND status = 'available'"),
        "moves": n("SELECT count(*) FROM pact_private.moves WHERE season = 's4'"),
        "applied": n("SELECT count(*) FROM pact_private.applied_moves WHERE season = 's4'"),
        "revision": n("SELECT revision FROM pact_private.seasons WHERE season = 's4'"),
    }


def run_import(
    source_dir: Path,
    source_rev: str,
    database_url: str,
    apply: bool = False,
    allow_production_import: bool = False,
) -> dict:
    if allow_production_import and apply:
        raise ImportError_("production import must not re-apply migrations")
    facts = build_facts(source_dir, source_rev)
    with _connect(database_url, allow_production_import=allow_production_import) as conn:
        if apply:
            apply_migrations(conn)
        result = import_facts(conn, facts)
        snapshot = read_snapshot(conn)
        db_counts = counts(conn)
    return {
        "result": result,
        "counts": db_counts,
        "snapshot_revision": snapshot["revision"],
        "comparison": comparison_view(snapshot),
        "source_comparison": comparison_view({
            "teams": facts["teams"],
            "free_agents": facts["free_agents"],
            "transactions": facts["transactions"],
        }),
        "findings": facts["findings"],
        "hashes": facts["hashes"],
        "source_rev": source_rev,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dry-run league import into a local database")
    parser.add_argument("--source-dir", required=True)
    parser.add_argument("--source-rev", required=True)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--apply-migrations", action="store_true")
    parser.add_argument("--twice", action="store_true")
    parser.add_argument("--allow-production-import", action="store_true")
    parser.add_argument("--report", default="")
    args = parser.parse_args(argv)
    try:
        require_local_database(
            args.database_url, allow_production_import=args.allow_production_import
        )
        first = run_import(
            Path(args.source_dir),
            args.source_rev,
            args.database_url,
            apply=args.apply_migrations,
            allow_production_import=args.allow_production_import,
        )
        second = None
        if args.twice:
            second = run_import(
                Path(args.source_dir),
                args.source_rev,
                args.database_url,
                apply=False,
                allow_production_import=args.allow_production_import,
            )
        report = {
            "source_rev": args.source_rev,
            "first": {k: first[k] for k in ("result", "counts", "snapshot_revision", "comparison", "hashes")},
            "second": None if second is None else {k: second[k] for k in ("result", "counts", "snapshot_revision", "comparison")},
            "match": None if second is None else first["comparison"] == second["comparison"] and first["counts"] == second["counts"],
            "source_match": first["comparison"]["transactions"] == first["source_comparison"]["transactions"],
        }
        # Do not print raw league notes or database URLs.
        text = json.dumps(report, indent=2, default=str)
        if args.report:
            Path(args.report).write_text(text)
        print(json.dumps({
            "imported_first": first["result"],
            "imported_second": None if second is None else second["result"],
            "counts": first["counts"],
            "match": report["match"],
            "teams": len(first["comparison"]["teams"]),
            "transactions": len(first["comparison"]["transactions"]),
            "free_agents": len(first["comparison"]["free_agents"]),
        }))
        return 0 if report["match"] in (None, True) else 1
    except ImportError_ as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
