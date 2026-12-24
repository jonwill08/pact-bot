"""League moves (signings, releases, trades, contract changes) applied to pact-stats league_moves.json.

Pure data code, no Discord and no network, so it is unit tested directly. The file format is documented in the
pact-stats README ("Transactions and contracts: league_moves.json"):

  TX          [{d, team, type, who[], note}, ...]                     the transaction log, oldest first
  CONTRACTS3  [{team, used, cap, note, rows, fix}, ...]               rows: [display, gamertag|null, deal, years|null, status, why]
  CAPT3       {"Team EJ": "wristfroze5379", ...}                      captains
  CONTRACTS4  same shape as CONTRACTS3: the Season 4 sheets teams posted before the season
  FREE_AGENTS [[name, gamertag|null, note], ...]                      the Discord Free Agents role

Moves land in CONTRACTS4 once it has any sheets (book_key), otherwise in CONTRACTS3. Gamertag lookups read both.

A move is a plain dict:

  {"kind": "sign", "team": "Team Mace", "player": "GGucci187", "years": 1, "reserve": true,
   "option": null | "player" | "team", "guaranteed_starter": false, "no_trade": false, "display": "", "uncertain": ""}
  {"kind": "release", "team": "Team Vee", "player": "X-iEatBots-X", "release_type": "Released" | "Waived" | "Cut"}
  {"kind": "trade", "teams": ["Team Ahmad", "Team EJ"],
   "pieces": [{"player": "omgimsobricked", "from": "Team Ahmad", "to": "Team EJ"}, ...]}
  {"kind": "contract_change", "team": "Team Cut", "player": "bruisercarter",
   "change": "re-sign" | "extension" | "option", "years": 4, "option": "player", "option_exercised": "team", ...}

Every move may also carry "date" (TX display date, e.g. "Dec 16 · 9:30 PM") and "note" (one plain sentence).
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import re

KEYS = ("TX", "CONTRACTS3", "CAPT3", "CONTRACTS4", "FREE_AGENTS_NOTE", "FREE_AGENTS")
GONE = ("Gone", "Cut", "Released")
KINDS = ("sign", "release", "trade", "contract_change")
TX_TYPES = {"sign": ("Signed",), "release": ("Released", "Waived", "Cut"), "trade": ("Trade",),
            "contract_change": ("Re-signed", "Extension", "Option")}
MONTHS = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}
# Season 4 roster size, not counting the captain: at most 8 players with the captain (Jon, Dec 22).
# The one place to change it; every check and AI fact reads these. Keep in step with the site's rules.json.
ROSTER_MIN = 4
ROSTER_MAX = 7
DUP_DAYS = 10  # a matching log entry within this many days counts as the same move


class MovesMissing(Exception):
    """league_moves.json isn't on pact-stats main yet (the data-move PR isn't merged)."""


MISSING_TEXT = ("league_moves.json isn't on the site repo yet (the pact-stats data-move PR, which moves transactions "
                "and contracts out of tpl.html, isn't merged). Nothing was saved.")


# ---------------------------------------------------------------- file format

def _j(v) -> str:
    return json.dumps(v, ensure_ascii=False)


def dump_moves(m: dict) -> str:
    """Same layout as pact-stats scripts/format_moves.py: one transaction / contract row per line."""
    parts = []
    for k in list(KEYS) + [k for k in m if k not in KEYS]:
        if k not in m:
            continue
        v = m[k]
        if k in ("TX", "FREE_AGENTS"):
            body = "[\n" + ",\n".join("  " + _j(e) for e in v) + "\n ]" if v else "[]"
        elif k in ("CONTRACTS3", "CONTRACTS4"):
            teams = []
            for t in v:
                fields = []
                for fk, fv in t.items():
                    if fk == "rows":
                        rows = "[\n" + ",\n".join("   " + _j(r) for r in fv) + "\n  ]" if fv else "[]"
                        fields.append(_j(fk) + ": " + rows)
                    else:
                        fields.append(_j(fk) + ": " + _j(fv))
                teams.append("  {" + ", ".join(fields) + "}")
            body = "[\n" + ",\n".join(teams) + "\n ]" if teams else "[]"
        elif isinstance(v, dict):
            body = "{\n" + ",\n".join("  " + _j(a) + ": " + _j(b) for a, b in v.items()) + "\n }" if v else "{}"
        else:
            body = _j(v)
        parts.append(" " + _j(k) + ": " + body)
    return "{\n" + ",\n".join(parts) + "\n}\n"


def load_moves(text: str) -> dict:
    m = json.loads(text)
    if not isinstance(m, dict) or not isinstance(m.get("TX"), list) or not isinstance(m.get("CONTRACTS3"), list):
        raise ValueError("league_moves.json has no TX / CONTRACTS3 lists")
    m.setdefault("CAPT3", {})
    return m


# ---------------------------------------------------------------- names

def norm(s) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def short(team: str) -> str:
    return re.sub(r"^team\s+", "", str(team or ""), flags=re.I).strip() or str(team or "")


def book_key(m: dict) -> str:
    """Where moves land: the Season 4 sheets once teams have posted them, else the Season 3 book."""
    return "CONTRACTS4" if m.get("CONTRACTS4") else "CONTRACTS3"


def book(m: dict) -> list[dict]:
    return m.get(book_key(m)) or []


def all_sheets(m: dict) -> list[dict]:
    """Every team sheet in both books, newest first (for gamertag lookups, not for current rosters)."""
    return list(m.get("CONTRACTS4") or []) + list(m.get("CONTRACTS3") or [])


def teams(m: dict) -> list[str]:
    return list(dict.fromkeys(t["team"] for t in (m.get("CONTRACTS3") or []) + (m.get("CONTRACTS4") or [])))


def canon_team(name, m: dict) -> str | None:
    """'Mace', 'team mace', 'Team Mace (SonSonder)', 'SonSonder' -> 'Team Mace'. None if no team matches."""
    if not name:
        return None
    raw = re.sub(r"\(.*?\)", "", str(name))
    key = norm(re.sub(r"^\s*team\s+", "", raw, flags=re.I))
    if not key:
        return None
    for t in teams(m):
        if norm(short(t)) == key or norm(t) == key:
            return t
    for t, cap in (m.get("CAPT3") or {}).items():
        if norm(cap) == key:
            return t
    hits = [t for t in teams(m) if key in norm(short(t)) or (len(norm(short(t))) >= 3 and norm(short(t)) in key)]
    return hits[0] if len(hits) == 1 else None


def team_obj(m: dict, team: str) -> dict | None:
    return next((t for t in book(m) if t["team"] == team), None)


def active(row: list) -> bool:
    return str(row[0]) not in GONE and "expired" not in str(row[2] or "")


def row_key(row: list) -> str:
    return norm(row[1] or row[0])


def same_player(row: list, player: str) -> bool:
    p = norm(player)
    return bool(p) and (norm(row[1]) == p or (not row[1] and norm(row[0]) == p) or norm(row[0]) == p)


def find_active(m: dict, player: str, team: str | None = None) -> list[tuple[dict, int]]:
    out = []
    for t in book(m):
        if team and t["team"] != team:
            continue
        for i, r in enumerate(t.get("rows", [])):
            if active(r) and same_player(r, player):
                out.append((t, i))
    return out


def known_gamertags(m: dict, league_raw: dict | None = None) -> dict:
    """normalized -> gamertag, from contract rows, captains and every player in league.json."""
    out = {}
    for t in all_sheets(m):
        for r in t.get("rows", []):
            if r[1]:
                out.setdefault(norm(r[1]), r[1])
    for c in (m.get("CAPT3") or {}).values():
        out.setdefault(norm(c), c)
    for name, tag in ((league_raw or {}).get("aliases") or {}).items():  # "Baron Davis" -> GGucci187
        if isinstance(tag, str) and tag:
            out.setdefault(norm(name), tag)
    for s in ((league_raw or {}).get("seasons") or {}).values():
        for p in s.get("players", []) + s.get("po_players", []):
            out.setdefault(norm(p.get("player")), p.get("player"))
        for ros in (s.get("rosters") or {}).values():
            for p in ros:
                out.setdefault(norm(p), p)
    return out


def recording_season(league_raw: dict | None) -> dict:
    raw = league_raw or {}
    season = str(raw.get("recording_season") or raw.get("current_season") or "")
    return (raw.get("seasons") or {}).get(season) or {}


def in_season(league_raw: dict | None) -> bool:
    """True from the recording season's first logged game until its champion is decided."""
    return recording_season(league_raw).get("status") == "in progress"


