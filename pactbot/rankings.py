"""Deterministic Pact Network power rankings, stock, and championship outlook.

Mirrors the site formula. Never writes league records, awards, contracts, or Legacy scores.
"""
from __future__ import annotations

import math
import re
WEIGHTS = {
    "elo": 0.30,
    "net": 0.16,
    "margin": 0.12,
    "sos": 0.12,
    "form": 0.16,
    "qualityWins": 0.10,
    "badLosses": 0.08,
}
FORM_WINDOW = 5
FORM_MIN = 3
STOCK_WINDOW = 3
STOCK_PRIOR = 3
STOCK_MIN = STOCK_WINDOW + STOCK_PRIOR
TEAM_SCORE_DELTA = 0.22
TEAM_RANK_SPOTS = 2
SERIES_WINS = 2
OUTLOOK_SIMS = 20000
ROUND1 = ((0, 7), (3, 4), (1, 6), (2, 5))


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


def _reg(games: list[dict]) -> list[dict]:
    return sorted((g for g in games if not g.get("playoff")), key=lambda g: (g.get("id") or 0, g.get("key") or ""))


def compute_elo(games: list[dict]) -> dict[str, float]:
    r: dict[str, float] = {}
    cur = None
    for g in games:
        season = str(g.get("season") or "")
        if season != cur:
            if cur:
                for t in list(r):
                    r[t] = 1500 + (r[t] - 1500) * 0.75
            cur = season
        sides = g.get("sides") or []
        if len(sides) < 2:
            continue
        a, b = sides[0], sides[1]
        for s in (a, b):
            r.setdefault(s["team"], 1500.0)
        ra, rb = r[a["team"]], r[b["team"]]
        ea = 1 / (1 + 10 ** ((rb - ra) / 400))
        m = abs(a["pts"] - b["pts"])
        k = 28 * min(1.75, 1 + m / 40)
        d = k * ((1 if a["pts"] > b["pts"] else 0) - ea)
        r[a["team"]] = ra + d
        r[b["team"]] = rb - d
    return r


def _poss(side: dict) -> float:
    fga = fta = to = 0.0
    for p in side.get("players") or []:
        fg = str(p.get("fg") or "0/0").split("/")
        ft = str(p.get("ft") or "0/0").split("/")
        fga += float(fg[1] if len(fg) > 1 and fg[1] != "?" else fg[0] or 0)
        fta += float(ft[1] if len(ft) > 1 and ft[1] != "?" else ft[0] or 0)
        to += float(p.get("to") or 0)
    return fga + 0.44 * fta + to


def tagged(league, through: str) -> list[dict]:
    out = []
    for s in league.seasons():
        if s.isdigit() and through.isdigit() and int(s) > int(through):
            continue
        for g in league.games(s):
            out.append({**g, "season": s})
    return out


def _teams(league, season: str, games: list[dict]) -> list[str]:
    stand = league.standings(season)
    if stand:
        return [t["team"] for t in stand]
    seen = []
    for g in games:
        for s in g.get("sides") or []:
            if s.get("team") and s["team"] not in seen:
                seen.append(s["team"])
    return seen


def _results(team: str, games: list[dict], elo: dict[str, float]) -> list[dict]:
    out = []
    for g in games:
        sides = g.get("sides") or []
        if len(sides) < 2:
            continue
        i = next((n for n, s in enumerate(sides) if s.get("team") == team), -1)
        if i < 0:
            continue
        me, op = sides[i], sides[1 - i]
        out.append({"w": me["pts"] > op["pts"], "margin": me["pts"] - op["pts"], "opp": op["team"], "oppElo": elo.get(op["team"], 1500.0)})
    return out


