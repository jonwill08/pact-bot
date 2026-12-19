"""Unofficial season-specific GM Power Rankings. Mirrors the site formula.

Never writes league records, awards, contracts, or Legacy scores.
"""
from __future__ import annotations

import math
import re

from .league_rules import (
    BASE_CAP,
    NTC_MAX,
    PLAYER_OPTION_MAX,
    RESERVE_MAX,
    ROSTER_MAX,
    ROSTER_MIN,
    STARTER_MAX,
    TEAM_OPTION_MAX,
    is_no_trade,
    is_reserve,
    is_starter,
    option_exercised,
    option_kind,
    years_left,
)
from .moves import norm
from .rankings import compute_elo, tagged

VALUE_MIN_GP = 4
MIN_GAMES_PERFORMANCE = 3
MIN_TEAMS_FOR_CATEGORY = 4
MIN_CATEGORIES_FOR_RANK = 2
MIN_QUALIFIED_DEALS = 2
CURRENT_CATEGORIES = ("performance", "efficiency", "construction", "transactions", "flexibility")
CHAMPION = {"1": "Team Tone", "2": "Team EJ", "3": "Team Algorithm"}
IN_TYPES = {"signed", "re-signed", "un-retired", "returned", "extension"}
OUT_TYPES = {"waived", "released", "cut", "retired"}
NOTEWORTHY = IN_TYPES | OUT_TYPES | {"trade", "ownership", "option"}
GONE = re.compile(r"^(gone|cut|released|waived)$", re.I)

DISCLAIMER = (
    "Pact Network GM Power Rankings are unofficial and season-specific. "
    "They are not standings, official awards, or Legacy scores. "
    "Team results are not treated as the captain's alone."
)

METHODOLOGY = (
    "Eight posted captains are scored for one season at a time. Later seasons never enter an earlier board. "
    "Current-season management and historical reputation are separate. "
    f"Team performance needs {MIN_GAMES_PERFORMANCE} regular-season games. "
    f"Contract efficiency is Game Score per remaining year on qualified deals ({VALUE_MIN_GP}+ GP, verified tag, posted years; no bench refunds or unresolved identities). "
    "Roster construction follows 4–6 non-captains and confirmed clause limits. "
    "Transactions use the posted log and are omitted when that log is incomplete. "
    "Financial flexibility is remaining tokens / cap when every token-counting year is posted. "
    f"Available categories are z-scored and averaged. A captain ranks with {MIN_CATEGORIES_FOR_RANK}+ categories."
)


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _stdev(xs: list[float]) -> float:
    if len(xs) < 2:
        return 0.0
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def _z(xs: list[float]) -> list[float]:
    s = _stdev(xs)
    if s < 1e-9:
        return [0.0] * len(xs)
    m = _mean(xs)
    return [(x - m) / s for x in xs]


def _sn(season) -> str:
    s = str(season or "").lstrip("sS")
    return s


def _seasons_through(league, season: str) -> list[str]:
    want = int(_sn(season))
    return [s for s in league.seasons() if s.isdigit() and int(s) <= want]


def _titles_before(season: str) -> dict[str, int]:
    titles: dict[str, int] = {}
    n = int(_sn(season))
    for k, team in CHAMPION.items():
        if int(k) < n:
            titles[team] = titles.get(team, 0) + 1
    return titles


def _captains(league, season: str) -> dict[str, str]:
    s3 = league.season("3").get("captains") or {}
    if _sn(season) in ("3", "4") and s3:
        return dict(s3)
    reverse = {}
    for tag, team in (league.raw.get("captains") or {}).items():
        if team:
            reverse[str(team)] = str(tag)
    return reverse


def _book(league, season: str) -> list[dict]:
    if _sn(season) == "4":
        return list(league.raw.get("contracts_s4") or [])
    if _sn(season) == "3":
        return list(league.raw.get("contracts") or league.raw.get("contracts_s3") or [])
    if _sn(season) == "2":
        return list(league.raw.get("contracts_s2") or [])
    return []


def _active_rows(sheet: dict) -> list:
    out = []
    for row in sheet.get("rows") or []:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        if GONE.match(str(row[0] or "").strip()):
            continue
        out.append(list(row))
    return out


def _years(row) -> int | None:
    return years_left(row)