def in_playoffs(league_raw: dict | None) -> bool:
    """True from the recording season's first logged playoff game until its champion is decided."""
    return in_season(league_raw) and any(g.get("playoff") for g in recording_season(league_raw).get("games") or [])


def box_score_players(league_raw: dict | None) -> set[str]:
    out = set()
    for s in ((league_raw or {}).get("seasons") or {}).values():
        for p in s.get("players", []) + s.get("po_players", []):
            out.add(norm(p.get("player")))
    return out


def award_winners(league_raw: dict | None) -> set[str]:
    out = set()
    for s in ((league_raw or {}).get("seasons") or {}).values():
        for a in s.get("awards", []) or []:
            for p in a.get("players", []) or []:
                out.add(norm(p))
    return out


# The league's first-round picks, who can sign for 4 years without an award (Jon's list, Dec 24).
# This isn't the first round of the Season 1 draft in league.json: that has other names and misses later seasons.
FIRST_ROUND_PICKS = ("BLACKMIGO141", "IvFlight", "Symmph", "jolo117", "vNard0_", "omgimsobricked", "Julian Stephens Jr", "rkwilli35_")


def first_rounders() -> set[str]:
    return {norm(p) for p in FIRST_ROUND_PICKS}


# ---------------------------------------------------------------- dates

