"""One approval for a night of box scores, then one summary.

Pure functions (no Discord) so the scan, the dedupe, and both messages can be tested.
The agent scans the channel; this module decides which shots count and what the posts say.
"""
from __future__ import annotations

import datetime as dt
import re

from .moves import active
from .recap import game_score, short
from .validate import is_out, validate_game

LOOKBACK_DAYS = 7
IMAGE_CAP = 24
# Game score, same formula as recap.game_score. Stated on the summary so the ranking isn't a black box.
GS_LINE = "Game score: PTS + 0.4 FGM − 0.7 FGA − 0.4 missed FT + 0.5 REB + STL + 0.7 AST + 0.7 BLK − TO"

# Keycap digits 1–9, plus the 10 emoji. Discord sends these with or without the variation selector.
_KEYCAPS = {f"{n}\ufe0f\u20e3": n for n in range(1, 10)}
_KEYCAPS.update({f"{n}\u20e3": n for n in range(1, 10)})
_KEYCAPS["🔟"] = 10


# Only sweep the channel for screenshots when someone is actually asking to add/read games.
BOX_INTENT = re.compile(
    r"\bbox[\s-]?scores?\b|\bscreen ?shots?\b|\bscreenies\b"
    r"|\b(add|upload|log|enter|read|record|put|post|update|input)\b[^.?!]{0,40}\b(games?|scores?|stats|results?|boxes|pics?|photos?|images?)\b",
    re.I)


def is_box_request(question: str) -> bool:
    return bool(BOX_INTENT.search(question or ""))


def is_box_channel(name: str, allowed: str = "") -> bool:
    """Channels the bot may sweep for screenshots: BOX_SCORE_CHANNELS (names or ids, comma-separated),
    or by default any channel with "box" or "score" in its name (e.g. #pebl-box-scores)."""
    name = (name or "").lower()
    ids = [x.strip().lower().lstrip("#") for x in (allowed or "").split(",") if x.strip()]
    if ids:
        return name in ids
    return "box" in name or "score" in name


def usable_image(content_type: str, width: int | None, height: int | None) -> bool:
    """A real screenshot, not a GIF, sticker or emoji-sized image."""
    ct = (content_type or "").lower()
    if not ct.startswith("image/") or ct == "image/gif":
        return False
    if width and height and (min(width, height) < 300 or max(width, height) < 600):
        return False
    return True


class Shot:
    """One channel message that might hold box-score images. `created` is timezone-aware."""

    def __init__(self, created: dt.datetime, images: list[str], checked: bool, is_bot: bool, ident, partial: bool = False):
        self.created = created
        self.images = images
        self.checked = checked
        self.is_bot = is_bot
        self.ident = ident
        self.partial = partial


def select_shots(shots: list[Shot], now: dt.datetime, days: int = LOOKBACK_DAYS, limit: int = IMAGE_CAP) -> tuple[list[Shot], int]:
    """Unchecked, non-bot shots from the last `days`, oldest first.

    Returns (chosen, leftover image count). A message that only partly fits under `limit`
    is returned with `partial=True` so the caller does not checkmark it.
    """
    cutoff = now - dt.timedelta(days=days)
    fresh = [s for s in shots if s.created >= cutoff and not s.is_bot and not s.checked and s.images]
    fresh.sort(key=lambda s: s.created)
    chosen: list[Shot] = []
    n = 0
    # Whole messages only, so a later pass doesn't re-read the front of a photo dump.
    # The first message is always taken (sliced only if it is past the hard cap).
    hard = max(limit, 40)
    for s in fresh:
        if chosen and n + len(s.images) > limit:
            break
        images, partial = s.images, False
        if len(images) > hard:
            images, partial = images[:hard], True
        chosen.append(Shot(s.created, images, False, False, s.ident, partial))
        n += len(images)
        if partial:
            break
    leftover = sum(len(s.images) for s in fresh) - n
    return chosen, leftover


def drop_index(emoji: str) -> int | None:
    """1–10 from a keycap reaction, or None."""
    return _KEYCAPS.get(str(emoji))


def canon_team(name: str, known: set[str]) -> str:
    """Match "Team Cut (cutcarter)" / "cut" onto an existing team name. Same rule as the agent."""
    base = re.sub(r"\s*\(.*?\)\s*", " ", name or "").strip()
    key = base.lower().replace("team", "").strip()
    for t in known:
        if t.lower().replace("team", "").strip() == key:
            return t
    return base if base.lower().startswith("team") else f"Team {base}"


