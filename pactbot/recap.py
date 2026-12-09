"""One-line game recaps written from the box score.

Used by compute2.py (site + league.json) and copied into the PactBot repo (pactbot/recap.py) so the bot
can post the same line when a game is approved. Keep the two copies identical.
"""


def _split(x):
    try:
        a, b = (int(v) for v in str(x).split("/"))
        return a, b
    except (TypeError, ValueError):
        return 0, 0


def game_score(p):
    fm, fa = _split(p.get("fg"))
    tm, ta = _split(p.get("ft"))
    return (p.get("pts", 0) + 0.4 * fm - 0.7 * fa - 0.4 * (ta - tm) + 0.5 * p.get("reb", 0) + p.get("stl", 0)
            + 0.7 * p.get("ast", 0) + 0.7 * p.get("blk", 0) - p.get("to", 0))


def short(team):
    return team[5:] if team.startswith("Team ") else team


def statline(p):
    pts, reb, ast, stl, blk = (p.get(k, 0) for k in ("pts", "reb", "ast", "stl", "blk"))
    tens = [(pts, "pts"), (reb, "reb"), (ast, "ast"), (stl, "stl"), (blk, "blk")]
    big = [v for v, _ in tens if v >= 10]
    if len(big) >= 3:
        return f"a {pts}-{reb}-{ast} triple-double" if pts >= 10 and reb >= 10 and ast >= 10 else \
            "a triple-double (" + ", ".join(f"{v} {k}" for v, k in tens if v >= 10) + ")"
    if pts >= 10 and reb >= 10:
        return f"{pts} & {reb}"
    if pts >= 10 and ast >= 10:
        return f"{pts} points and {ast} assists"
    if ast >= 12:
        return f"{ast} assists"
    if reb >= 15:
        return f"{reb} rebounds"
    if blk >= 5:
        return f"{pts} points and {blk} blocks"
    if stl >= 5:
        return f"{pts} points and {stl} steals"
    extra = [f"{v} {k}" for v, k in sorted(((reb, "rebounds"), (ast, "assists"), (stl, "steals"), (blk, "blocks")), reverse=True)
             if v >= {"rebounds": 8, "assists": 6, "steals": 3, "blocks": 3}[k]][:2]
    if extra:
        parts = [f"{pts} points"] + extra
        return ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"{pts} points"


def verb(margin):
    if margin >= 25:
        return "routs"
    if margin >= 15:
        return "rolls past"
    if margin >= 8:
        return "beats"
    if margin >= 4:
        return "holds off"
    return "edges"


def recap(game):
    """game: {'sides': [{'team','pts','players':[...]}, ...]} -> one sentence, or '' when there's no box score."""
    a, b = game["sides"][0], game["sides"][1]
    if a["pts"] == b["pts"]:
        return ""
    w, l = (a, b) if a["pts"] > b["pts"] else (b, a)
    live = lambda s: [p for p in s.get("players", []) if p.get("note") != "Graded out"]
    if not live(w):
        return f"{short(w['team'])} {verb(w['pts'] - l['pts'])} {short(l['team'])} {w['pts']}–{l['pts']}."
    star = max(live(w), key=game_score)
    m = w["pts"] - l["pts"]
    s = f"{star['p']} posts {statline(star)} as {short(w['team'])} {verb(m)} {short(l['team'])} {w['pts']}–{l['pts']}"
    fm = sum(_split(p.get("fg"))[0] for p in live(l))
    fa = sum(_split(p.get("fg"))[1] for p in live(l))
    lstar = max(live(l), key=lambda p: p.get("pts", 0)) if live(l) else None
    if fa >= 20 and fm / fa < 0.36:
        s += f", {'limiting' if verb(m) == 'holds off' else 'holding'} them to {round(100 * fm / fa)}% shooting"
    elif lstar and lstar.get("pts", 0) >= 20:
        s += f" despite {lstar['pts']} from {lstar['p']}"
    return s + "."
