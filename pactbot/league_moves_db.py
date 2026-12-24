"""Database-backed league moves behind a disabled switch.

The default writer remains GitHub league_moves.json. This module is used only
when PACT_DATABASE_MOVES is explicitly enabled. Local databases only in this
change. Warnings stay advisory so a commissioner can still approve them.
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import logging
import os
from urllib.parse import urlparse

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import moves as M
from .league_import import LOCAL_HOSTS, PRODUCTION_IMPORT_HOSTS, player_key, team_id_for

log = logging.getLogger("pactbot.league_moves_db")

SEASON_DEFAULT = "s4"
ACTIVE_STATUSES = ("active", "reserve", "benched", "pending")
GONE_STATUS = {
    "Released": "released",
    "Waived": "released",
    "Cut": "cut",
    "Gone": "gone",
}


class LeagueMoveError(Exception):
    """The database move path cannot run. Nothing was committed."""


def database_moves_enabled(env: dict | None = None) -> bool:
    source = os.environ if env is None else env
    raw = (source.get("PACT_DATABASE_MOVES") or "0").strip().lower()
    return raw in ("1", "true", "on", "yes")


def league_database_url(env: dict | None = None) -> str:
    source = os.environ if env is None else env
    return (source.get("PACT_LEAGUE_DATABASE_URL") or "").strip()


def league_season(env: dict | None = None) -> str:
    source = os.environ if env is None else env
    season = (source.get("PACT_LEAGUE_SEASON") or SEASON_DEFAULT).strip().lower()
    return season or SEASON_DEFAULT


def production_league_writes_opened(env: dict | None = None) -> bool:
    source = os.environ if env is None else env
    return (source.get("PACT_ALLOW_PRODUCTION_LEAGUE_WRITES") or "").strip() == "1"


def require_local_league_database(url: str) -> None:
    if not url:
        raise LeagueMoveError("league database URL is required")
    try:
        host = (urlparse(url).hostname or "").lower()
        conninfo_to_dict(url)
    except (ValueError, psycopg.ProgrammingError):
        # Both errors quote the bad part of the address, which can be the password. Keep it out of the logs.
        raise LeagueMoveError("the league database address is malformed; check the password in it") from None
    if host in LOCAL_HOSTS:
        return
    # Accidental production writes stay refused until the owner opens this path.
    # PACT_DATABASE_MOVES alone is not enough.
    if not production_league_writes_opened() or host not in PRODUCTION_IMPORT_HOSTS:
        raise LeagueMoveError("refusing a non-local league database")


def _deal_from_contract(row: dict) -> str:
    parts = []
    years = M.years_text(row.get("years_left"))
    parts.append(years or "Years not posted")
    if row.get("option_type") in ("player", "team"):
        parts[0] = parts[0] + f" + {row['option_type']} option"
    if row.get("reserve") or row.get("status") == "reserve":
        parts.append("reserve")
    if row.get("guaranteed_starter"):
        parts.append("guaranteed starter")
    if row.get("no_trade"):
        parts.append("NTC")
    return " · ".join(parts)


def _row_status_label(status: str) -> str:
    return {
        "released": "Released",
        "cut": "Cut",
        "traded": "Gone",
        "gone": "Gone",
        "retired": "Gone",
    }.get(status, "")


def _active_contract(status: str) -> bool:
    return status in ACTIVE_STATUSES


async def connect(url: str):
    require_local_league_database(url)
    return await psycopg.AsyncConnection.connect(url, row_factory=dict_row)


async def load_sheet(url: str, season: str | None = None) -> dict | None:
    """Rebuild a league_moves.json-shaped sheet from private league tables."""
    season = season or league_season()
    async with await connect(url) as conn:
        return await load_sheet_conn(conn, season)


async def load_sheet_conn(conn, season: str) -> dict | None:
    cur = await conn.execute(
        "SELECT season, published FROM pact_private.seasons WHERE season = %s",
        (season,),
    )
    season_row = await cur.fetchone()
    if not season_row:
        return None

    teams = await (await conn.execute(
        "SELECT team_id, name, cap, used, captain_gamertag FROM pact_private.team_seasons "
        "WHERE season = %s ORDER BY team_id",
        (season,),
    )).fetchall()
    contracts = await (await conn.execute(
        "SELECT c.*, p.gamertag, p.display_name FROM pact_private.contracts c "
        "JOIN pact_private.players p ON p.player_id = c.player_id "
        "WHERE c.season = %s ORDER BY c.player_id",
        (season,),
    )).fetchall()
    available = await (await conn.execute(
        "SELECT a.player_id, a.status, a.prior_team_id, a.unresolved_flags, p.gamertag, p.display_name "
        "FROM pact_private.availability a "
        "JOIN pact_private.players p ON p.player_id = a.player_id "
        "WHERE a.season = %s AND a.status = 'available' ORDER BY a.player_id",
        (season,),
    )).fetchall()
    applied = await (await conn.execute(
        "SELECT m.public_id, m.display_date, m.display_text, m.display_note, m.kind, m.raw_record, "
        "t.name AS team_name, p.gamertag "
        "FROM pact_private.moves m "
        "LEFT JOIN pact_private.teams t ON t.team_id = m.team_id "
        "LEFT JOIN pact_private.players p ON p.player_id = m.player_id "
        "WHERE m.season = %s AND m.applied ORDER BY m.public_id",
        (season,),
    )).fetchall()

    benches: dict[str, list[str]] = {}
    by_team: dict[str, list] = {t["name"]: [] for t in teams}
    for row in contracts:
        team_name = next((t["name"] for t in teams if t["team_id"] == row["team_id"]), None)
        if not team_name:
            continue
        display = row.get("display_name") or row.get("gamertag")
        gamertag = row.get("gamertag")
        if _active_contract(row["status"]):
            if row.get("bench_status") == "commissioner_benched":
                benches.setdefault(team_name, []).append(M.norm(gamertag))
            by_team[team_name].append([
                display, gamertag, _deal_from_contract(row),
                M.years_text(row.get("years_left")),
                "warn" if row.get("unresolved_flags") else "ok",
                "",
            ])
        else:
            label = _row_status_label(row["status"]) or "Released"
            by_team[team_name].append([
                label, gamertag or display, label, None, "ok", "",
            ])

    tx = []
    for row in applied:
        raw = row.get("raw_record") or {}
        entry = raw.get("tx") if isinstance(raw, dict) else None
        if isinstance(entry, dict) and entry.get("type"):
            tx.append(entry)
            continue
        who = []
        if isinstance(raw, dict) and raw.get("who"):
            who = list(raw["who"])
        elif row.get("gamertag"):
            who = [row["gamertag"]]
        tx.append({
            "d": row.get("display_date") or "",
            "team": row.get("team_name") or "League",
            "type": {
                "sign": "Signed",
                "release": "Released",
                "trade": "Trade",
                "contract_change": "Re-signed",
            }.get(row.get("kind"), "Signed"),
            "who": who,
            "note": row.get("display_note") or row.get("display_text") or "",
        })

    book = []
    captains = {}
    for team in teams:
        if team.get("captain_gamertag"):
            captains[team["name"]] = team["captain_gamertag"]
        book.append({
            "team": team["name"],
            "used": team.get("used"),
            "cap": team.get("cap"),
            "note": "",
            "rows": by_team.get(team["name"], []),
            "_confirmed_benches": benches.get(team["name"], []),
            "fix": "",
        })
    free_agents = [
        [row.get("display_name") or row.get("gamertag"), row.get("gamertag"), ""]
        for row in available
    ]
    return {
        "TX": tx,
        "CONTRACTS3": [],
        "CAPT3": captains,
        "CONTRACTS4": book,
        "FREE_AGENTS": free_agents,
    }


def _involved_names(moves: list[dict], sheet: dict) -> tuple[list[str], list[str]]:
    names: list[str] = []
    teams: list[str] = []
    for mv in moves:
        names.extend(M.move_players(mv))
        teams.extend(M.move_teams(mv))
        if mv.get("kind") == "trade":
            for piece in mv.get("pieces") or []:
                if piece.get("from"):
                    teams.append(piece["from"])
                if piece.get("to"):
                    teams.append(piece["to"])
    tags = M.known_gamertags(sheet, None)
    resolved = [tags.get(M.norm(name), name) for name in names if name]
    return list(dict.fromkeys(resolved)), list(dict.fromkeys(t for t in teams if t))


async def resolve_lock_ids(conn, season: str, names: list[str], teams: list[str]) -> tuple[list[str], list[str]]:
    player_ids = []
    for name in names:
        cur = await conn.execute(
            "SELECT player_id FROM pact_private.players WHERE gamertag = %s",
            (name,),
        )
        row = await cur.fetchone()
        if row:
            player_ids.append(row["player_id"])
            continue
        cur = await conn.execute(
            "SELECT player_id FROM pact_private.player_aliases WHERE alias_norm = %s",
            (M.norm(name),),
        )
        alias = await cur.fetchone()
        if alias:
            player_ids.append(alias["player_id"])
    team_ids = []
    for name in teams:
        cur = await conn.execute(
            "SELECT team_id FROM pact_private.team_seasons WHERE season = %s AND name = %s",
            (season, name),
        )
        row = await cur.fetchone()
        team_ids.append(row["team_id"] if row else team_id_for(name))
    return sorted(set(player_ids)), sorted(set(team_ids))


async def _ensure_players(conn, names: list[str]) -> None:
    for name in names:
        if not name:
            continue
        pid, label, _ = player_key(name, name, "verified")
        await conn.execute(
            "INSERT INTO pact_private.players(player_id, gamertag, display_name) "
            "VALUES (%s, %s, %s) ON CONFLICT (gamertag) DO NOTHING",
            (pid, label, name),
        )


async def lock_involved(conn, season: str, player_ids: list[str], team_ids: list[str]) -> None:
    """Lock season, then players, teams, contracts and availability in stable ID order."""
    cur = await conn.execute(
        "SELECT season FROM pact_private.seasons WHERE season = %s FOR UPDATE",
        (season,),
    )
    if not await cur.fetchone():
        raise LeagueMoveError("season is not in the league database")

    if player_ids:
        await conn.execute(
            "SELECT player_id FROM pact_private.players WHERE player_id = ANY(%s) "
            "ORDER BY player_id FOR UPDATE",
            (player_ids,),
        )
    if team_ids:
        await conn.execute(
            "SELECT team_id FROM pact_private.team_seasons "
            "WHERE season = %s AND team_id = ANY(%s) ORDER BY team_id FOR UPDATE",
            (season, team_ids),
        )
    await conn.execute(
        "SELECT player_id FROM pact_private.contracts "
        "WHERE season = %s AND (player_id = ANY(%s) OR team_id = ANY(%s)) "
        "ORDER BY player_id FOR UPDATE",
        (season, player_ids or [""], team_ids or [""]),
    )
    if player_ids:
        await conn.execute(
            "SELECT player_id FROM pact_private.availability "
            "WHERE season = %s AND player_id = ANY(%s) ORDER BY player_id FOR UPDATE",
            (season, player_ids),
        )


async def _player_id_for(conn, gamertag: str, display: str | None = None) -> str:
    cur = await conn.execute(
        "SELECT player_id FROM pact_private.players WHERE gamertag = %s",
        (gamertag,),
    )
    row = await cur.fetchone()
    if row:
        return row["player_id"]
    pid, label, _ = player_key(gamertag, display or gamertag, "verified")
    await conn.execute(
        "INSERT INTO pact_private.players(player_id, gamertag, display_name) "
        "VALUES (%s, %s, %s) ON CONFLICT (gamertag) DO NOTHING",
        (pid, label, display or gamertag),
    )
    cur = await conn.execute(
        "SELECT player_id FROM pact_private.players WHERE gamertag = %s",
        (label,),
    )
    stored = await cur.fetchone()
    return stored["player_id"] if stored else pid


async def _team_maps(conn, season: str) -> tuple[dict[str, str], dict[str, str]]:
    rows = await (await conn.execute(
        "SELECT team_id, name FROM pact_private.team_seasons WHERE season = %s",
        (season,),
    )).fetchall()
    by_name = {r["name"]: r["team_id"] for r in rows}
    by_id = {r["team_id"]: r["name"] for r in rows}
    return by_name, by_id


def _contract_from_sheet_row(row: list, team_id: str, player_id: str, season: str, prior: str | None) -> dict:
    head = str(row[0] or "")
    deal = str(row[2] or "")
    if head in M.GONE or head in ("Released", "Waived"):
        status = GONE_STATUS.get(head, "released")
        roster = "gone"
        years = None
    elif "expired" in deal:
        status = "gone"
        roster = "inactive"
        years = 0
    else:
        reserve = "reserve" in deal.lower()
        status = "reserve" if reserve else "active"
        roster = "roster"
        years = M.years_of(row)
    option = None
    low = deal.lower()
    if "player option" in low:
        option = "player"
    elif "team option" in low:
        option = "team"
    return {
        "contract_id": f"{season}:{player_id}",
        "season": season,
        "player_id": player_id,
        "team_id": team_id,
        "years_left": years,
        "status": status,
        "option_type": option,
        "no_trade": "ntc" in low or "no-trade" in low or "no trade" in low,
        "guaranteed_starter": "guaranteed starter" in low,
        "reserve": "reserve" in low,
        "roster_status": roster,
        "prior_team_id": prior,
        "unresolved_flags": ["sheet_warning"] if str(row[4] or "") in ("warn", "bad") else [],
    }


def exclusive_sheet(after: dict, moves: list[dict]) -> dict:
    """One active team per player. A newly approved signing or trade wins over a leftover row."""
    sheet = copy.deepcopy(after)
    winners: list[tuple[str, str]] = []
    for mv in moves:
        if mv.get("kind") == "sign" and mv.get("player") and mv.get("team"):
            winners.append((mv["player"], mv["team"]))
        elif mv.get("kind") == "trade":
            for piece in mv.get("pieces") or []:
                if piece.get("player") and piece.get("to") and not piece.get("other"):
                    winners.append((piece["player"], piece["to"]))
        elif mv.get("kind") == "contract_change" and mv.get("player") and mv.get("team"):
            winners.append((mv["player"], mv["team"]))
    for player, team in winners:
        for current in M.book(sheet):
            if current["team"] == team:
                continue
            for index, row in enumerate(current.get("rows") or []):
                if M.active(row) and M.same_player(row, player):
                    current["rows"][index] = ["Gone", row[1] or row[0], "Moved", None, "ok", ""]
    return sheet


async def persist_sheet(conn, season: str, before: dict, after: dict) -> None:
    """Write roster, contracts, availability and budget from the applied sheet."""
    by_name, _ = await _team_maps(conn, season)
    captains = after.get("CAPT3") or {}
    previous_team: dict[str, str] = {}
    unchanged: dict[str, tuple[str, list]] = {}
    confirmed = set()
    for team in M.book(before):
        tid = by_name.get(team["team"])
        if not tid:
            continue
        for row in team.get("rows") or []:
            key = M.norm(row[1] or row[0])
            if key and (key not in unchanged or M.active(row)):
                unchanged[key] = (tid, row)
            if key and M.active(row):
                previous_team[key] = tid
                if key in team.get("_confirmed_benches", ()):
                    confirmed.add((tid, key))

    chosen: dict[str, tuple[str, list]] = {}
    for team in M.book(after):
        tid = by_name.get(team["team"])
        if not tid:
            await conn.execute(
                "INSERT INTO pact_private.teams(team_id, name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (team_id_for(team["team"]), team["team"]),
            )
            tid = team_id_for(team["team"])
            await conn.execute(
                "INSERT INTO pact_private.team_seasons(season, team_id, name, cap, used) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (season, tid, team["team"], team.get("cap") or 12, team.get("used")),
            )
            by_name[team["team"]] = tid
        for row in team.get("rows") or []:
            gamertag = row[1] or row[0]
            if not gamertag or str(gamertag) in M.GONE:
                continue
            key = M.norm(gamertag)
            current = chosen.get(key)
            if current is None or (M.active(row) and not M.active(current[1])):
                chosen[key] = (tid, row)
            elif M.active(row) and M.active(current[1]):
                chosen[key] = (tid, row)

    seen_players: set[str] = set()
    for key, (tid, row) in chosen.items():
        # Leave everyone else's contract alone: a sheet row carries less than the table (review flags, clauses).
        if unchanged.get(key) == (tid, row):
            continue
        gamertag = row[1] or row[0]
        player_id = await _player_id_for(conn, str(gamertag), str(row[0] or gamertag))
        seen_players.add(player_id)
        prior = previous_team.get(M.norm(gamertag))
        if prior == tid:
            prior = None
        payload = _contract_from_sheet_row(row, tid, player_id, season, prior)
        # Sheet rows do not encode commissioner status. Preserve it on retained contracts.
        bench = (tid, key) in confirmed and M.active(row)
        if bench:
            payload.update(status="benched", roster_status="bench")
        await conn.execute(
            "INSERT INTO pact_private.contracts("
            "contract_id, season, player_id, team_id, years_left, status, option_type, no_trade, "
            "guaranteed_starter, reserve, roster_status, bench_status, prior_team_id, unresolved_flags"
            ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (season, player_id) DO UPDATE SET "
            "team_id = EXCLUDED.team_id, years_left = EXCLUDED.years_left, status = EXCLUDED.status, "
            "option_type = EXCLUDED.option_type, no_trade = EXCLUDED.no_trade, "
            "guaranteed_starter = EXCLUDED.guaranteed_starter, reserve = EXCLUDED.reserve, "
            "bench_status = EXCLUDED.bench_status, roster_status = EXCLUDED.roster_status, prior_team_id = COALESCE(EXCLUDED.prior_team_id, pact_private.contracts.prior_team_id), "
            "unresolved_flags = EXCLUDED.unresolved_flags",
            (
                payload["contract_id"], season, player_id, tid, payload["years_left"], payload["status"],
                payload["option_type"], payload["no_trade"], payload["guaranteed_starter"], payload["reserve"],
                payload["roster_status"], "commissioner_benched" if bench else None, payload["prior_team_id"], payload["unresolved_flags"],
            ),
        )
        avail = "signed" if _active_contract(payload["status"]) else "available"
        await conn.execute(
            "INSERT INTO pact_private.availability(season, player_id, status, prior_team_id, unresolved_flags) "
            "VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (season, player_id) DO UPDATE SET "
            "status = EXCLUDED.status, prior_team_id = COALESCE(EXCLUDED.prior_team_id, pact_private.availability.prior_team_id)",
            (season, player_id, avail, payload["prior_team_id"] or (tid if avail == "available" else None),
             payload["unresolved_flags"]),
        )

    for row in after.get("FREE_AGENTS") or []:
        gamertag = row[1] or row[0]
        if not gamertag:
            continue
        player_id = await _player_id_for(conn, str(gamertag), str(row[0] or gamertag))
        await conn.execute(
            "INSERT INTO pact_private.availability(season, player_id, status, prior_team_id, unresolved_flags) "
            "VALUES (%s, %s, 'available', NULL, '{}') "
            "ON CONFLICT (season, player_id) DO UPDATE SET status = 'available'",
            (season, player_id),
        )


async def update_budgets(conn, season: str, sheet: dict) -> None:
    by_name, _ = await _team_maps(conn, season)
    captains = sheet.get("CAPT3") or {}
    for team in M.book(sheet):
        tid = by_name.get(team["team"]) or team_id_for(team["team"])
        used = M.tokens_used(team, captains.get(team["team"]))
        await conn.execute(
            "UPDATE pact_private.team_seasons SET used = %s, cap = COALESCE(%s, cap) "
            "WHERE season = %s AND team_id = %s",
            (used, team.get("cap"), season, tid),
        )


def _maybe_fail(agent, stage: str) -> None:
    hook = getattr(agent, "league_fail_after", None)
    if hook == stage:
        raise LeagueMoveError(f"injected failure after {stage}")


async def already_applied(conn, season: str, pid: str) -> bool:
    if not pid:
        return False
    cur = await conn.execute(
        "SELECT 1 FROM pact_private.applied_moves a "
        "JOIN pact_private.moves m ON m.proposal_id = a.proposal_id "
        "WHERE a.season = %s AND (m.proposal_id = %s OR m.proposal_id LIKE %s OR "
        "m.raw_record ->> 'approval_pid' = %s) LIMIT 1",
        (season, pid, pid + ":%", pid),
    )
    return await cur.fetchone() is not None


async def next_public_id(conn, season: str) -> str:
    cur = await conn.execute(
        "SELECT public_id FROM pact_private.moves WHERE season = %s",
        (season,),
    )
    highest = 0
    for row in await cur.fetchall():
        raw = str(row["public_id"] or "")
        if raw.startswith("tx") and raw[2:].isdigit():
            highest = max(highest, int(raw[2:]))
    return f"tx{highest + 1:03d}" if highest < 999 else f"tx{highest + 1}"


def terms_fingerprint(moves: list[dict]) -> str:
    cleaned = [M.clean_move(mv) for mv in moves]
    blob = json.dumps(cleaned, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def check_approver_and_terms(change: dict, approver: str, agent) -> str | None:
    if not (approver or "").strip():
        return "An approver is required. Nothing changed."
    mid = change.get("message_id")
    if mid is None:
        return "This approval is missing its Discord message ID. Nothing changed."
    pending = getattr(agent, "pending", {}) or {}
    current = pending.get(mid)
    if current is None:
        return "That Discord message is no longer the open approval. Nothing changed."
    args = change.get("args") or {}
    live = (current.get("args") or {})
    if args.get("pid") and live.get("pid") and args.get("pid") != live.get("pid"):
        return "The approved terms no longer match the open proposal. Nothing changed."
    bound_moves = args.get("moves") or []
    live_moves = live.get("moves") or []
    if bound_moves and live_moves and terms_fingerprint(bound_moves) != terms_fingerprint(live_moves):
        return "The approved terms do not match the open proposal. Nothing changed."
    if args.get("facts") and live.get("facts") and args.get("facts") != live.get("facts"):
        return "The approved facts do not match the open proposal. Nothing changed."
    return None


async def record_audit(conn, season: str, pid: str, moves: list[dict], added: list[dict],
                       sheet: dict, approver: str, message_id: int) -> list[str]:
    by_name, _ = await _team_maps(conn, season)
    public_ids = []
    today = dt.date.today()
    for index, (mv, tx) in enumerate(zip(moves, added), start=1):
        proposal_id = pid if len(added) == 1 else f"{pid}:{index}"
        public_id = await next_public_id(conn, season)
        public_ids.append(public_id)
        players = M.move_players(mv)
        player_id = None
        if players:
            player_id = await _player_id_for(conn, players[0], players[0])
        team_name = (M.move_teams(mv) or [None])[0]
        team_id = by_name.get(team_name) if team_name else None
        occurred = M.parse_tx_date(tx.get("d") or "", today)
        raw = {
            "approval_pid": pid,
            "message_id": str(message_id),
            "approver": approver,
            "move": mv,
            "tx": tx,
            "who": tx.get("who") or players,
        }
        await conn.execute(
            "INSERT INTO pact_private.moves("
            "proposal_id, season, public_id, kind, player_id, team_id, occurred_on, display_date, "
            "display_text, display_note, applied, unresolved_flags, raw_record, approval_note"
            ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true, '{}', %s, %s)",
            (
                proposal_id, season, public_id, mv.get("kind") or "sign", player_id, team_id,
                occurred, tx.get("d"), M.describe(mv), tx.get("note"), Jsonb(raw),
                f"approved by {approver}",
            ),
        )
        await conn.execute(
            "INSERT INTO pact_private.applied_moves(proposal_id, season) VALUES (%s, %s)",
            (proposal_id, season),
        )
    return public_ids


async def apply_database_moves(agent, change: dict, approver: str):
    from .agent import ApplyResult
    from .transactions import bind_preview, facts_changed, prepare, proposal_text

    res = ApplyResult("")
    denied = check_approver_and_terms(change, approver, agent)
    if denied:
        res.message = denied
        res.keep_pending = True
        return res

    try:
        url = league_database_url()
        require_local_league_database(url)
    except LeagueMoveError as exc:
        res.message = f"Database moves are enabled, but the league database is unavailable ({exc}). Nothing changed."
        res.keep_pending = True
        return res

    season = league_season()
    args = change.get("args") or {}
    pid = args.get("pid") or ""
    message_id = change["message_id"]

    class _Abort(Exception):
        def __init__(self, result):
            self.result = result

    try:
        async with await connect(url) as conn:
            try:
                async with conn.transaction():
                    sheet = await load_sheet_conn(conn, season)
                    if sheet is None:
                        raise LeagueMoveError("season sheet is missing")
                    moves, warns = prepare(agent, list(args.get("moves") or []), sheet)
                    names, teams = _involved_names(moves, sheet)
                    await _ensure_players(conn, names)
                    player_ids, team_ids = await resolve_lock_ids(conn, season, names, teams)
                    await lock_involved(conn, season, player_ids, team_ids)
                    sheet = await load_sheet_conn(conn, season)
                    moves, warns = prepare(agent, list(args.get("moves") or []), sheet)

                    if pid and await already_applied(conn, season, pid):
                        done = ApplyResult("Already saved earlier. Nothing changed.")
                        raise _Abort(done)

                    today = dt.datetime.now(dt.timezone.utc).date()
                    _probe, added_probe, skipped_probe = M.apply_all(
                        copy.deepcopy(sheet), list(moves), approver, today=today)
                    if not added_probe:
                        done = ApplyResult(
                            "Already on the site: " + "; ".join(M.describe(x) for x in skipped_probe) + ". Nothing changed.")
                        raise _Abort(done)
                    if facts_changed(args, sheet, moves, warns):
                        bind_preview(args, sheet, moves, warns)
                        change["args"] = args
                        body = proposal_text(moves, warns, args.get("link", ""), header=args.get("header") or "Transaction")
                        done = ApplyResult("⚠️ Facts changed. Review this new proposal.\n" + body)
                        done.preview = done.message
                        done.keep_pending = True
                        done.reapprove = True
                        raise _Abort(done)

                    # Warnings stay on the proposal. A commissioner ✅ still applies them.
                    args["moves"], args["warnings"] = moves, warns
                    after, added, skipped = M.apply_all(copy.deepcopy(sheet), list(moves), approver, today=today)
                    if not added:
                        done = ApplyResult(
                            "Already on the site: " + "; ".join(M.describe(x) for x in skipped) + ". Nothing changed.")
                        raise _Abort(done)

                    after = exclusive_sheet(after, [mv for mv in moves if mv not in skipped])
                    await persist_sheet(conn, season, sheet, after)
                    _maybe_fail(agent, "contract")
                    await update_budgets(conn, season, after)
                    _maybe_fail(agent, "budget")
                    public_ids = await record_audit(conn, season, pid, [mv for mv in moves if mv not in skipped], added, after,
                                       approver, message_id)
                    _maybe_fail(agent, "audit")
                    cur = await conn.execute(
                        "SELECT pact_private.publish_league_snapshot(%s) AS revision", (season,))
                    revision = (await cur.fetchone())["revision"]
                    _maybe_fail(agent, "publish")
                    res.committed = True
                    res.editorial_event = {"season": season, "revision": revision,
                                           "moves": [dict(tx, id=public_id) for tx, public_id in zip(added, public_ids)]}
                    res.message = (
                        f"✅ Saved by {approver}:\n"
                        + "\n".join(f"- {M.describe(x)}" for x in moves if x not in skipped)
                        + f"\nLeague revision {revision}."
                    )[:1990]
                    agent.moves_live = None
            except _Abort as abort:
                return abort.result
    except LeagueMoveError as exc:
        res.committed = False
        res.keep_pending = True
        res.message = f"Nothing changed ({exc}). React ✅ again to retry."
        return res
    except Exception:
        log.exception("database move commit failed")
        res.committed = False
        res.keep_pending = True
        res.message = "Publishing failed. Nothing was published and the approval is still open. React ✅ again to retry."
        return res

    if res.committed:
        await refresh_agent_sheet(agent)
        try:
            await retry_league_notifications(url, notifier=getattr(agent, "league_notifier", None))
        except Exception:
            log.exception("league notification delivery delayed; move stays applied")
    return res


async def refresh_agent_sheet(agent) -> None:
    """Point the bot's previews and its roster, contract and transaction answers at the saved league sheet."""
    from .transactions import _store
    try:
        agent.league.sheet_expected = True
        sheet = await _store(agent).get(force=True)
        use = getattr(agent.league, "use_sheet", None)
        if use:
            use(sheet, _store(agent).at)  # a failed read hands back the old sheet, so keep the time it was really read
    except Exception:
        log.exception("couldn't refresh the league sheet; answers may be behind until the next refresh")