def _token_state(sheet: dict, captain: str | None, titles: dict[str, int]):
    cap = BASE_CAP + int(titles.get(sheet.get("team"), 0))
    used = 0
    roster = 0
    incomplete = False
    verified = 0
    known = 0
    token_rows = 0
    for row in _active_rows(sheet):
        tag = row[1] if len(row) > 1 else None
        is_cap = bool(captain and tag and norm(tag) == norm(captain))
        if is_cap:
            continue
        status = str(row[4] if len(row) > 4 else "")
        deal = str(row[2] if len(row) > 2 else "")
        if "commissioner_benched" in status.lower() or "commissioner bench" in deal.lower():
            continue
        token_rows += 1
        roster += 1
        if tag:
            verified += 1
        years = _years(row)
        if years is None:
            incomplete = True
        else:
            known += 1
            used += years
    remaining = None if incomplete else cap - used
    posted_used = None if incomplete else used
    return {
        "cap": cap,
        "used": posted_used,
        "remaining": remaining,
        "roster": roster,
        "verified_share": (verified / token_rows) if token_rows else 0.0,
        "years_share": (known / token_rows) if token_rows else 0.0,
        "incomplete": incomplete,
    }


def _violations(sheet: dict, captain: str | None, titles: dict[str, int], awards: set[str]) -> set[str]:
    codes = set()
    state = _token_state(sheet, captain, titles)
    if state["roster"] > ROSTER_MAX:
        codes.add("roster_over")
    if state["roster"] < ROSTER_MIN:
        codes.add("roster_under")
    if state["remaining"] is not None and state["remaining"] < 0:
        codes.add("over_cap")
    player_opt = team_opt = reserves = starters = ntcs = 0
    for row in _active_rows(sheet):
        tag = row[1] if len(row) > 1 else None
        if captain and tag and norm(tag) == norm(captain):
            continue
        deal = row[2] if len(row) > 2 else ""
        kind = option_kind(deal)
        prior = option_exercised(deal)
        if kind == "player" and not prior:
            player_opt += 1
        if kind == "team" and not prior:
            team_opt += 1
        if is_reserve(deal):
            reserves += 1
        if is_starter(deal):
            starters += 1
        if is_no_trade(deal):
            ntcs += 1
    if player_opt > PLAYER_OPTION_MAX:
        codes.add("player_option_limit")
    if team_opt > TEAM_OPTION_MAX:
        codes.add("team_option_limit")
    if reserves > RESERVE_MAX:
        codes.add("reserve_limit")
    if starters > STARTER_MAX:
        codes.add("starter_limit")
    if ntcs > NTC_MAX:
        codes.add("ntc_limit")
    return codes


def _player_gs(league, keys: list[str], name: str) -> dict | None:
    gp = 0.0
    weighted = 0.0
    want = norm(name)
    for s in keys:
        line = next((p for p in league.season(s).get("players") or [] if norm(p.get("player")) == want), None)
        if not line or line.get("gs") is None or not line.get("gp"):
            continue
        gp += line["gp"]
        weighted += line["gs"] * line["gp"]
    if gp < VALUE_MIN_GP:
        return None
    return {"gs": weighted / gp, "gp": int(gp)}


def _prod_keys(league, season: str) -> tuple[list[str], str]:
    games = [g for g in league.games(season) if not g.get("playoff")] if season in league.seasons() else []
    if games:
        return [season], "season"
    prior = [s for s in _seasons_through(league, season) if s != _sn(season)]
    return prior, "prior"


def _gm_awards(league, season: str) -> list[tuple[str, str]]:
    out = []
    n = int(_sn(season))
    for s in league.seasons():
        if not s.isdigit() or int(s) >= n:
            continue
        for a in league.season(s).get("awards") or []:
            name = a.get("award") or a.get("name") or ""
            if re.search(r"captain/?gm|coach\s*/\s*gm", name, re.I):
                for p in a.get("players") or []:
                    if p:
                        out.append((s, p))
    return out