def tx_date(when: dt.datetime) -> str:
    """'Dec 16 · 9:30 PM' (no leading zeros), the format the log already uses."""
    h = when.hour % 12 or 12
    return f"{when.strftime('%b')} {when.day} · {h}:{when.minute:02d} {'PM' if when.hour >= 12 else 'AM'}"


def parse_tx_date(s: str, ref: dt.date) -> dt.date | None:
    m = re.match(r"\s*([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})", s or "")
    if not m or m.group(1).lower() not in MONTHS:
        return None
    mon, day = MONTHS[m.group(1).lower()], int(m.group(2))
    for year in (ref.year, ref.year - 1):
        try:
            d = dt.date(year, mon, day)
        except ValueError:
            continue
        if d <= ref + dt.timedelta(days=1):
            return d
    return None


# ---------------------------------------------------------------- deals

def years_text(n) -> str | None:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return None
    return f"{n} yr" if n == 1 else f"{n} yrs"


def years_of(row: list) -> int:
    m = re.match(r"\s*(\d+)", str(row[3] or ""))
    return int(m.group(1)) if m else 0


def deal_text(mv: dict) -> str:
    parts = []
    yt = years_text(mv.get("years"))
    head = yt or "Years not posted"
    if mv.get("option") in ("player", "team"):
        head += f" + {mv['option']} option"
    parts.append(head)
    if mv.get("reserve"):
        parts.append("reserve")
    if mv.get("guaranteed_starter"):
        parts.append("guaranteed starter")
    if mv.get("no_trade"):
        parts.append("NTC")
    return " · ".join(parts)


def clean_move(mv: dict) -> dict:
    """Normalize the fields a model or a tool call gave us. Unknown keys are dropped."""
    k = str(mv.get("kind") or "").lower().replace("-", "_").replace(" ", "_")
    k = {"signing": "sign", "signed": "sign", "waive": "release", "waived": "release", "cut": "release", "released": "release",
         "drop": "release", "contract": "contract_change", "resign": "contract_change", "re_sign": "contract_change",
         "extension": "contract_change", "extend": "contract_change", "option": "contract_change"}.get(k, k)
    out = {"kind": k}
    for f in ("team", "player", "display", "date", "note", "uncertain"):
        if mv.get(f):
            out[f] = str(mv[f]).strip()
    if mv.get("years") not in (None, "", 0, "0"):
        try:
            out["years"] = int(str(mv["years"]).split()[0])
        except ValueError:
            pass
    opt = str(mv.get("option") or "").lower()
    if opt.startswith("player"):
        out["option"] = "player"
    elif opt.startswith("team"):
        out["option"] = "team"
    for f in ("reserve", "guaranteed_starter", "no_trade"):
        if mv.get(f):
            out[f] = True
    if k == "release":
        rt = str(mv.get("release_type") or mv.get("kind_word") or "").lower()
        out["release_type"] = "Waived" if rt.startswith("waiv") else "Cut" if rt.startswith("cut") else "Released"
    if k == "contract_change":
        ch = str(mv.get("change") or "").lower().replace("-", "").replace(" ", "")
        out["change"] = ("extension" if ch.startswith("exten") else "option" if "option" in ch else "re-sign")
        ox = str(mv.get("option_exercised") or "").lower()
        if ox.startswith(("player", "team")):
            out["option_exercised"] = "player" if ox.startswith("player") else "team"
    if k == "trade":
        pcs = []
        for p in mv.get("pieces") or []:
            if not isinstance(p, dict) or not p.get("player"):
                continue
            pcs.append({x: str(p[x]).strip() for x in ("player", "from", "to") if p.get(x)} |
                       ({"other": True} if p.get("other") else {}))
        out["pieces"] = pcs
        tl = [str(t) for t in (mv.get("teams") or []) if t]
        for p in pcs:
            for x in ("from", "to"):
                if p.get(x) and p[x] not in tl:
                    tl.append(p[x])
        out["teams"] = tl
    return out