def roster_team(players: list[dict], games: list[dict], known: set[str], need: int = 2) -> str | None:
    """The team most of these players last played for. League rule: a team is identified by its players,
    never by the name on the screenshot (the model sometimes writes the captain's gamertag, e.g. "Team LILVEEJR")."""
    last: dict[str, str] = {}
    for g in sorted(games, key=lambda g: g.get("id", 0)):
        for sd in g.get("sides", []):
            if sd.get("team") in known:
                for p in sd.get("players", []):
                    last[p.get("p")] = sd["team"]
    votes: dict[str, int] = {}
    for p in players or []:
        t = last.get(p.get("p"))
        if t:
            votes[t] = votes.get(t, 0) + 1
    if not votes:
        return None
    team, n = max(votes.items(), key=lambda kv: kv[1])
    return team if n >= need else None


def roster_games(sheets: list[dict] | None, captains: dict | None) -> list[dict]:
    """The posted contract sheets in the shape of games, for roster_team. Every team is one entry, newest of all,
    so a player signed or traded since his last game counts for the team that holds his contract now."""
    out = []
    for t in sheets or []:
        team = t["team"]
        tags = [(captains or {}).get(team)] + [r[1] or r[0] for r in t.get("rows") or [] if active(r)]
        out.append({"id": float("inf"), "sides": [{"team": team, "players": [{"p": x} for x in tags if x]}]})
    return out


def resolve_team(name: str, players: list[dict], known: set[str], games: list[dict]) -> str:
    """Existing team for this side: the name if it matches a team, else whoever the players play for.
    If 3+ players last played for a different team than the name says, the players win."""
    t = canon_team(name, known)
    by_roster = roster_team(players, games, known)
    if t in known:
        strong = roster_team(players, games, known, need=3)
        return strong if strong and strong != t else t
    return by_roster or t


def _pair_key(sides: list[dict], known: set[str]) -> tuple | None:
    if len(sides) != 2:
        return None
    try:
        pairs = tuple(sorted((canon_team(s.get("team", ""), known).lower(), int(s.get("pts"))) for s in sides))
    except (TypeError, ValueError):
        return None
    return pairs


def _lineups(sides: list[dict]) -> tuple:
    return tuple(sorted(tuple(sorted(str(p.get("p")).lower() for p in s.get("players") or [])) for s in sides))


def dedupe_games(games: list[dict], existing: list[dict], known: set[str] | None = None,
                 earlier: list[dict] | None = None) -> tuple[list[dict], list[str]]:
    """Drop games already on the site, and a second copy of the same score inside this batch.

    Match is the two teams and the two scores, in either order. The rest of the batch is kept.
    A game from an ``earlier`` season must also have the same ten players: scores repeat across seasons.
    """
    known = known or set()
    on_site = set()
    for g in existing:
        k = _pair_key(g.get("sides") or [], known)
        if k:
            on_site.add(k)
    before = {(_pair_key(g.get("sides") or [], known), _lineups(g.get("sides") or [])) for g in earlier or []}
    seen: set[tuple] = set()
    keep: list[dict] = []
    skipped: list[str] = []
    for g in games:
        sides = g.get("sides") or []
        k = _pair_key(sides, known)
        label = _labeled(sides, known) if len(sides) == 2 else "a game that isn't two teams"
        if k is None:
            skipped.append(f"skipped, not a two-team score: {label}")
            continue
        if (k, _lineups(sides)) in before:
            skipped.append(f"already on the site in an earlier season: {label}")
            continue
        if k in on_site:
            skipped.append(f"already on the site: {label}")
            continue
        if k in seen:
            skipped.append(f"duplicate in this batch: {label}")
            continue
        seen.add(k)
        keep.append(g)
    return keep, skipped


def _labeled(sides: list[dict], known: set[str]) -> str:
    a, b = sides
    return f"{short(canon_team(a.get('team') or '?', known))} {a.get('pts')}–{b.get('pts')} {short(canon_team(b.get('team') or '?', known))}"


def _score_line(sides: list[dict]) -> str:
    if len(sides) != 2:
        return "incomplete game"
    a, b = sides
    return f"{short(a.get('team') or '?')} {a.get('pts')}–{b.get('pts')} {short(b.get('team') or '?')}"


def _star(side: dict) -> str:
    live = [p for p in side.get("players") or [] if not is_out(p) and p.get("p")]
    if not live:
        return ""
    best = max(live, key=lambda p: game_score(p))
    return f"{best['p']} {best.get('pts', 0)}p"


def _warnings(game: dict) -> list[str]:
    out = []
    for sd in game.get("sides") or []:
        players = sd.get("players") or []
        try:
            tot = sum(int(p.get("pts") or 0) for p in players if not is_out(p))
            pts = int(sd.get("pts"))
        except (TypeError, ValueError):
            continue
        if players and tot != pts and not any(is_out(p) for p in players):
            out.append(f"⚠️ {short(sd.get('team') or '?')} players add to {tot}, not {pts}")
        for p in players:
            if p.get("greyed"):
                out.append(f"⚠️ {p.get('p') or '?'} greyed out, will be zeroed")
    if game.get("notes"):
        out.append(f"⚠️ {game['notes']}")
    return out