def rank_prefix(league, season: str, prefix: list[dict]) -> list[dict]:
    prior = [g for g in tagged(league, season) if str(g.get("season")) != str(season)]
    elo = compute_elo(prior + [{**g, "season": season} for g in prefix])
    teams = _teams(league, season, prefix)
    league_elo = _mean([elo.get(t, 1500.0) for t in teams]) or 1500.0
    stats = {}
    for g in prefix:
        sides = g.get("sides") or []
        if len(sides) < 2:
            continue
        poss = (_poss(sides[0]) + _poss(sides[1])) / 2
        for i, s in enumerate(sides):
            row = stats.setdefault(s["team"], {"gp": 0, "w": 0, "l": 0, "pts": 0, "opp": 0, "poss": 0.0})
            o = sides[1 - i]
            row["gp"] += 1
            row["pts"] += s["pts"]
            row["opp"] += o["pts"]
            row["poss"] += poss
            if s["pts"] > o["pts"]:
                row["w"] += 1
            else:
                row["l"] += 1
    raw = []
    for team in teams:
        st = stats.get(team, {"gp": 0, "w": 0, "l": 0, "pts": 0, "opp": 0, "poss": 0.0})
        res = _results(team, prefix, elo)
        gp = st["gp"]
        form_slice = res[-FORM_WINDOW:]
        form = None
        if len(form_slice) >= FORM_MIN:
            form = (sum(1 for x in form_slice if x["w"]) / len(form_slice)) * 10 + _mean([x["margin"] for x in form_slice]) / 4
        net = (100 * st["pts"] / st["poss"] - 100 * st["opp"] / st["poss"]) if st["poss"] else 100 * (st["pts"] - st["opp"])
        margin = (st["pts"] - st["opp"]) / gp if gp else 0.0
        qw = sum(1 for x in res if x["w"] and x["oppElo"] >= league_elo)
        bl = sum(1 for x in res if not x["w"] and x["oppElo"] < league_elo)
        comps = {
            "elo": elo.get(team, 1500.0),
            "net": net,
            "margin": margin,
            "sos": _mean([x["oppElo"] for x in res]) if res else league_elo,
            "form": form or 0.0,
            "qualityWins": qw / gp if gp else 0.0,
            "badLosses": bl / gp if gp else 0.0,
        }
        present = {k: True for k in WEIGHTS}
        present["form"] = form is not None
        for k in ("net", "margin", "sos", "qualityWins", "badLosses"):
            present[k] = gp > 0
        raw.append({
            "team": team, "w": st["w"], "l": st["l"], "gp": gp,
            "record": f"{st['w']}–{st['l']}" if gp else "0–0",
            "form_line": f"{sum(1 for x in form_slice if x['w'])}–{len(form_slice) - sum(1 for x in form_slice if x['w'])}" if form_slice else "–",
            "rating": elo.get(team, 1500.0), "comps": comps, "present": present,
        })
    zcols = {}
    for k in WEIGHTS:
        average = _mean([r["comps"][k] for r in raw if r["present"][k]])
        filled = [r["comps"][k] if r["present"][k] else average for r in raw]
        zz = _z(filled)
        zcols[k] = [zz[i] if raw[i]["present"][k] else 0.0 for i in range(len(raw))]
    scored = []
    for i, r in enumerate(raw):
        z = {k: zcols[k][i] for k in WEIGHTS}
        score = (
            WEIGHTS["elo"] * z["elo"] + WEIGHTS["net"] * z["net"] + WEIGHTS["margin"] * z["margin"]
            + WEIGHTS["sos"] * z["sos"] + WEIGHTS["form"] * z["form"] + WEIGHTS["qualityWins"] * z["qualityWins"]
            - WEIGHTS["badLosses"] * z["badLosses"]
        )
        scored.append({**r, "z": z, "score": score})
    scored.sort(key=lambda r: (-r["score"], -r["rating"], -r["comps"]["margin"], r["team"]))
    for i, r in enumerate(scored, 1):
        r["rank"] = i
    return scored


def build_board(league, season: str | None = None) -> dict:
    s = str(season or league.current)
    games = _reg(league.games(s))
    if not games:
        return {"season": s, "started": False, "rows": [], "games": 0, "reason": f"Season {s} has no logged regular-season games."}
    now = rank_prefix(league, s, games)
    prev = rank_prefix(league, s, games[:-1]) if len(games) >= 2 else []
    prev_at = {r["team"]: r["rank"] for r in prev}
    rows = []
    for r in now:
        old = prev_at.get(r["team"])
        move = 0 if old is None else old - r["rank"]
        rows.append({
            "team": r["team"], "rank": r["rank"], "previous": old, "move": move,
            "record": r["record"], "form": r["form_line"], "rating": round(r["rating"]),
            "score": r["score"], "gp": r["gp"],
        })
    return {"season": s, "started": True, "rows": rows, "games": len(games), "reason": "Reconstructed after each logged game. Not standings."}


def _game_score(p):
    def shot(key):
        bits = str(p.get(key) or "0/0").split("/")
        made = int(bits[0] or 0)
        attempt = int(bits[1]) if len(bits) > 1 and bits[1] != "?" else None
        return made, attempt
    fm, fa = shot("fg")
    ftm, fta = shot("ft")
    return (p.get("pts", 0) + .4 * fm - .7 * (fa or 0)
            - .4 * ((fta if fta is not None else ftm) - ftm)
            + .5 * p.get("reb", 0) + p.get("stl", 0) + .7 * p.get("ast", 0)
            + .7 * p.get("blk", 0) - p.get("to", 0))