def canon_move(mv: dict, m: dict, tags: dict | None = None) -> dict:
    """Map team names to 'Team X' and player names to known gamertags. Notes anything unmatched in 'uncertain'."""
    mv = clean_move(mv)
    unsure = [mv["uncertain"]] if mv.get("uncertain") else []
    tags = tags or {}

    def team(n):
        t = canon_team(n, m)
        if not t and n:
            unsure.append(f"no team called {n} on the contract sheets")
        return t or n

    def player(n):
        if not n:
            return n
        hit = tags.get(norm(n))
        if hit:
            return hit
        for t in all_sheets(m):  # a display name on a sheet ("Bru") with its gamertag
            for r in t.get("rows", []):
                if r[1] and norm(r[0]) == norm(n):
                    return r[1]
        unsure.append(f"{n} isn't a gamertag I know")
        return n

    if mv.get("team"):
        mv["team"] = team(mv["team"])
    if mv.get("player"):
        mv["player"] = player(mv["player"])
    if mv["kind"] == "trade":
        for p in mv.get("pieces", []):
            if not p.get("other"):
                p["player"] = player(p["player"])
            for x in ("from", "to"):
                if p.get(x):
                    p[x] = team(p[x])
        mv["teams"] = [team(t) for t in mv.get("teams", [])]
        mv["teams"] = list(dict.fromkeys(mv["teams"]))
    if unsure:
        mv["uncertain"] = "; ".join(dict.fromkeys(u for u in unsure if u))
    return mv


# ---------------------------------------------------------------- describing

def describe(mv: dict) -> str:
    k = mv.get("kind")
    who = mv.get("player") or "?"
    if mv.get("display") and norm(mv["display"]) != norm(who):
        who += f" ({mv['display']})"
    if k == "sign":
        bits = [years_text(mv.get("years")) or "years not posted"]
        if mv.get("option"):
            bits.append(f"{mv['option']} option")
        if mv.get("reserve"):
            bits.insert(0, "reserve")
        if mv.get("guaranteed_starter"):
            bits.append("guaranteed starter")
        if mv.get("no_trade"):
            bits.append("NTC")
        return f"{short(mv.get('team'))} signs {who}, " + ", ".join(bits)
    if k == "release":
        verb = {"Waived": "waives", "Cut": "cuts"}.get(mv.get("release_type"), "releases")
        return f"{short(mv.get('team'))} {verb} {who}"
    if k == "trade":
        by_to: dict[str, list[str]] = {}
        for p in mv.get("pieces", []):
            by_to.setdefault(p.get("to") or "?", []).append(p["player"] + (f" (from {short(p['from'])})" if p.get("from") else ""))
        legs = "; ".join(f"{short(t)} gets {', '.join(v)}" for t, v in by_to.items())
        return f"Trade: {legs}" if legs else "Trade (pieces not clear)"
    if k == "contract_change":
        ch = mv.get("change")
        if ch == "option":
            o = mv.get("option_exercised") or mv.get("option") or "an"
            return f"{short(mv.get('team'))}: {who} {o} option exercised" + (f", {years_text(mv.get('years'))}" if mv.get("years") else "")
        verb = "extends" if ch == "extension" else "re-signs"
        bits = [years_text(mv.get("years")) or "years not posted"]
        if mv.get("option"):
            bits.append(f"{mv['option']} option")
        if mv.get("guaranteed_starter"):
            bits.append("guaranteed starter")
        if mv.get("no_trade"):
            bits.append("NTC")
        if mv.get("reserve"):
            bits.append("reserve")
        return f"{short(mv.get('team'))} {verb} {who}, " + ", ".join(bits)
    return f"Unknown move: {mv}"