def approval_text(games: list[dict], flags: list[str] | None = None, known_players: set[str] | None = None) -> str:
    """The one message the owner reacts to. Compact line per game. Never over 2,000 characters."""
    flags = list(flags or [])

    def render(stars: bool, warn_cap: int) -> str:
        any_hard = False
        lines = [f"**{len(games)} game{'s' if len(games) != 1 else ''} to add**"]
        dates = {g.get("date") for g in games if g.get("date")}
        if len(dates) == 1:
            lines[0] += f" · {next(iter(dates))}"
        warns: list[str] = []
        hards: list[str] = []
        softs: list[str] = []
        for i, g in enumerate(games, 1):
            bits = ""
            if stars:
                names = [s for s in (_star(sd) for sd in g.get("sides") or []) if s]
                if names:
                    bits = " · " + ", ".join(names)
            when = f" ({g['date']})" if g.get("date") and len(dates) != 1 else ""
            lines.append(f"`{i}.` **{_score_line(g.get('sides') or [])}**{when}{bits}")
            warns += _warnings(g)
            if known_players is not None:
                hard, soft = validate_game(g, known_players)
                tag = f"Game {i}" if len(games) > 1 else "Game"
                hards += [f"⚠️ {tag} can't publish until fixed: {m}" for m in hard]
                softs += [f"⚠️ {tag}: {m}" if len(games) > 1 else f"⚠️ {m}" for m in soft]
        warns = hards + warns + softs
        any_hard = bool(hards)
        if len(warns) > warn_cap:
            warns = warns[:warn_cap] + [f"⚠️ {len(warns) - warn_cap} more warnings"]
        lines += warns
        lines += [f"⚠️ {f}" for f in flags]
        if len(games) > 1:
            lines.append("✅ publishes the rest" + (" (refused until the ⚠️ games are fixed or dropped)" if any_hard else "")
                         + " · ❌ cancels · 1️⃣ drops game 1 (or reply `drop 2`)")
        else:
            lines.append("✅ publishes" + (" (refused until fixed)" if any_hard else "") + " · ❌ cancels")
        return "\n".join(lines)

    text = render(True, 8)
    if len(text) > 2000:
        text = render(False, 4)
    if len(text) > 2000:
        text = text[:1999] + "…"
    return text


def _perf_line(p: dict, side_team: str, opp: str, score: float) -> str:
    return (f"{p.get('p')} {score:.1f} · {p.get('pts', 0)} pts, {p.get('reb', 0)} reb, {p.get('ast', 0)} ast"
            f" ({short(side_team)} vs {short(opp)})")


def top_performances(games: list[dict], n: int = 3) -> list[str]:
    rows = []
    for g in games:
        sides = g.get("sides") or []
        if len(sides) != 2:
            continue
        for i, sd in enumerate(sides):
            opp = sides[1 - i].get("team") or "?"
            for p in sd.get("players") or []:
                if p.get("greyed") or p.get("note") == "Graded out" or not p.get("p"):
                    continue
                rows.append((game_score(p), p, sd.get("team") or "?", opp))
    rows.sort(key=lambda r: -r[0])
    return [_perf_line(p, team, opp, sc) for sc, p, team, opp in rows[:n]]


def summary_text(games: list[dict], reach: str, approver: str, dropped: list[str] | None = None) -> str:
    """Replaces the approval message after ✅. Scores, top game scores, reach lines. Under 2,000 characters."""
    dropped = dropped or []
    head = f"**Added {len(games)} game{'s' if len(games) != 1 else ''}** · {approver}"
    scores = []
    for g in games:
        ident = f"{g['id']} " if g.get("id") else ""
        scores.append(f"{ident}{_score_line(g.get('sides') or [])}")
    perfs = top_performances(games, 3)
    reach_lines = [ln for ln in (reach or "").splitlines() if ln.strip()]

    def build(perfs, reach_lines, scores) -> str:
        lines = [head, *scores]
        if perfs:
            lines += ["", "**Top of the batch**", GS_LINE]
            lines += [f"`{i}.` {row}" for i, row in enumerate(perfs, 1)]
        if reach_lines:
            lines += ["", "**Within reach**", *reach_lines]
        if dropped:
            lines += ["", "Dropped, not added: " + "; ".join(dropped)]
        lines.append("Site rebuilds in about a minute.")
        return "\n".join(lines)

    text = build(perfs, reach_lines, scores)
    if len(text) <= 2000:
        return text
    # Shed reach lines, then performances, then older score lines, before cutting mid-word.
    while reach_lines and len(text) > 2000:
        reach_lines.pop()
        text = build(perfs, reach_lines, scores)
    while len(perfs) > 1 and len(text) > 2000:
        perfs.pop()
        text = build(perfs, reach_lines, scores)
    if len(text) > 2000:
        text = build([], [], scores)
    if len(text) > 2000:
        text = text[:1999] + "…"
    return text
