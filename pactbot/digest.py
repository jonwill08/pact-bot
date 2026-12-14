"""The Sunday digest: one Discord post summing up the league's week, built only from league.json.

Pure Python (no Discord), so it can be tested and previewed. build_digest(raw, today) returns the post text,
or "" when no games were played that week. The "Within reach" section (records a player can still catch)
comes from pactbot.reach.
"""
from __future__ import annotations

import datetime as dt
import re

from .recap import game_score, short

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
PER_OPP = 2  # every team plays each other twice in the regular season
CATS = [("pts", "points"), ("reb", "rebounds"), ("ast", "assists"), ("stl", "steals"), ("blk", "blocks")]


def game_date(text: str, today: dt.date) -> dt.date | None:
    """'Dec 8' -> a date, picking the year so the date isn't more than ~2 months in the future."""
    m = re.match(r"\s*([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})", text or "")
    if not m or m.group(1).lower() not in MONTHS:
        return None
    mon, day = MONTHS[m.group(1).lower()], int(m.group(2))
    for year in (today.year, today.year - 1, today.year + 1):
        try:
            d = dt.date(year, mon, day)
        except ValueError:
            return None
        if d <= today + dt.timedelta(days=60) and d > today - dt.timedelta(days=300):
            return d
    return None


def _split(x):
    try:
        a, b = (int(v) for v in str(x).split("/"))
        return a, b
    except (TypeError, ValueError):
        return 0, 0


def _table(games: list[dict]) -> list[dict]:
    """Standings from a list of regular-season games, sorted by win% like the site."""
    T: dict[str, dict] = {}
    for g in games:
        a, b = g["sides"]
        for me, op in ((a, b), (b, a)):
            t = T.setdefault(me["team"], {"team": me["team"], "w": 0, "l": 0, "pf": 0, "pa": 0})
            t["w" if me["pts"] > op["pts"] else "l"] += 1
            t["pf"] += me["pts"]
            t["pa"] += op["pts"]
    rows = list(T.values())
    rows.sort(key=lambda r: (-(r["w"] / (r["w"] + r["l"])) if r["w"] + r["l"] else 0, -r["w"], -(r["pf"] - r["pa"])))
    return rows


