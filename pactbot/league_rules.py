"""Season 4 contract checks for the local import dry run.

Warnings never rewrite a sheet. Disputed prior-option and re-sign cases stay pending.
Unmatched identities stay unverified and are not classified as rookies.
"""
from __future__ import annotations

import re

from pactbot.moves import norm

BASE_CAP = 12
ROSTER_MIN = 4
ROSTER_MAX = 6
PLAYER_OPTION_MAX = 2
TEAM_OPTION_MAX = 1
RESERVE_MAX = 2
STARTER_MAX = 3
NTC_MAX = 2

# Champion team -> title count. A title adds one token to the base cap of 12.
# Filled from the pinned site source at import time; these are the Season 1–3 champions.
DEFAULT_TITLES = {"Team Tone": 1, "Team EJ": 1, "Team Algorithm": 1}


def deal_text(row_or_deal) -> str:
    if isinstance(row_or_deal, (list, tuple)):
        return str(row_or_deal[2] or "")
    return str(row_or_deal or "")


def years_left(row) -> int | None:
    if isinstance(row, (list, tuple)):
        raw = row[3] if len(row) > 3 else None
    else:
        raw = row
    match = re.match(r"\s*(\d+)", str(raw or ""))
    return int(match.group(1)) if match else None


def option_kind(deal: str) -> str | None:
    text = deal_text(deal).lower()
    if "player option" in text:
        return "player"
    if "team option" in text:
        return "team"
    return None


def option_exercised(deal: str) -> bool:
    text = deal_text(deal).lower()
    return bool(re.search(r"exercised|opted in|picked up|option year", text))


def is_reserve(deal: str) -> bool:
    return "reserve" in deal_text(deal).lower()


def is_starter(deal: str) -> bool:
    return "guaranteed starter" in deal_text(deal).lower()


def is_no_trade(deal: str) -> bool:
    text = deal_text(deal).lower()
    return "ntc" in text or "no-trade" in text or "no trade" in text


def expected_cap(team: str, titles: dict | None = None) -> int:
    table = DEFAULT_TITLES if titles is None else titles
    return BASE_CAP + int(table.get(team, 0))


def resolve_name(display, gamertag, aliases: dict) -> tuple[str | None, str]:
    """Return (gamertag or None, status).

    status is verified, alias, or unverified. A sheet gamertag wins. Otherwise an
    alias match is applied before any rookie check. Guesses in sheet notes are ignored.
    """
    if gamertag:
        return str(gamertag), "verified"
    key = norm(display)
    if key and key in aliases:
        return aliases[key], "alias"
    return None, "unverified"


def award_names(awards_by_season: dict, aliases: dict) -> set[str]:
    """Award winners from every season, resolved through aliases."""
    names = set()
    for awards in (awards_by_season or {}).values():
        for award in awards or []:
            players = award.get("players") or award.get("w") or []
            for player in players:
                if isinstance(player, (list, tuple)):
                    player = player[0] if player else ""
                resolved, status = resolve_name(player, player, aliases)
                if status != "unverified" and resolved:
                    names.add(norm(resolved))
                elif player:
                    names.add(norm(player))
                    alias, alias_status = resolve_name(player, None, aliases)
                    if alias_status == "alias" and alias:
                        names.add(norm(alias))
    return names


def is_returning_expired(note: str, deal: str) -> bool:
    text = f"{note or ''} {deal or ''}".lower()
    return bool(re.search(
        r"deal ended|back on a|signed back|back from|returning|after his .* ended|after .* deal ended",
        text,
    ))


def evaluate_contract(player: dict, context: dict) -> list[dict]:
    """Findings for one current contract. Does not change the stored row."""
    findings = []
    aliases = context.get("aliases") or {}
    awards = context.get("award_names") or set()
    played = context.get("box_players") or set()
    display = player.get("display") or player.get("gamertag")
    gamertag, identity = resolve_name(display, player.get("gamertag"), aliases)
    deal = player.get("deal") or ""
    note = player.get("note") or ""
    sheet_status = player.get("sheet_status") or "ok"

    if identity == "unverified":
        findings.append({
            "code": "unverified_identity",
            "player": display,
            "detail": "No sheet gamertag and no alias match. Left unverified.",
        })
    elif identity == "alias":
        findings.append({
            "code": "alias_matched",
            "player": gamertag,
            "detail": f"Matched alias {display} before any rookie check.",
        })

    if sheet_status in ("warn", "bad") and note:
        findings.append({
            "code": "sheet_warning",
            "player": gamertag or display,
            "detail": note,
        })

    if option_exercised(deal) or "option year" in note.lower() or "team-option year" in note.lower():
        findings.append({
            "code": "pending_prior_option",
            "player": gamertag or display,
            "detail": "Whether a prior exercised team option counts this season is pending cutcarter.",
        })

    if is_returning_expired(note, deal):
        findings.append({
            "code": "pending_resign",
            "player": gamertag or display,
            "detail": "Whether a returning expired player consumes the re-sign is pending cutcarter.",
        })

    kind = option_kind(deal)
    years = player.get("years_left")
    if years is None:
        years = years_left(["", "", deal, player.get("years")])
    if kind == "player" and identity != "unverified" and gamertag and norm(gamertag) not in awards:
        findings.append({
            "code": "player_option_ineligible",
            "player": gamertag,
            "detail": "Player options are for award winners across all seasons.",
        })
    if kind == "team" and years not in (None, 1) and not option_exercised(deal):
        findings.append({
            "code": "team_option_years",
            "player": gamertag or display,
            "detail": "Team options only go on a 1-year deal.",
        })

    # Rookie check only after alias resolution, and never for an unverified identity.
    if identity != "unverified" and gamertag and norm(gamertag) not in played and not is_reserve(deal):
        if re.search(r"new to the league|no box scores", note.lower()):
            findings.append({
                "code": "rookie_not_reserve",
                "player": gamertag,
                "detail": "New players signed right away must be on a reserve deal.",
            })
    return findings