def stock_board(league, season: str | None = None) -> dict:
    s = str(season or league.current)
    games = _reg(league.games(s))
    rules = "Compare each subject's last 3 games with its previous 3; at least two recent games must move in the same direction."
    if len(games) < STOCK_MIN:
        return {"season": s, "ready": False, "up": [], "down": [], "reason": f"Need {STOCK_MIN}+ logged regular-season games. {rules}"}
    teams, players = {}, {}
    for g in games:
        sides = g.get("sides") or []
        if len(sides) != 2:
            continue
        for i, side in enumerate(sides):
            teams.setdefault(side["team"], []).append(side["pts"] - sides[1-i]["pts"])
            if g.get("full"):
                for p in side.get("players") or []:
                    if p.get("note") != "Graded out":
                        players.setdefault(p["p"], []).append(_game_score(p))
    def entries(logs, kind, threshold, metric):
        out = []
        for name, log in logs.items():
            if len(log) < 6:
                continue
            recent, prior = log[-3:], log[-6:-3]
            a, b = _mean(prior), _mean(recent)
            delta = b-a
            if abs(delta) < threshold or sum((x-a)*delta > 0 for x in recent) < 2:
                continue
            subject = name.removeprefix("Team ") if kind == "team" else name
            out.append((name, delta, f"{subject}: {metric} {a:.1f} → {b:.1f} (last 3 vs prior 3; {len(log)} GP)."))
        return out
    groups = [entries(teams, "team", 5, "point differential per game"), entries(players, "player", 3.5, "Game Score")]
    def pick(direction):
        return [r[2] for group in groups for r in sorted((x for x in group if x[1]*direction > 0), key=lambda x:(-abs(x[1]), x[0]))[:3]]
    return {"season": s, "ready": True, "up": pick(1), "down": pick(-1), "reason": rules}


CHAMPION = {"1": "Team Tone", "2": "Team EJ", "3": "Team Algorithm"}
def _hash(s: str) -> int:
    h = 2166136261
    for ch in s:
        h = ((h ^ ord(ch)) * 16777619) & 0xFFFFFFFF
    return h


def _imul(a: int, b: int) -> int:
    return (a * b) & 0xFFFFFFFF


def _rng(seed: int):
    a = seed & 0xFFFFFFFF

    def nxt():
        nonlocal a
        a = (a + 0x6D2B79F5) & 0xFFFFFFFF
        t = _imul(a ^ (a >> 15), 1 | a)
        t = (t + _imul(t ^ (t >> 7), 61 | t)) ^ t
        t &= 0xFFFFFFFF
        return ((t ^ (t >> 14)) & 0xFFFFFFFF) / 4294967296

    return nxt


def _win_p(ra: float, rb: float) -> float:
    return 1 / (1 + 10 ** ((rb - ra) / 400))


def _sim_series(ra, rb, already_a, already_b, rng):
    wa, wb = already_a, already_b
    while wa < SERIES_WINS and wb < SERIES_WINS:
        if rng() < _win_p(ra, rb):
            wa += 1
        else:
            wb += 1
    return wa > wb


def share_percents(weights: list[float]) -> list[float]:
    n = len(weights)
    if not n:
        return []
    total = sum(weights)
    if not total:
        return [0.0] * n
    exact = [w / total * 1000 for w in weights]
    tenths = [math.floor(x) for x in exact]
    leftover = 1000 - sum(tenths)
    order = sorted(range(n), key=lambda i: (-(exact[i] - tenths[i]), i))
    k = 0
    while leftover > 0:
        tenths[order[k % n]] += 1
        leftover -= 1
        k += 1
    k = n - 1
    while leftover < 0:
        i = order[k % n]
        if tenths[i] > 0:
            tenths[i] -= 1
            leftover += 1
        k -= 1
    return [t / 10 for t in tenths]


def displayed_share_sum(pcts: list[float]) -> float:
    return round(sum(float(f"{p:.1f}") for p in pcts), 1)


def _seeds_of(data: dict, season: str) -> list[str]:
    seeds = list(data.get("seeds") or [])
    if len(seeds) == 8 and len(set(seeds)) == 8:
        return seeds
    return []


def _champion_of(data: dict, season: str) -> str | None:
    champ = data.get("champion") or CHAMPION.get(str(season))
    if champ:
        return champ
    for row in data.get("series") or []:
        if re.match(r"^final\b", str(row.get("round") or ""), re.I):
            if (row.get("wa") or 0) >= SERIES_WINS:
                return row.get("a")
            if (row.get("wb") or 0) >= SERIES_WINS:
                return row.get("b")
    return None