async def retry_league_notifications(url: str | None = None, notifier=None, limit: int = 50) -> dict:
    """Deliver undelivered outbox rows. Never reapplies a move."""
    url = url or league_database_url()
    require_local_league_database(url)
    delivered = delayed = 0
    async with await connect(url) as conn:
        rows = await (await conn.execute(
            "SELECT outbox_id, season, revision, event_kind, payload, delivery_attempts "
            "FROM pact_private.league_outbox WHERE delivered_at IS NULL "
            "ORDER BY season, revision, outbox_id LIMIT %s",
            (limit,),
        )).fetchall()
        for row in rows:
            payload = row["payload"] or {}
            try:
                if notifier is not None:
                    result = notifier(payload)
                    if hasattr(result, "__await__"):
                        await result
                await conn.execute(
                    "UPDATE pact_private.league_outbox SET delivered_at = now(), "
                    "delivery_attempts = delivery_attempts + 1, last_attempt_at = now() "
                    "WHERE outbox_id = %s AND delivered_at IS NULL",
                    (row["outbox_id"],),
                )
                delivered += 1
            except Exception:
                delayed += 1
                await conn.execute(
                    "UPDATE pact_private.league_outbox SET "
                    "delivery_attempts = delivery_attempts + 1, last_attempt_at = now() "
                    "WHERE outbox_id = %s AND delivered_at IS NULL",
                    (row["outbox_id"],),
                )
        await conn.commit()
    return {"delivered": delivered, "delayed": delayed}