def evaluate_team(team: dict, context: dict) -> list[dict]:
    """Team findings: cap is 12 plus titles, roster counts noncaptains, benches excluded."""
    findings = []
    name = team["team"]
    captain = team.get("captain")
    titles = context.get("titles")
    cap = expected_cap(name, titles)
    sheet_cap = team.get("cap")
    if sheet_cap is not None and int(sheet_cap) != cap:
        findings.append({
            "code": "cap_mismatch",
            "team": name,
            "detail": f"Sheet cap {sheet_cap} does not match 12 plus titles ({cap}).",
        })

    tokens = 0
    roster = 0
    player_options = 0
    team_options = 0
    reserves = 0
    starters = 0
    ntcs = 0
    for row in team.get("contracts") or []:
        if row.get("status") not in (None, "active", "reserve", "benched", "pending"):
            continue
        gamertag = row.get("gamertag")
        is_captain = bool(captain) and norm(gamertag) == norm(captain)
        years = row.get("years_left") or 0
        if not is_captain:
            tokens += int(years)
        benched = row.get("bench_status") == "commissioner_benched"
        if not is_captain and not benched:
            roster += 1
        deal = row.get("deal") or ""
        kind = row.get("option") or option_kind(deal)
        if kind == "player" and not option_exercised(deal):
            player_options += 1
        if kind == "team" and not option_exercised(deal):
            team_options += 1
        if row.get("reserve") or is_reserve(deal):
            reserves += 1
        if row.get("guaranteed_starter") or is_starter(deal):
            starters += 1
        if row.get("no_trade") or is_no_trade(deal):
            ntcs += 1
        findings.extend(evaluate_contract(row, context))

    posted = team.get("used")
    if tokens > cap:
        findings.append({
            "code": "over_cap",
            "team": name,
            "detail": f"{tokens} tokens, over the cap of {cap}.",
        })
    if isinstance(posted, int) and posted != tokens:
        findings.append({
            "code": "posted_used_mismatch",
            "team": name,
            "detail": f"Posted used {posted} differs from {tokens} years left, captain excluded.",
        })
    if roster > ROSTER_MAX:
        findings.append({
            "code": "roster_over",
            "team": name,
            "detail": f"{roster} noncaptains, max {ROSTER_MAX}. Commissioner-confirmed benches are excluded.",
        })
    if roster < ROSTER_MIN:
        findings.append({
            "code": "roster_under",
            "team": name,
            "detail": f"{roster} noncaptains, minimum {ROSTER_MIN}.",
        })
    if player_options > PLAYER_OPTION_MAX:
        findings.append({
            "code": "player_option_limit",
            "team": name,
            "detail": f"{player_options} player options, max {PLAYER_OPTION_MAX}.",
        })
    if team_options > TEAM_OPTION_MAX:
        findings.append({
            "code": "team_option_limit",
            "team": name,
            "detail": f"{team_options} open team options, max {TEAM_OPTION_MAX}.",
        })
    if reserves > RESERVE_MAX:
        findings.append({
            "code": "reserve_limit",
            "team": name,
            "detail": f"{reserves} reserve deals, max {RESERVE_MAX}.",
        })
    if starters > STARTER_MAX:
        findings.append({
            "code": "starter_limit",
            "team": name,
            "detail": f"{starters} guaranteed starters, max {STARTER_MAX}.",
        })
    if ntcs > NTC_MAX:
        findings.append({
            "code": "ntc_limit",
            "team": name,
            "detail": f"{ntcs} no-trade clauses, max {NTC_MAX}.",
        })
    # Stable order for fixture comparison.
    return findings


def evaluate_league(teams: list[dict], context: dict) -> dict:
    by_team = {}
    for team in teams:
        by_team[team["team"]] = evaluate_team(team, context)
    return by_team