def move_players(mv: dict) -> list[str]:
    if mv.get("kind") == "trade":
        return [p["player"] for p in mv.get("pieces", []) if not p.get("other")]
    return [mv["player"]] if mv.get("player") else []


def move_teams(mv: dict) -> list[str]:
    return list(mv.get("teams") or []) if mv.get("kind") == "trade" else ([mv["team"]] if mv.get("team") else [])


# ---------------------------------------------------------------- duplicates and warnings

def duplicate_of(mv: dict, m: dict, today: dt.date | None = None) -> str | None:
    """A reason string when this move already looks recorded in league_moves.json, else None."""
    today = today or dt.date.today()
    k = mv.get("kind")
    types = TX_TYPES.get(k, ())
    players = {norm(p) for p in move_players(mv)}
    tms = set(move_teams(mv))
    when = parse_tx_date(mv.get("date") or "", today)
    for e in m.get("TX", []):
        if e.get("type") not in types:
            continue
        who = {norm(w) for w in e.get("who", [])}
        if not players or not (players & who):
            continue
        if k == "trade":
            if not players <= who and e.get("team") not in tms:
                continue
        elif e.get("team") not in tms:
            continue
        if k == "contract_change" and mv.get("change"):
            want = {"re-sign": "Re-signed", "extension": "Extension", "option": "Option"}[mv["change"]]
            if e.get("type") != want:
                continue
        ed = parse_tx_date(e.get("d") or "", today)
        if when and ed and abs((when - ed).days) > DUP_DAYS:
            continue
        return f"looks like it's already in the log: {e.get('d')} {e.get('team')} {e.get('type')} {', '.join(e.get('who', []))}"
    if k == "sign" and mv.get("team") and mv.get("player") and find_active(m, mv["player"], mv["team"]):
        return f"{mv['player']} is already on {mv['team']}'s sheet"
    if k == "release" and mv.get("team") and mv.get("player"):
        t = team_obj(m, mv["team"])
        if t and not find_active(m, mv["player"], mv["team"]) and any(same_player(r, mv["player"]) for r in t.get("rows", [])):
            return f"{mv['player']} is already off {mv['team']}'s sheet"
    return None


def _count(rows, test) -> int:
    return sum(1 for r in rows if active(r) and test(str(r[2] or "").lower()))


def _counts_against_budget(t: dict, row: list, captain: str | None) -> bool:
    return (active(row) and norm(row[1]) != norm(captain)
            and norm(row[1]) not in t.get("_confirmed_benches", ()))


def tokens_used(t: dict, captain: str | None = None) -> int:
    return sum(years_of(r) for r in t.get("rows", []) if _counts_against_budget(t, r, captain))


def limits(t: dict, captain: str | None) -> dict:
    rows = t.get("rows", [])
    return {"tokens": tokens_used(t, captain),
            "reserves": _count(rows, lambda d: "reserve" in d),
            "starters": _count(rows, lambda d: "guaranteed starter" in d),
            "ntc": _count(rows, lambda d: "ntc" in d or "no-trade" in d),
            "players": sum(1 for r in rows if _counts_against_budget(t, r, captain))}


