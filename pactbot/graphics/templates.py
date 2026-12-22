"""Social posts in the featured team's colors: finals, titles, moves and rankings."""
from __future__ import annotations

import re

from . import brand as B
from .canvas import Post, mix
from .payloads import alt_text

SOFT = (214, 220, 230)


def _kicker(p, *extra):
    return "  /  ".join(str(x) for x in (p.get("season_label"), *extra) if x)


def _stats(line: str) -> list[tuple[str, str]]:
    """'18 PTS  ·  11 REB' -> [('18', 'PTS'), ('11', 'REB')]"""
    return re.findall(r"(\d+) ([A-Z]+)", line or "")


def render_game(p) -> Post:
    sides = p.get("sides") or []
    if len(sides) < 2:
        raise ValueError("Need two teams")
    a, b = sides[:2]
    win, lose = (a, b) if a["pts"] >= b["pts"] else (b, a)
    tie = a["pts"] == b["pts"]
    champ = p.get("kind") == "championship"
    t = B.theme(win["team"])
    f = Post(t)
    m, w = f.margin, f.w
    f.masthead(_kicker(p, p.get("label") if p.get("label") != "Final" else "", p.get("date")))
    f.logo(win["team"], w / 2, 372, 540)

    name = B.short_team(win["team"]).upper()
    head = "FINAL" if tie else (f"{name} WINS IT ALL" if champ else f"{name} WINS")
    f.text(head, w / 2, 798, 190, face="display", max_w=w - 2 * m, anchor="ms")

    # Score: winner in team color, loser quiet beside it.
    y0, y1 = 838, 1010
    f.panel((m, y0, 620, y1), t.main, 255, slant=26)
    f.text(name, m + 36, y1 - 60, 66, face="display", max_w=270)
    f.text(win["pts"], 600, y1 - 24, 178, face="display", anchor="rs")
    f.panel((640, y0, w - m - 26, y1), B.WHITE, 24, slant=26)
    f.text(B.short_team(lose["team"]).upper(), 670, y1 - 60, 54, face="display", fill=SOFT, max_w=150)
    f.text(lose["pts"], w - m - 26, y1 - 32, 128, face="display", fill=SOFT, anchor="rs")

    star = p.get("potg") or {}
    y = 1064
    series = p.get("series")
    if series:
        f.text(f"{B.short_team(series.get('a') or a['team'])} {series.get('wa', 0)}–{series.get('wb', 0)} "
               f"{B.short_team(series.get('b') or b['team'])}".upper() + "  SERIES", w / 2, y, 36, fill=t.accent, anchor="ms")
        y += 34
    if star.get("name"):
        f.text("PLAYER OF THE GAME", m, y + 26, 32, fill=t.accent)
        f.text(star["name"], m, y + 118, 100, face="display", max_w=w - 2 * m)
        x = m
        for value, label in _stats(star.get("line"))[:4]:
            f.text(value, x, y + 212, 84, face="display")
            x += f.width(value, 84, "display") + 12
            f.text(label, x, y + 212, 38, fill=t.accent)
            x += f.width(label, 38) + 44
    return f


def trade_sides(p) -> list[tuple[str, list[str]]] | None:
    """[(team, players it gets)] for a two-team trade, or None unless every player is placed."""
    teams = [t for t in p.get("teams") or [] if t]
    who = p.get("who") or []
    if len(teams) != 2 or not who:
        return None
    got: dict[str, list[str]] = {t: [] for t in teams}
    team_of = {B.short_team(t).lower(): t for t in teams}
    note = p.get("note") or ""

    def named(text):
        return [n for n in who if re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text, re.I)]

    if p.get("pieces"):
        for piece in p["pieces"]:
            to = team_of.get(B.short_team(str(piece.get("to") or "")).lower())
            if to and piece.get("player") in who:
                got[to].append(piece["player"])
    elif m := re.search(r"([\w ]+?) sends (.+?) to (?:Team )?(\w+) for (.+?)(?:\.\s|\.?$)", note, re.I):
        src, dst = (team_of.get(B.short_team(x.strip()).lower()) for x in (m[1], m[3]))
        if src and dst and src != dst:
            got[dst], got[src] = named(m[2]), named(m[4])
    placed = [n for names in got.values() for n in names]
    return list(got.items()) if sorted(placed) == sorted(who) else None