def _playoff_counts(league, season: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    n = int(_sn(season))
    for s in league.seasons():
        if not s.isdigit() or int(s) >= n:
            continue
        teams = set()
        champ = league.season(s).get("champion") or CHAMPION.get(s)
        if champ:
            teams.add(champ)
        for g in league.games(s):
            if g.get("playoff"):
                for side in g.get("sides") or []:
                    if side.get("team"):
                        teams.add(side["team"])
        for t in teams:
            counts[t] = counts.get(t, 0) + 1
    return counts


def _tx(league, season: str) -> list[dict] | None:
    if _sn(season) != "4":
        return None
    return list(league.raw.get("transactions") or [])


def _signing(league, team: str, moves: list[dict], keys: list[str]) -> tuple[float | None, str]:
    acquired, departed = [], []
    for m in moves:
        if m.get("team") != team:
            continue
        kind = str(m.get("type") or "").lower()
        bucket = acquired if kind in IN_TYPES else departed if kind in OUT_TYPES else None
        if bucket is None:
            continue
        for name in m.get("who") or []:
            prod = _player_gs(league, keys, name)
            if prod:
                bucket.append(prod["gs"])
    if not acquired or not departed:
        return None, "No qualified confirmed signings and releases to compare."
    raw = _mean(acquired) - _mean(departed)
    return raw, f"Inbound Game Score {_mean(acquired):.1f} vs outbound {_mean(departed):.1f}."


def resolve_season(league, season: str | None) -> str:
    if season:
        return _sn(season)
    rec = str(league.recording or "")
    cur = str(league.current or "")
    if rec and rec != cur:
        return rec
    if league.raw.get("contracts_s4") and rec:
        return rec
    return cur or "3"


def build_board(league, season: str | None = None) -> dict:
    season = resolve_season(league, season)
    data = league.season(season) if season in league.seasons() or True else {}
    games = [g for g in (league.games(season) if season in league.seasons() else []) if not g.get("playoff")]
    captains = _captains(league, season)
    titles = _titles_before(season)
    book = _book(league, season)
    teams = [t.get("team") for t in book if t.get("team")] or list(captains)
    keys, window = _prod_keys(league, season)
    elo = {}
    if games:
        elo = compute_elo([g for g in tagged(league, season) if not g.get("playoff")])
    tx = _tx(league, season)
    gm = _gm_awards(league, season)
    playoffs = _playoff_counts(league, season)
    limitations = [
        "Historical transaction and contract sheets may be incomplete.",
        "Captains are the posted map. Mid-season ownership changes are listed only when the log confirms them.",
    ]
    if not games:
        limitations.insert(0, f"Season {season} has no logged games, so there is no team-performance ranking.")
    if season != "4":
        limitations.append("The posted transaction log is not a complete in-season history, so transaction grades are omitted.")
    if season == "4":
        limitations.append("Season 4 contract efficiency uses prior-season production only.")

    scratches = []
    for team in teams:
        captain = captains.get(team)
        sheet = next((t for t in book if t.get("team") == team), None)
        state = _token_state(sheet, captain, titles) if sheet else None
        values = []
        if sheet:
            for row in _active_rows(sheet):
                tag = row[1] if len(row) > 1 else None
                years = _years(row)
                status = row[4] if len(row) > 4 else "ok"
                if not tag or (captain and norm(tag) == norm(captain)):
                    continue
                if years is None or years < 1 or status not in (None, "ok", ""):
                    continue
                prod = _player_gs(league, keys, tag)
                if not prod:
                    continue
                values.append({
                    "player": tag,
                    "years": years,
                    "gp": prod["gp"],
                    "gs": round(prod["gs"], 2),
                    "perYear": prod["gs"] / years,
                    "window": window,
                })
        w = l = 0
        stand = next((t for t in league.standings(season) if t.get("team") == team), None)
        if stand:
            w, l = stand.get("w", 0), stand.get("l", 0)
        else:
            for g in games:
                sides = g.get("sides") or []
                me = next((s for s in sides if s.get("team") == team), None)
                opp = next((s for s in sides if s.get("team") != team), None)
                if not me or not opp:
                    continue
                if me["pts"] > opp["pts"]:
                    w += 1
                elif me["pts"] < opp["pts"]:
                    l += 1
        gp = w + l
        win_pct = w / gp if gp else 0.0
        rating = elo.get(team)
        performance = None
        if gp >= MIN_GAMES_PERFORMANCE and rating is not None:
            performance = 0.6 * win_pct + 0.4 * ((rating - 1500) / 400)
        efficiency = _mean([v["perYear"] for v in values]) if len(values) >= MIN_QUALIFIED_DEALS else None
        construction = None
        findings = []
        if state:
            roster = state["roster"]
            in_range = 1.0 if ROSTER_MIN <= roster <= ROSTER_MAX else 0.5 if roster in (ROSTER_MIN - 1, ROSTER_MAX + 1) else 0.0
            codes = _violations(sheet, captain, titles, set())
            findings = sorted(codes)
            construction = 10 * in_range + 5 * state["verified_share"] + 5 * state["years_share"] - 3 * len(codes)
        flexibility = None
        if state and state["remaining"] is not None and state["cap"]:
            flexibility = state["remaining"] / state["cap"]
        transactions = None
        tx_detail = "Posted Season 4 log." if season == "4" else "Transaction history for this season is incomplete."
        if tx is not None:
            transactions, tx_detail = _signing(league, team, tx, keys)
        title_count = titles.get(team, 0)
        gm_count = sum(1 for _, p in gm if captain and norm(p) == norm(captain))
        po_count = playoffs.get(team, 0)
        historical = 3 * title_count + 2 * gm_count + po_count
        honors = []
        if title_count:
            honors.append(f"{title_count} title{'s' if title_count != 1 else ''} before Season {season}")
        for s, p in gm:
            if captain and norm(p) == norm(captain):
                honors.append(f"Season {s} Captain/GM of the Year")
        if po_count:
            honors.append(f"{po_count} prior playoff appearance{'s' if po_count != 1 else ''}")
        notable = []
        if tx is not None:
            for m in tx:
                if m.get("team") == team and str(m.get("type") or "").lower() in NOTEWORTHY:
                    notable.append({"date": m.get("d"), "type": m.get("type"), "who": ", ".join(m.get("who") or [])})
            notable = list(reversed(notable[-8:]))
        best = max(values, key=lambda v: v["perYear"]) if values else None
        worst = min(values, key=lambda v: v["perYear"]) if len(values) > 1 else None
        scratches.append({
            "team": team, "captain": captain, "performance": performance, "efficiency": efficiency,
            "construction": construction, "transactions": transactions, "flexibility": flexibility,
            "historical": historical, "values": values, "best": best, "lowest": worst,
            "remaining": state["remaining"] if state else None, "cap": state["cap"] if state else BASE_CAP + titles.get(team, 0),
            "used": state["used"] if state else None, "roster": state["roster"] if state else 0,
            "record": f"{w}–{l}" if gp else None, "games": gp, "tx_detail": tx_detail,
            "honors": honors, "notable": notable, "findings": findings, "rating": rating,
        })

    available = []
    for cid in CURRENT_CATEGORIES:
        n = sum(1 for s in scratches if s[cid] is not None)
        if n >= MIN_TEAMS_FOR_CATEGORY:
            available.append(cid)
        elif 0 < n < MIN_TEAMS_FOR_CATEGORY:
            limitations.append(f"{cid} is listed but not ranked: only {n} captains have enough confirmed data.")

    zmap = {cid: {} for cid in CURRENT_CATEGORIES}
    for cid in available:
        rows = [s for s in scratches if s[cid] is not None]
        zs = _z([s[cid] for s in rows])
        for s, z in zip(rows, zs):
            zmap[cid][s["team"]] = z

    cards = []
    for s in scratches:
        cats = []
        zs = []
        for cid in CURRENT_CATEGORIES:
            raw = s[cid]
            on = cid in available and raw is not None
            if cid == "performance":
                detail = "No games logged this season." if not games else (
                    f"{s['record']} in {s['games']} games." if raw is not None else f"Fewer than {MIN_GAMES_PERFORMANCE} logged games."
                )
            elif cid == "efficiency":
                detail = s["tx_detail"] if False else (
                    f"Mean Game Score per remaining year {raw:.2f} on {len(s['values'])} qualified deals."
                    if raw is not None else f"Fewer than {MIN_QUALIFIED_DEALS} qualified contracts."
                )
            elif cid == "construction":
                detail = f"{s['roster']} listed non-captains ({ROSTER_MIN}–{ROSTER_MAX})." if raw is not None else "No posted contract sheet."
            elif cid == "transactions":
                detail = s["tx_detail"]
            else:
                detail = (
                    f"{s['remaining']} of {s['cap']} tokens remaining."
                    if raw is not None else "Remaining tokens unknown until every token-counting year is posted."
                )
            cats.append({"id": cid, "available": on, "raw": raw, "z": zmap[cid].get(s["team"]) if on else None, "detail": detail})
            if on:
                zs.append(zmap[cid][s["team"]])
        eligible = len(zs) >= MIN_CATEGORIES_FOR_RANK
        score = _mean(zs) if eligible else None
        cards.append({
            **s, "categories": cats, "eligible": eligible, "score": score, "rank": None,
            "ineligible": None if eligible else f"Needs {MIN_CATEGORIES_FOR_RANK} confirmed current-season categories.",
        })

    ranked = sorted([c for c in cards if c["eligible"] and c["score"] is not None],
                    key=lambda c: (-c["score"], -(c["remaining"] if c["remaining"] is not None else -99), c.get("captain") or c["team"]))
    for i, c in enumerate(ranked, 1):
        c["rank"] = i
    ordered = ranked + sorted([c for c in cards if c not in ranked], key=lambda c: c["team"])
    return {
        "season": season,
        "cards": ordered,
        "ranked": ranked,
        "available": available,
        "gamesLogged": len(games),
        "methodology": METHODOLOGY,
        "disclaimer": DISCLAIMER,
        "limitations": limitations,
        "started": bool(ranked),
        "reason": DISCLAIMER if ranked else (limitations[0] if limitations else DISCLAIMER),
    }


def card_for_team(board: dict, team: str) -> dict | None:
    want = norm(team)
    for c in board["cards"]:
        if norm(c["team"]) == want or norm(c["team"].replace("Team ", "")) == want:
            return c
    return None


def player_value(board: dict, name: str) -> dict | None:
    want = norm(name)
    for c in board["cards"]:
        for v in c["values"]:
            if norm(v["player"]) == want:
                return {**v, "team": c["team"]}
    return None


def rankings_text(board: dict) -> str:
    if not board["ranked"]:
        return board["reason"] + "\n" + " ".join(board["limitations"][:2])
    lines = []
    for c in board["ranked"]:
        cap = c["captain"] or "captain unverified"
        left = f"{c['remaining']} tok" if c["remaining"] is not None else "tokens unknown"
        lines.append(f"`{c['rank']}.` **{c['team']}** · {cap} · {left}")
    lines.append("")
    lines.append(board["disclaimer"])
    return "\n".join(lines)


def office_text(card: dict, board: dict) -> str:
    rank = f"#{card['rank']}" if card.get("rank") else "Unranked"
    bits = [f"**{card['team']}** · {card.get('captain') or 'Captain unverified'} · {rank}"]
    if card.get("remaining") is not None:
        rem = card["remaining"]
        if rem < 0:
            bits.append(f"Over cap by **{-rem}** of {card['cap']}.")
        else:
            bits.append(f"Remaining tokens: **{rem}** of {card['cap']}.")
    else:
        bits.append("Remaining tokens unknown until every token-counting year is posted.")
    for cat in card["categories"]:
        raw = "n/a" if cat["raw"] is None else f"{cat['raw']:.2f}"
        bits.append(f"**{cat['id']}**: {raw}. {cat['detail']}")
    bits.append(f"**historical**: {', '.join(card['honors']) or 'No confirmed prior titles, GM awards, or playoff appearances.'}")
    if card.get("best"):
        b = card["best"]
        bits.append(f"Best qualified value: **{b['player']}** {b['perYear']:.2f} Game Score / year ({b['gp']} GP).")
    if card.get("lowest"):
        w = card["lowest"]
        bits.append(f"Lowest qualified value: **{w['player']}** {w['perYear']:.2f} Game Score / year.")
    if card.get("notable"):
        bits.append("Confirmed moves: " + "; ".join(f"{m['type']} {m['who']}" for m in card["notable"][:5]))
    bits.append(board["disclaimer"])
    return "\n".join(bits)


def editorial_facts(board: dict) -> dict:
    rows = []
    for c in board["ranked"][:8]:
        rows.append({
            "rank": c["rank"],
            "team": c["team"],
            "captain": c["captain"],
            "remaining": c["remaining"],
            "best": c["best"]["player"] if c.get("best") else None,
        })
    return {
        "angle": "gm-rankings",
        "kind": "column",
        "season": f"s{board['season']}",
        "sample_size": (
            f"Season {board['season']} Front Office board. "
            + ("No games logged." if not board["gamesLogged"] else f"{board['gamesLogged']} regular-season games.")
        ),
        "disclaimer": board["disclaimer"],
        "rankings": rows,
        "limitations": board["limitations"],
        "related_teams": [c["team"] for c in board["cards"]],
        "related_players": [c["captain"] for c in board["cards"] if c.get("captain")],
        "event_ids": [f"gm-rankings:s{board['season']}"],
        "unknown": ["Unofficial calculated ranks. Official awards and Legacy scores are unchanged."],
    }