def warnings(mv: dict, m: dict, league_raw: dict | None = None, today: dt.date | None = None) -> list[str]:
    """Rule problems. They never block a move; they go on the proposal with ⚠️."""
    out: list[str] = []
    k = mv.get("kind")
    if k not in KINDS:
        return [f"unknown move type {k!r}"]
    for t in move_teams(mv):
        if not team_obj(m, t):
            out.append(f"{t} has no contract sheet")
    dup = duplicate_of(mv, m, today)
    if dup:
        out.append(f"Possible duplicate: {dup}")
    winners, firsts, played = award_winners(league_raw), first_rounders(), box_score_players(league_raw)
    p = mv.get("player")
    if k == "release" and p and mv.get("team") and team_obj(m, mv["team"]) and not find_active(m, p, mv["team"]):
        if not any(same_player(r, p) for r in team_obj(m, mv["team"]).get("rows", [])):
            out.append(f"{p} isn't on {mv['team']}'s sheet")
    if k == "sign" and p:
        for t, _ in find_active(m, p):
            if t["team"] != mv.get("team"):
                out.append(f"{p} is still under contract with {t['team']} on the site")
        # Only in-season free agents need a reserve deal (Jon, Dec 23). Offseason signings can be on any deal.
        if in_season(league_raw) and not mv.get("reserve") and norm(p) not in played and not any(same_player(r, p) for t in all_sheets(m) for r in t["rows"]):
            out.append(f"{p} looks new to the league (no box scores): new players signed during the season must be on a reserve deal")
    if k in ("sign", "contract_change") and p:
        if mv.get("option") == "player" and norm(p) not in winners:
            out.append(f"player options are for award winners, and {p} has no award on file")
        y = mv.get("years") or 0
        if y >= 4 and norm(p) not in winners and norm(p) not in firsts:
            out.append(f"4-year deals are for award winners and first-round picks; {p} is neither on file")
        if y > 4:
            out.append(f"{y} years is over the 4-year max")
        # A reserve can sign a new deal in the offseason, just not during the season or playoffs (Jon, Dec 24).
        if in_season(league_raw) and k == "contract_change" and mv.get("change") == "re-sign" and mv.get("team"):
            for t, i in find_active(m, p, mv["team"]):
                if "reserve" in str(t["rows"][i][2]).lower():
                    out.append(f"{p} is on a reserve deal, and reserve deals can't be re-signed during the season or playoffs")
    if k == "trade":
        # The trade deadline is when the playoffs start (Jon, Dec 24).
        if in_playoffs(league_raw):
            out.append("the trade deadline has passed: it's when the playoffs start")
        for pc in mv.get("pieces", []):
            if pc.get("other"):
                continue
            hits = find_active(m, pc["player"], pc.get("from"))
            if pc.get("from") and not hits:
                out.append(f"{pc['player']} isn't on {pc['from']}'s sheet")
            for t, i in hits:
                d = str(t["rows"][i][2]).lower()
                if "ntc" in d or "no-trade" in d or "no trade" in d:
                    out.append(f"{pc['player']} has a no-trade clause")
        if len(mv.get("pieces", [])) < 2:
            out.append("only one side of the trade is listed")
    # after-the-move limits, on a copy. Only limits this move pushes further over count, so a sheet that was
    # already over (stale posted sheets) doesn't warn on every unrelated move.
    try:
        after, _ = apply_move(copy.deepcopy(m), mv, "check", today=today)
    except Exception:
        after = None
    if after:
        for t in move_teams(mv):
            ta, tb = team_obj(after, t), team_obj(m, t)
            if not ta:
                continue
            la = limits(ta, (after.get("CAPT3") or {}).get(t))
            lb = limits(tb, (m.get("CAPT3") or {}).get(t)) if tb else {x: 0 for x in la}
            cap = ta.get("cap") or 12
            for key, mx, text in (("tokens", cap, "{t} would be at {n} tokens (years left on the sheet), over its cap of {mx}"),
                                  ("reserves", 2, "{t} would have {n} reserve deals (max 2)"),
                                  ("starters", 3, "{t} would have {n} guaranteed starters (max 3)"),
                                  ("ntc", 2, "{t} would have {n} no-trade clauses (max 2)"),
                                  ("players", ROSTER_MAX, "{t} would have {n} players on the sheet, not counting the captain (max {mx})")):
                n = la[key]
                if n > mx and n > lb[key]:
                    out.append(text.format(t=t, n=n, mx=mx))
    return list(dict.fromkeys(out))


# ---------------------------------------------------------------- applying

def _sync_used(t: dict, before_used: int, captain: str | None) -> None:
    """Keep the posted token count in step, but only when it already matched the sheet's years before the move."""
    if isinstance(t.get("used"), int) and t["used"] == before_used:
        t["used"] = tokens_used(t, captain)


def _status(why: str) -> str:
    return "warn" if why else "ok"


