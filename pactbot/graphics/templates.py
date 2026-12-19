"""Original broadcast templates. Gamertags and team marks only — no player photos."""

from __future__ import annotations

from . import brand
from .canvas import Frame, ink_on, load_mark
from .payloads import alt_text

SIZES = brand.SIZES


def _base(kind: str, kicker: str, title: str, sub: str, footer: str) -> tuple[Frame, int]:
    frame = Frame(kind)
    frame.gradient()
    frame.court()
    frame.wolf()
    y = frame.header(kicker, title, sub)
    frame.footer(footer)
    return frame, y


def _footer(payload: dict) -> str:
    logged = payload.get("games_logged")
    season = payload.get("season_label") or ""
    if logged is None:
        return f"Pact Network  ·  {season}  ·  Verified data only"
    return f"Pact Network  ·  {season}  ·  {logged} logged game{'s' if logged != 1 else ''} "


def render_game(payload: dict, size: str = "poster") -> Frame:
    sides = payload.get("sides") or []
    if len(sides) < 2:
        raise ValueError("Need two teams")
    a, b = sides[0], sides[1]
    kicker = "Championship" if payload.get("kind") == "championship" else ("Playoffs" if payload.get("playoff") or payload.get("kind") == "series" else "Final")
    title = payload.get("label") or "Final"
    if payload.get("kind") == "championship":
        title = f"{brand.short_team(max(sides, key=lambda s: s['pts'])['team'])} wins the title"
    frame, y = _base(size, kicker, title, payload.get("date") or "", _footer(payload))
    compact = frame.compact
    gap = 16
    card_h = 150 if compact else 240
    usable = frame.w - 2 * frame.margin - gap
    aw = usable // 2
    boxes = [
        (frame.margin, y, frame.margin + aw, y + card_h, a),
        (frame.margin + aw + gap, y, frame.w - frame.margin, y + card_h, b),
    ]
    hi = max(a.get("pts") or 0, b.get("pts") or 0)
    for x0, y0, x1, y1, side in boxes:
        pal = brand.team_palette(side["team"])
        frame.rounded((x0, y0, x1, y1), pal["primary"])
        frame.draw.rectangle((x0, y0, x0 + 10, y1), fill=pal["accent"])
        mark = load_mark(side["team"], (56, 56) if compact else (88, 88))
        frame.paste_mark(mark, (x0 + 22, y0 + 16))
        ink = ink_on(pal["primary"])
        frame.fit(brand.short_team(side["team"]), x0 + (88 if compact else 124), y0 + 18, x1 - x0 - 140, 28 if compact else 36, fill=ink)
        score = str(side.get("pts") if side.get("pts") is not None else "–")
        frame.fit(score, x0 + 22, y0 + (70 if compact else 110), x1 - x0 - 40, 64 if compact else 96, fill=ink if (side.get("pts") or 0) == hi else pal["accent"])
    y = y + card_h + (12 if compact else 20)
    series = payload.get("series")
    if series:
        frame.fit(f"{brand.short_team(series.get('a') or a['team'])} {series.get('wa', 0)}–{series.get('wb', 0)} {brand.short_team(series.get('b') or b['team'])} · {series.get('round') or 'Playoff series'}",
                  frame.margin, y, frame.w - 2 * frame.margin, 22 if compact else 26, fill=brand.GOLD)
        y += 32 if compact else 40
    potg = payload.get("potg")
    if potg and potg.get("name"):
        frame.rounded((frame.margin, y, frame.w - frame.margin, y + (96 if compact else 128)), brand.NAVY_2)
        frame.text("PLAYER OF THE GAME  ·  GAME SCORE", frame.margin + 20, y + 10, 18 if compact else 20, bold=True, fill=brand.PINK)
        frame.fit(potg["name"], frame.margin + 20, y + (36 if compact else 42), frame.w - 2 * frame.margin - 200, 26 if compact else 34)
        frame.fit(f"{potg.get('gs', '–')} GS", frame.w - frame.margin - 160, y + (36 if compact else 42), 140, 26 if compact else 34, fill=brand.GOLD)
        frame.fit(potg.get("line") or "", frame.margin + 20, y + (70 if compact else 88), frame.w - 2 * frame.margin - 40, 18 if compact else 20, bold=False, fill=brand.MUTED)
        y += 108 if compact else 144
    standouts = [s for s in (payload.get("standouts") or []) if not potg or s.get("name") != potg.get("name")]
    if standouts and not compact:
        frame.text("STANDOUTS", frame.margin, y, 16, bold=True, fill=brand.PINK)
        y += 28
        for s in standouts[:3]:
            frame.fit(f"{s['name']}  ·  {s.get('line', '')}", frame.margin, y, frame.w - 2 * frame.margin, 22, bold=False)
            y += 30
    recap = payload.get("recap") or ""
    if recap and y < frame.h - 90:
        lines = frame.wrap(recap, frame.w - 2 * frame.margin, 16 if compact else 18, max_lines=3 if compact else 4)
        for line in lines:
            frame.text(line, frame.margin, y, 16 if compact else 18, fill=brand.MUTED)
            y += 22 if compact else 26
    return frame