def outlook(league, season: str | None = None) -> dict:
    s = str(season or league.current)
    data = league.season(s)
    games = _reg(data.get("games") or [])
    seeds = _seeds_of(data, s)
    champ = _champion_of(data, s)
    final = bool(data.get("final") or champ or any(g.get("playoff") for g in data.get("games") or []))
    if not games:
        return {"available": False, "season": s, "reason": f"Season {s} does not have enough logged games for a championship outlook."}
    if len(seeds) != 8:
        return {"available": False, "season": s, "reason": f"Season {s} has no posted eight-team playoff seeding. Projections are unavailable."}
    if any(len(_results(t, games, {})) < 5 for t in seeds):
        return {"available": False, "season": s, "reason": "Outlook requires at least five logged regular-season games for every seeded team."}
    if not final:
        return {"available": False, "season": s, "reason": f"Season {s} regular season is not marked final. Outlook waits rather than invent remaining games."}
    if s == "4":
        pairs = [{row.get("a"), row.get("b")} for row in data.get("series") or [] if re.match(r"^round 1\b", str(row.get("round") or ""), re.I)]
        if len(pairs) != 4 or any({seeds[a], seeds[b]} not in pairs for a,b in ROUND1):
            return {"available": False, "season": s, "reason": "Outlook requires a confirmed eight-team bracket with the supported seed pairings."}
    prior = [g for g in tagged(league, s) if str(g.get("season")) != s]
    elo = compute_elo(prior + [{**g, "season": s} for g in games])
    rates = [elo.get(t, 1500.0) for t in seeds]
    decided = bool(champ)
    live = any(g.get("playoff") for g in data.get("games") or []) and not decided
    counts = [0] * 8
    rng = _rng(_hash(f"s{s}|{len(games)}|{','.join(seeds)}|{'live' if live else 'pre'}"))

    def series_wins(a: str, b: str):
        for row in data.get("series") or []:
            if {row.get("a"), row.get("b")} == {a, b}:
                if row.get("a") == a:
                    return row.get("wa") or 0, row.get("wb") or 0
                return row.get("wb") or 0, row.get("wa") or 0
        aa = bb = 0
        for g in data.get("games") or []:
            sides = g.get("sides") or []
            if not g.get("playoff") or len(sides) != 2 or {x["team"] for x in sides} != {a,b}:
                continue
            winner = max(sides, key=lambda x: x["pts"])["team"]
            aa += winner == a
            bb += winner == b
        return aa, bb

    def play(ia, ib):
        aa = bb = 0
        if live:
            aa, bb = series_wins(seeds[ia], seeds[ib])
        if aa >= SERIES_WINS:
            return ia
        if bb >= SERIES_WINS:
            return ib
        return ia if _sim_series(rates[ia], rates[ib], aa, bb, rng) else ib

    for _ in range(OUTLOOK_SIMS):
        r1 = [play(a, b) for a, b in ROUND1]
        s1 = play(r1[0], r1[1])
        s2 = play(r1[2], r1[3])
        counts[play(s1, s2)] += 1
    pcts = share_percents(counts)
    rows = sorted(
        [{"team": seeds[i], "seed": i + 1, "pct": pcts[i]} for i in range(8)],
        key=lambda r: (-r["pct"], r["seed"]),
    )
    return {
        "available": True, "season": s, "rows": rows, "sims": OUTLOOK_SIMS,
        "reconstructed": True, "champion": champ,
        "reason": ("Reconstructed pre-playoff simulation, not the actual result. Actual champion: " + champ if champ else "Reconstructed Elo simulation of the posted bracket. Not an archived snapshot."),
    }


def fraud_items(league, season: str | None = None) -> dict:
    s = str(season or league.current)
    games = _reg(league.games(s))
    if len(games) < 5:
        return {"ready": False, "season": s, "items": [], "reason": f"Season {s} does not have 5 logged regular-season games, so Fraud Watch stays off the page."}
    board = build_board(league, s)
    items = []
    related = []
    stand = league.standings(s)
    ordered = sorted(stand, key=lambda t: (-(t["w"] / t["gp"] if t.get("gp") else 0), -t.get("w", 0), -(t.get("pf", 0)-t.get("pa", 0)), t["team"]))
    place = {t["team"]: i + 1 for i, t in enumerate(ordered)}
    for r in board["rows"]:
        p = place.get(r["team"], 99)
        if p != 99 and r["rank"] - p >= 2 and r["gp"] >= 5:
            related.append(r["team"])
            items.append(
                f"{r['team']} is {r['record']} and {p} in the table, but only No. {r['rank']} in reconstructed Power Rankings. Record is doing heavy lifting."
            )
        if len(items) >= 6:
            break
    return {
        "ready": True, "season": s, "items": items,
        "reason": "Fraud Watch is a public editorial column, not an official rating or badge.",
        "sample_size": f"Season {s} · {len(games)} logged regular-season games",
        "related_teams": related,
    }