def apply_move(m: dict, mv: dict, approver: str, today: dt.date | None = None) -> tuple[dict, dict]:
    """Apply one move to the data (in place) and return (data, the TX entry added)."""
    today = today or dt.date.today()
    k = mv.get("kind")
    d = mv.get("date") or f"{today.strftime('%b')} {today.day}"
    caps = m.get("CAPT3") or {}
    why = mv.get("uncertain") or ""
    note = (mv.get("note") or "").strip()
    snapshot = {t["team"]: tokens_used(t, caps.get(t["team"])) for t in book(m)}

    def touch(team):
        t = team_obj(m, team)
        if t is not None:
            _sync_used(t, snapshot.get(team, -1), caps.get(team))

    def ensure_team(team):
        t = team_obj(m, team)
        if t is None:
            old = next((x for x in m.get("CONTRACTS3", []) if x["team"] == team), None)
            t = {"team": team, "used": None, "cap": (old or {}).get("cap") or 12, "note": f"added by PactBot {d}", "rows": [], "fix": ""}
            m.setdefault(book_key(m), []).append(t)
        return t

    if k == "sign":
        t = ensure_team(mv["team"])
        row = [mv.get("display") or mv["player"], mv["player"], deal_text(mv) + f" · signed {d.split(' · ')[0]}",
               years_text(mv.get("years")), _status(why), why]
        idx = next((i for i, r in enumerate(t["rows"]) if same_player(r, mv["player"]) and active(r)), None)
        if idx is None:
            idx = next((i for i, r in enumerate(t["rows"]) if not active(r) and same_player(r, mv["player"])), None)
        if idx is None:
            t["rows"].append(row)
        else:
            t["rows"][idx] = row
        touch(mv["team"])
        # A signed player leaves the free-agent list the site shows (FREE_AGENTS: [name, gamertag, note]).
        if m.get("FREE_AGENTS"):
            m["FREE_AGENTS"] = [r for r in m["FREE_AGENTS"]
                                if not (same_player(r, mv["player"]) or (mv.get("display") and same_player(r, mv["display"])))]
        tx = {"d": d, "team": mv["team"], "type": "Signed", "who": [mv["player"]],
              "note": note or f"{short(mv['team'])} signs {mv['player']} ({deal_text(mv)})."}
    elif k == "release":
        rt = mv.get("release_type") or "Released"
        t = ensure_team(mv["team"])
        hits = find_active(m, mv["player"], mv["team"])
        for tt, i in hits:
            r = tt["rows"][i]
            tt["rows"][i] = ["Cut" if rt == "Cut" else "Released", r[1] or r[0], f"{rt} {d.split(' · ')[0]}", None, _status(why), why]
        if not hits:
            t["rows"].append(["Cut" if rt == "Cut" else "Released", mv["player"], f"{rt} {d.split(' · ')[0]}", None, "warn",
                              why or "Wasn't on this sheet before the release."])
        touch(mv["team"])
        verb = {"Waived": "waives", "Cut": "cuts"}.get(rt, "releases")
        tx = {"d": d, "team": mv["team"], "type": rt, "who": [mv["player"]], "note": note or f"{short(mv['team'])} {verb} {mv['player']}."}
    elif k == "trade":
        who = []
        for pc in mv.get("pieces", []):
            if pc.get("other"):
                continue
            who.append(pc["player"])
            src = pc.get("from")
            dst = pc.get("to")
            hits = find_active(m, pc["player"], src) if src else find_active(m, pc["player"])
            old = None
            for tt, i in hits[:1]:
                old = tt["rows"][i]
                src = src or tt["team"]
                tt["rows"][i] = ["Gone", old[1] or old[0], "Traded", None, "ok", f"Sent to {dst} on {d.split(' · ')[0]}."]
            if dst:
                t = ensure_team(dst)
                if old:
                    deal = re.sub(r"\s*·\s*from \w[\w ]*$", "", str(old[2])) + (f" · from {short(src)}" if src else "")
                    new = [old[0], old[1] or old[0], deal, old[3], _status(why), why]
                else:
                    new = [pc["player"], pc["player"], "Acquired by trade · terms not on file" + (f" · from {short(src)}" if src else ""),
                           None, "warn", why or "His contract wasn't on the old team's sheet."]
                idx = next((i for i, r in enumerate(t["rows"]) if not active(r) and same_player(r, pc["player"])), None)
                if idx is None:
                    t["rows"].append(new)
                else:
                    t["rows"][idx] = new
        for team in move_teams(mv):
            touch(team)
        legs = {}
        for pc in mv.get("pieces", []):
            legs.setdefault(pc.get("to") or "?", []).append(pc["player"])
        auto = "; ".join(f"{short(t)} gets {', '.join(v)}" for t, v in legs.items())
        tx = {"d": d, "team": (mv.get("teams") or ["League"])[0], "type": "Trade", "who": who, "note": note or f"Trade: {auto}."}
    elif k == "contract_change":
        ch = mv.get("change") or "re-sign"
        t = ensure_team(mv["team"])
        hits = find_active(m, mv["player"], mv["team"])
        day = d.split(" · ")[0]
        if ch == "option":
            o = mv.get("option_exercised") or mv.get("option") or "team"
            if hits:
                tt, i = hits[0]
                r = tt["rows"][i]
                deal = re.sub(r"\s*\+?\s*(player|team) option", "", str(r[2])).strip(" ·")
                yt = years_text(mv.get("years")) or r[3]
                tt["rows"][i] = [r[0], r[1], f"{deal} · {o} option exercised {day}".strip(" ·"), yt, _status(why), why]
            else:
                t["rows"].append([mv.get("display") or mv["player"], mv["player"], f"{o} option exercised {day}",
                                  years_text(mv.get("years")), "warn", why or "Wasn't on this sheet before."])
            ttype, verb = "Option", f"exercises {mv['player']}'s {o} option"
        else:
            tag = "(re-signed)" if ch == "re-sign" else f"(extended {day})"
            new_deal = f"{deal_text(mv)} {tag}"
            if hits:
                tt, i = hits[0]
                r = tt["rows"][i]
                tt["rows"][i] = [r[0], r[1] or mv["player"], new_deal, years_text(mv.get("years")) or r[3], _status(why), why]
            else:
                idx = next((i for i, r in enumerate(t["rows"]) if same_player(r, mv["player"])), None)
                row = [mv.get("display") or mv["player"], mv["player"], new_deal, years_text(mv.get("years")), _status(why), why]
                if idx is None:
                    t["rows"].append(row)
                else:
                    t["rows"][idx] = [t["rows"][idx][0] if active(t["rows"][idx]) else row[0]] + row[1:]
            ttype = "Re-signed" if ch == "re-sign" else "Extension"
            verb = ("re-signs " if ch == "re-sign" else "extends ") + mv["player"] + f" ({deal_text(mv)})"
        touch(mv["team"])
        tx = {"d": d, "team": mv["team"], "type": ttype, "who": [mv["player"]], "note": note or f"{short(mv['team'])} {verb}."}
    else:
        raise ValueError(f"unknown move kind {k!r}")
    tx["note"] = tx["note"].replace("..", ".")
    m["TX"].append(tx)
    return m, tx