def render_trade(p) -> Post:
    one, two = p["teams"][:2]
    f = Post(B.theme(one), B.theme(two))
    m, w = f.margin, f.w
    f.masthead(_kicker(p, p.get("date")))
    f.logo(one, 285, 345, 400)
    f.logo(two, w - 285, 345, 400)
    f.text("TRADE", w / 2, 800, 300, face="display", anchor="ms")
    sides = trade_sides(p)
    if sides:
        col = (w - 2 * m - 40) / 2
        for i, (team, names) in enumerate(sides):
            t = B.theme(team)
            x = m + i * (col + 40)
            f.panel((x, 850, x + col, 856), t.accent)
            f.text(f"{B.short_team(team).upper()} GETS", x, 912, 42, fill=t.accent, max_w=col)
            step = min(92, 360 // max(1, len(names)))
            size = min([int(step * .86)] + [f.fit_size(n, col, 78, "display") for n in names])
            for k, n in enumerate(names):
                f.text(n, x, 912 + step * (k + 1), size, face="display", max_w=col)
    else:
        f.panel((m, 850, w - m, 856), f.theme.accent)
        y = 930
        for line in f.wrap(p.get("note") or ", ".join(p.get("who") or []), w - 2 * m, 54, lines=6):
            f.text(line, m, y, 54, face="text")
            y += 64
    return f


VERBS = {"signed": "SIGNED", "re-signed": "RE-SIGNED", "extension": "EXTENDED", "released": "RELEASED",
         "waived": "WAIVED", "cut": "CUT", "option": "OPTION"}


def render_transaction(p) -> Post:
    kind = str(p.get("tx_kind") or "Transaction")
    if kind.lower() == "trade" and len([t for t in p.get("teams") or [] if t]) == 2:
        return render_trade(p)
    team = p.get("team") or "League"
    t = B.theme(team)
    f = Post(t)
    m, w = f.margin, f.w
    f.masthead(_kicker(p, p.get("date")))
    f.logo(team, w / 2, 440, 620)
    verb = VERBS.get(kind.lower(), kind.upper())
    size = f.fit_size(verb, 520, 104, "display")
    f.panel((m, 798, m + f.width(verb, size, "display") + 70, 922), t.main, slant=22)
    f.text(verb, m + 36, 860, size, face="display", anchor="lm")
    names = p.get("who") or [B.short_team(team)]
    step = min(190, 260 // len(names[:3]))
    y = 922
    for n in names[:3]:
        y += step
        f.text(n, m, y - 14, min(196, int(step * .98)), face="display", max_w=w - 2 * m)
    # The full note, never a reworded deal.
    y += 72
    for line in f.wrap(p.get("note") or "", w - 2 * m, 44, lines=3 if len(names) == 1 else 2):
        f.text(line, m, y, 44, face="text", fill=SOFT)
        y += 54
    return f


TITLES = {"power": "Power Rankings", "mvp": "MVP Ladder", "dpoy": "DPOY Ladder", "stock": "Stock Watch",
          "fraud": "Fraud Watch", "awards": "Season Awards"}


def _board(p, team) -> Post:
    """Shared ranking layout: the leader's logo behind a big title."""
    f = Post(B.theme(team))
    f.logo(team if B.logo_path(team) else None, f.w - 240, 288, 330)
    f.masthead(_kicker(p, f"{p.get('games_logged', 0)} games"))
    words = (TITLES.get(p.get("kind")) or p.get("title") or "Pact Network").upper().split()
    size = min(f.fit_size(x, 540, 170, "display") for x in words)
    for i, word in enumerate(words[:2]):
        f.text(word, f.margin, 250 + i * int(size * .88), size, face="display")
    return f


def _source(f, text):
    f.text(text, f.margin, f.h - 44, 28, face="text", fill=mix(f.theme.base, SOFT, .75), max_w=f.w - 2 * f.margin)


def _team_in(text: str) -> str | None:
    m = re.search(r"\bTeam [A-Z]\w+", text or "")
    return m[0] if m else None


def render_ladder(p) -> Post:
    rows = (p.get("rows") or [])[:8]
    award = p.get("kind") == "awards"
    f = _board(p, None if award or not rows else rows[0].get("team"))
    m, w, t = f.margin, f.w, f.theme
    if not rows:
        f.text(p.get("reason") or "Waiting on logged games.", m, 600, 44, face="text", max_w=w - 2 * m)
        return f
    y, end, gap = 490, f.h - 92, 12
    # The leader gets a taller row.
    lead = 0 if award else 60
    h = min(140, (end - y - lead - gap * (len(rows) - 1)) // len(rows))
    for i, row in enumerate(rows):
        team = row.get("team") or ""
        name = row.get("name") or B.short_team(team).upper()
        value = str(row.get("record") or row.get("value") or row.get("line") or "")
        big = i == 0 and not award
        rh = h + (lead if big else 0)
        mid = y + rh / 2
        f.panel((m, y, w - m - 16, y + rh), t.main if big else B.WHITE, 255 if big else 22, slant=16)
        x = m + 34
        if award:
            f.text(name, x, mid, int(h * .56), face="display", max_w=400, anchor="lm")
            f.text(value, w - m - 40, mid, int(h * .42), fill=t.accent, max_w=440, anchor="rm")
        else:
            f.text(row.get("rank") or i + 1, x + 22, mid, int(rh * .66), face="display", fill=B.WHITE if big else t.accent, anchor="mm")
            x += 76
            if B.logo_path(team) and not big:
                f.logo(team, x + 34, mid, int(h * .62))
            x += 0 if big else 96
            sub = B.short_team(team).upper() if row.get("name") and team else ""
            f.text(name, x, mid - (rh * .12 if sub else 0), int(rh * (.5 if sub else .62)), face="display", max_w=w - m - 250 - x, anchor="lm")
            if sub:
                f.text(sub, x, mid + rh * .28, int(rh * .2) + 6, fill=SOFT, anchor="lm")
            f.text(value, w - m - 40, mid, int(rh * .56), face="display", fill=B.WHITE if big else t.accent, anchor="rm")
            move = row.get("move")
            if isinstance(move, int) and move:
                f.text(f"{move:+d}", w - m - 210, mid, 36, fill=B.GREEN if move > 0 else B.RED, anchor="rm")
        y += rh + gap
    total = len(p.get("rows") or [])
    more = f"{len(rows)} of {total} awards. " if award and total > len(rows) else ""
    _source(f, more + ("Official results" if award else "Calculated from logged games. Unofficial."))
    return f


def _stock_item(item) -> dict:
    if isinstance(item, str):
        name, _, note = item.partition(":")
        item = {"name": name, "note": note}
    pair = re.search(r"(-?\d+(?:\.\d+)?)\s*→\s*(-?\d+(?:\.\d+)?)", item.get("note") or "")
    delta = item.get("delta")
    if not isinstance(delta, (int, float)) and pair:
        delta = float(pair[2]) - float(pair[1])
    team = item.get("kind") == "team" or str(item.get("name")).startswith("Team ")
    return {"name": item.get("name") or item.get("team") or "", "delta": delta,
            "sub": f"{'Point margin' if team else 'Game Score'} {pair[1]} to {pair[2]}" if pair else (item.get("note") or "").strip()}


def render_stock(p) -> Post:
    up, down = ([_stock_item(x) for x in (p.get(k) or [])[:5]] for k in ("up", "down"))
    f = _board(p, next((x["name"] for x in up if B.logo_path(x["name"])), None))
    m, w = f.margin, f.w
    col = (w - 2 * m - 28) / 2
    for i, (label, items, color) in enumerate((("RISING", up, B.GREEN), ("FALLING", down, B.RED))):
        x = m + i * (col + 28)
        f.panel((x, 490, x + col, 496), color)
        f.text(label, x, 556, 56, face="display", fill=color)
        y = 582
        for item in items:
            f.panel((x, y, x + col, y + 128), B.WHITE, 22)
            f.text(item["name"].removeprefix("Team "), x + 20, y + 62, 54, face="display", max_w=col - 176)
            if item["delta"] is not None:
                f.text(f"{item['delta']:+.1f}", x + col - 18, y + 62, 54, face="display", fill=color, anchor="rs")
            f.text(item["sub"], x + 20, y + 106, 30, face="text", fill=SOFT, max_w=col - 40)
            y += 138
        if not items:
            f.text("No qualifying trends", x, y + 50, 36, face="text", fill=SOFT)
    _source(f, "Last 3 logged games against the 3 before. Unofficial.")
    return f


def render_fraud(p) -> Post:
    items = []
    for item in (p.get("rows") or p.get("items") or [])[:4]:
        if isinstance(item, str):
            name, sep, note = item.partition(":")
            items.append((name.strip(), note.strip()) if sep else ("Logged analysis", item))
        else:
            items.append((item.get("name") or item.get("team") or "Logged analysis", item.get("note") or ""))
    f = _board(p, _team_in(items[0][0] + " " + items[0][1]) if items else None)
    m, w, t = f.margin, f.w, f.theme
    if not items:
        y = 600
        for line in f.wrap(p.get("reason") or "Waiting for more logged games.", w - 2 * m, 48, lines=6):
            f.text(line, m, y, 48, face="text")
            y += 58
        return f
    y, gap = 490, 18
    h = min(262, (f.h - 92 - y - gap * (len(items) - 1)) // len(items))
    for name, note in items:
        team = _team_in(note)
        f.panel((m, y, w - m, y + h), B.WHITE, 22)
        f.panel((m, y, m + 10, y + h), B.theme(team).accent)
        f.text(name, m + 40, y + h * .36, int(h * .34), face="display", max_w=560)
        if team:
            f.text(B.short_team(team).upper(), w - m - 30, y + h * .34, int(h * .19), fill=SOFT, anchor="rs")
        avg = re.search(r"averages ([\d.]+) points", note)
        rec = re.search(r"their teams are (\d+[–-]\d+)", note)
        ts = re.search(r"True shooting ([\d.]+) percent", note)
        if avg and rec and ts:
            for j, (v, label) in enumerate(((avg[1], "PPG"), (rec[1], "RECORD"), (ts[1] + "%", "TRUE SHOOTING"))):
                x = m + 40 + (0, 230, 480)[j]
                f.text(v, x, y + h * .84, int(h * .36), face="display", fill=t.accent)
                f.text(label, x + f.width(v, int(h * .36), "display") + 12, y + h * .84, int(h * .13), fill=SOFT)
        else:
            yy = y + h * .56
            for line in f.wrap(note, w - 2 * m - 80, 32, lines=max(1, int(h * .5 // 40))):
                f.text(line, m + 40, yy, 32, face="text", fill=SOFT)
                yy += 40
        y += h + gap
    _source(f, "Editorial, from logged games. Not an official rating.")
    return f


def render(payload: dict) -> Post:
    kind = payload.get("kind") or "game"
    if kind in ("game", "series", "championship"):
        return render_game(payload)
    if kind == "transaction":
        return render_transaction(payload)
    return {"stock": render_stock, "fraud": render_fraud}.get(kind, render_ladder)(payload)


def render_png(payload: dict) -> bytes:
    return render(payload).png_bytes()


def describe(payload: dict) -> str:
    return alt_text(payload)