def build_digest(raw: dict, today: dt.date, site: str = "") -> str:
    cur = str(raw.get("current_season", "1"))
    S = raw["seasons"][cur]
    reg = sorted((g for g in S["games"] if not g.get("playoff")), key=lambda g: g["id"])
    end = today
    start = end - dt.timedelta(days=6)
    dated = [(g, game_date(g.get("date", ""), today)) for g in reg]
    week = [g for g, d in dated if d and start <= d <= end]
    if not week:
        return ""
    before = [g for g, d in dated if not d or d < start]
    lines: list[str] = []
    lines.append(f"## Pact Weekly · {start:%b} {start.day}–{end:%b} {end.day}" if start.month != end.month
                 else f"## Pact Weekly · {start:%b} {start.day}–{end.day}")

    # team records this week
    wk = {}
    for g in week:
        a, b = g["sides"]
        for me, op in ((a, b), (b, a)):
            r = wk.setdefault(me["team"], [0, 0])
            r[0 if me["pts"] > op["pts"] else 1] += 1
    recs = sorted(wk.items(), key=lambda kv: (-kv[1][0], kv[1][1]))
    lines.append(f"{len(week)} game{'s' if len(week) != 1 else ''} this week. " +
                 " · ".join(f"{short(t)} {w}–{l}" for t, (w, l) in recs))

    # player of the week: best average game score, 2+ games if anyone has them
    P: dict[str, list] = {}
    for g in week:
        if not g.get("full"):
            continue
        for sd in g["sides"]:
            for p in sd["players"]:
                if p.get("note") == "Graded out":
                    continue
                P.setdefault(p["p"], []).append((game_score(p), p, sd["team"]))
    if P:
        need = 2 if any(len(v) >= 2 for v in P.values()) else 1
        pool = {k: v for k, v in P.items() if len(v) >= need}
        name, games = max(pool.items(), key=lambda kv: sum(x[0] for x in kv[1]) / len(kv[1]))
        n = len(games)
        avg = lambda k: sum(x[1][k] for x in games) / n
        fm = sum(_split(x[1]["fg"])[0] for x in games)
        fa = sum(_split(x[1]["fg"])[1] for x in games)
        gs = sum(x[0] for x in games) / n
        fg = f", {round(100 * fm / fa)}% FG" if fa else ""
        lines.append(f"\n**Player of the Week: {name}** ({short(games[-1][2])})\n"
                     f"{avg('pts'):.1f} pts, {avg('reb'):.1f} reb, {avg('ast'):.1f} ast over {n} game{'s' if n > 1 else ''}{fg} · {gs:.1f} game score a night")

        # best single game
        top = max(((x[0], x[1], x[2], g) for g in week if g.get("full") for x in
                   [(game_score(p), p, sd["team"]) for sd in g["sides"] for p in sd["players"] if p.get("note") != "Graded out"]),
                  key=lambda t: t[0])
        gsc, p, team, g = top
        lines.append(f"\n**Game of the week:** {p['p']} — {p['pts']} pts, {p['reb']} reb, {p['ast']} ast on {p['fg']} "
                     f"({g.get('label', 'Game ' + str(g['id']))}, {g.get('date', '')}) · {gsc:.1f} game score")

    # standings now vs a week ago
    now_t, then_t = _table(reg), _table(before)
    then_rank = {r["team"]: i for i, r in enumerate(then_t, 1)}
    n_teams = len(S.get("standings", [])) or len(now_t)
    lead = now_t[0] if now_t else None
    st = []
    for i, r in enumerate(now_t, 1):
        gb = ((lead["w"] - r["w"]) + (r["l"] - lead["l"])) / 2
        mv = then_rank.get(r["team"])
        arrow = "" if mv is None or mv == i else (f" ▲{mv - i}" if mv > i else f" ▼{i - mv}")
        left = max(0, PER_OPP * (n_teams - 1) - (r["w"] + r["l"]))
        gbs = "–" if i == 1 else (f"{gb:g}" if gb else "–")
        st.append(f"`{i}.` **{short(r['team'])}** {r['w']}–{r['l']} · {gbs} GB · {left} left{arrow}")
    if S.get("final") and S.get("seeds"):
        # Regular season over: show the commissioner's seeds, no GB / games left.
        rec = {r["team"]: r for r in now_t}
        st = [f"`{i}.` **{short(t)}** {rec[t]['w']}–{rec[t]['l']}" for i, t in enumerate(S["seeds"], 1) if t in rec]
        lines.append("\n**Final standings · playoff seeds**\n" + "\n".join(st))
    else:
        lines.append("\n**Standings**\n" + "\n".join(st))

    # game score leaders among qualified players
    q = raw.get("qualify_games", {}).get("by_season", {}).get(cur, 5)
    hidden = set((raw.get("hidden") or {}).keys())
    qual = sorted((p for p in S["players"] if p["gp"] >= q and p["player"] not in hidden), key=lambda p: -p["gs"])[:3]
    if qual:
        lines.append(f"\n**Game score leaders** ({q}+ games)\n" + "\n".join(
            f"{i}. {p['player']} ({short(p['team'])}) {p['gs']:.1f}" for i, p in enumerate(qual, 1)))

    # records: season highs (and league records) set this week
    marks = []
    week_ids = {g["id"] for g in week}
    for k, label in CATS:
        best = None
        for g in reg:
            if not g.get("full"):
                continue
            for sd in g["sides"]:
                for p in sd["players"]:
                    if best is None or p.get(k, 0) > best[0]:
                        best = (p.get(k, 0), p["p"], g["id"])
        if best and best[2] in week_ids and best[0] > 0:
            others = [p.get(k, 0) for sk, s in raw["seasons"].items() for g in s["games"] if g.get("full")
                      for sd in g["sides"] for p in sd["players"] if not (sk == cur and g["id"] == best[2] and p["p"] == best[1])]
            prev = max(others, default=0)
            tag = ("a league record" if best[0] > prev else "ties the league record" if best[0] == prev
                   else f"the Season {cur} high")
            marks.append(f"{best[1]}'s {best[0]} {label} — {tag}")
    if marks:
        lines.append("\n**Records**\n" + "\n".join(marks))

    # Marks nobody has taken yet. Empty when nothing is actually close (see pactbot.reach).
    from .reach import digest_lines
    reach = digest_lines(raw, today)
    if reach:
        lines.append("\n**Within reach**\n" + "\n".join(reach))

    if site:
        lines.append(f"\nFull standings, box scores and player cards: {site}")
    out = "\n".join(lines)
    return out[:1990]