def tx_already_logged(m: dict, tx: dict) -> bool:
    """The exact entry is already in the log (an approval that was applied before)."""
    key = (tx.get("d"), tx.get("team"), tx.get("type"), tuple(norm(w) for w in tx.get("who", [])))
    return any((e.get("d"), e.get("team"), e.get("type"), tuple(norm(w) for w in e.get("who", []))) == key for e in m.get("TX", []))


def apply_all(m: dict, moves: list[dict], approver: str, today: dt.date | None = None) -> tuple[dict, list[dict], list[dict]]:
    """Apply every move. Returns (data, TX entries added, moves skipped because their exact entry is already logged)."""
    added, skipped = [], []
    for mv in moves:
        probe, tx = apply_move(copy.deepcopy(m), mv, approver, today=today)
        if tx_already_logged(m, tx):
            skipped.append(mv)
            continue
        m = probe
        added.append(tx)
    return m, added, skipped


def rosters(m: dict) -> dict:
    """Team -> current roster, the same rule export_bot.py uses (captain first)."""
    out = {}
    for t in book(m):
        names = [r[1] for r in t.get("rows", []) if r[1] and not str(r[0]).startswith(GONE)]
        cap = (m.get("CAPT3") or {}).get(t["team"])
        out[t["team"]] = ([cap] if cap and cap not in names else []) + names
    return out