def render_transaction(payload: dict, size: str = "poster") -> Frame:
    kind = str(payload.get("tx_kind") or "Transaction").replace("-", " ").upper()
    team = payload.get("team") or "League"
    who = payload.get("who") or []
    names = ", ".join(who) if who else "Confirmed move"
    frame, y = _base(size, kind, brand.short_team(team), payload.get("date") or "", _footer(payload))
    compact = frame.compact
    pal = brand.team_palette(team)
    h = 125 if compact else 220
    frame.rounded((frame.margin, y, frame.w - frame.margin, y + h), pal["primary"])
    mark = load_mark(team, (72, 72) if compact else (110, 110))
    frame.paste_mark(mark, (frame.margin + 24, y + 24))
    ink = ink_on(pal["primary"])
    frame.fit(names, frame.margin + (110 if compact else 160), y + 28, frame.w - 2 * frame.margin - 180, 28 if compact else 40, fill=ink)
    deal = payload.get("deal") or ""
    if deal:
        frame.fit(deal, frame.margin + (110 if compact else 160), y + (80 if compact else 120), frame.w - 2 * frame.margin - 180, 22 if compact else 28, fill=pal["accent"])

    y += h + 20
    note = payload.get("note") or ""
    if note:
        for line in frame.wrap(note, frame.w - 2 * frame.margin, 24 if compact else 32, max_lines=6 if not compact else 4):
            frame.text(line, frame.margin, y, 24 if compact else 32, fill=brand.WHITE)
            y += 34 if compact else 44
    others = [t for t in (payload.get("teams") or []) if t and t != team]
    if others:
        frame.text("Also involved: " + ", ".join(brand.short_team(t) for t in others), frame.margin, y, 16, fill=brand.GOLD)
    return frame


def render_ladder(payload: dict, size: str = "poster") -> Frame:
    title = payload.get("title") or {
        "power": "Power Rankings",
        "mvp": "MVP Ladder",
        "dpoy": "DPOY Ladder",
        "stock": "Stock Up / Stock Down",
        "fraud": "Fraud Watch",
        "milestones": "Milestones",
        "awards": "Official Awards · Highlights",
    }.get(payload.get("kind"), "Pact Network")
    kicker = "Official results" if payload.get("kind") == "awards" else "Calculated analysis · Unofficial"
    sub = f"{payload.get('season_label')}  ·  {payload.get('games_logged', 0)} logged games"
    frame, y = _base(size, kicker, title, sub, _footer(payload))
    compact = frame.compact
    rows = list(payload.get("rows") or [])
    if payload.get("kind") == "stock":
        rows = [{"label": "UP", "items": payload.get("up") or []}, {"label": "DOWN", "items": payload.get("down") or []}]
        for block in rows:
            frame.text(f"STOCK {block['label']}", frame.margin, y, 18, bold=True, fill=brand.PINK if block["label"] == "UP" else brand.GOLD)
            y += 28
            items = block["items"][:6]
            if not items:
                frame.text("No qualifying trends.", frame.margin, y, 16, fill=brand.MUTED)
                y += 28
            for item in items:
                if isinstance(item, str):
                    name, note = (item.split(":", 1) + [""])[:2] if ":" in item else (item, "")
                else:
                    name = item.get("name") or item.get("team") or ""
                    note = item.get("note") or item.get("sample") or ""
                frame.fit(name.strip(), frame.margin, y, 360, 22)
                frame.fit(str(note).strip(), frame.margin + 380, y, frame.w - frame.margin - 400, 16, bold=False, fill=brand.MUTED)
                y += 24 if compact else 28
            y += 8
        return frame
    if payload.get("kind") == "fraud":
        items = payload.get("rows") or payload.get("items") or []
        if not items:
            frame.text(payload.get("reason") or "Fraud Watch waits for more logged games.", frame.margin, y, 18, fill=brand.MUTED)
            return frame
        for item in items[:6 if compact else 8]:
            text = item if isinstance(item, str) else (item.get("note") or item.get("team") or "")
            for line in frame.wrap(text, frame.w - 2 * frame.margin, 16 if compact else 18, max_lines=2):
                frame.text(line, frame.margin, y, 16 if compact else 18, fill=brand.WHITE)
                y += 22
            y += 8
        return frame
    max_rows = 8 if compact else 10
    for i, row in enumerate(rows[:max_rows], 1):
        team = row.get("team") or ""
        name = row.get("name") or brand.short_team(team)
        rank = row.get("rank") or i
        record = row.get("record") or row.get("value") or row.get("line") or ""
        move = row.get("move")
        pal = brand.team_palette(team or name)
        h = 43 if compact else 52
        frame.rounded((frame.margin, y, frame.w - frame.margin, y + h), pal["primary"] if team else brand.NAVY_2)
        ink = ink_on(pal["primary"] if team else brand.NAVY_2)
        frame.fit("" if payload.get("kind") == "awards" else str(rank), frame.margin + 16, y + 10, 48, 24 if compact else 28, fill=brand.GOLD)
        frame.fit(name, frame.margin + 70, y + 10, 420 if compact else 520, 22 if compact else 26, fill=ink)
        frame.fit(str(record), frame.w - frame.margin - 220, y + 12, 140, 18, bold=False, fill=ink)
        if isinstance(move, int) and move:
            arrow = f"+{move}" if move > 0 else str(move)
            frame.fit(arrow, frame.w - frame.margin - 70, y + 12, 54, 18, fill=brand.GOLD)
        y += h + (5 if compact else 6)
    if not rows:
        frame.text(payload.get("reason") or "Waiting on logged games.", frame.margin, y, 18, fill=brand.MUTED)
    return frame


def render(payload: dict, size: str = "poster") -> Frame:
    kind = payload.get("kind") or "game"
    if kind in ("game", "series", "championship"):
        return render_game(payload, size)
    if kind == "transaction":
        return render_transaction(payload, size)
    return render_ladder(payload, size)


def render_png(payload: dict, size: str = "poster") -> bytes:
    return render(payload, size).png_bytes()


def describe(payload: dict) -> str:
    return alt_text(payload)
