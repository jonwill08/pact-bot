"""Records within reach.

Callouts for counting stats a player can still catch: points, rebounds, assists,
steals, blocks. Everything comes from regular-season box scores already in
league.json. Playoff games are left out (the site keeps them separate). Graded-out
lines are ignored. There is no record-book field in the export; single-game highs
here are the same marks the site lists for these five stats. Single-season totals
are the sum of one player's regular-season games, which the site does not show
as its own table.

Thresholds:

- Single-season record: the highest season total in that stat, any season.
  Within reach when the gap to *tie* it is at most ``SEASON_GAP`` (50 points,
  15 for rebounds, assists, steals, and blocks) and that gap still fits in the
  games the player's team has left, at his current per-game average. Pace needs
  at least ``MIN_GP`` (2) games. A gap that lands exactly on the average still
  counts. Teams play every other team twice (``PER_OPP`` in digest.py).
  Someone already tied for the record, with games left, is listed too: one
  more of that stat owns it. A player who already owns it alone is not listed.
- Single-game record: the highest mark in one regular-season game, any season.
  Within reach when the player's best game *this season* is 1 or 2 short
  (``SINGLE_GAME_GAP``). That game has to be within the last ``SINGLE_GAME_DAYS``
  (21) days, so a November near-miss doesn't get reposted all season. Undated
  games are kept.
- Order: every callout is ranked by gap divided by its threshold, smallest
  first, so the most imminent line shows first. A tie for the record ranks as
  a gap of 0.
- Roster: when the current season has rosters, only those players are watched
  (a waived player isn't about to play). Hidden players are never named.
- Caps: the digest takes at most ``DIGEST_CAP`` (5) lines, one per player.
  A just-published game adds at most ``PUBLISH_CAP`` (2) lines, and only about
  players in that game: records broken or tied, then a line from the game that
  is 1–2 off a single-game record, then a season total the game *newly* moved
  inside the fixed gap and that is still makeable at his pace. Someone who was
  already within reach is not repeated. Near-misses in one post use the same
  gap/threshold rank.

``publish_note`` expects league.json from *before* the game was added. That's
the file the bot still has when it commits the game; the site rebuilds after.
"""
from __future__ import annotations

import datetime as dt

CATS = (
    ("pts", "point", "points"),
    ("reb", "rebound", "rebounds"),
    ("ast", "assist", "assists"),
    ("stl", "steal", "steals"),
    ("blk", "block", "blocks"),
)

# Fixed gaps for a single-season total. Points are on a different scale than the rest.
SEASON_GAP = {"pts": 50, "reb": 15, "ast": 15, "stl": 15, "blk": 15}
MIN_GP = 2
SINGLE_GAME_GAP = 2
SINGLE_GAME_DAYS = 21
DIGEST_CAP = 5
PUBLISH_CAP = 2

# Publish-line priority. Lower is mentioned first.
_PRI_GAME_BREAK = 0
_PRI_SEASON_BREAK = 1
_PRI_GAME_TIE = 2
_PRI_SEASON_TIE = 3
_PRI_GAME_NEAR = 4
_PRI_SEASON_NEAR = 5


class _Rec:
    def __init__(self):
        self.value = 0
        self.holders: list[tuple[str, str]] = []


class _Player:
    def __init__(self):
        self.gp = 0
        self.totals = {k: 0 for k, _, _ in CATS}
        self.team = ""
        self.best = {k: 0 for k, _, _ in CATS}
        self.best_date = {k: "" for k, _, _ in CATS}
        self.best_label = {k: "" for k, _, _ in CATS}


class _Book:
    def __init__(self):
        self.schedule = 0
        self.team_gp: dict[str, int] = {}
        self.players: dict[str, _Player] = {}
        self.season_rec = {k: _Rec() for k, _, _ in CATS}
        self.game_rec = {k: _Rec() for k, _, _ in CATS}
        self.active: set[str] | None = None
        self.hidden: set[str] = set()
        self.current = ""
        self.rosters: dict = {}


class _Item:
    def __init__(self, rank: tuple, players: set[str], text: str):
        self.rank = rank
        self.players = players
        self.text = text


def _num(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _unit(index: int, n: int) -> str:
    _, one, many = CATS[index]
    return one if n == 1 else many


def _bump(rec: _Rec, value: int, name: str, season: str) -> None:
    if value <= 0:
        return
    if value > rec.value:
        rec.value = value
        rec.holders = [(name, season)]
    elif value == rec.value and (name, season) not in rec.holders:
        rec.holders.append((name, season))


def _schedule_len(n: int) -> int:
    from .digest import PER_OPP
    return PER_OPP * (n - 1) if n >= 2 else 0


def _book(raw: dict, extra: dict | list | None = None) -> _Book | None:
    """Regular-season totals and records. ``extra`` is one game, or a list of games, not in ``raw`` yet."""
    seasons = raw.get("seasons") or {}
    current = str(raw.get("current_season", ""))
    if current not in seasons:
        return None
    book = _Book()
    book.current = current
    book.hidden = set((raw.get("hidden") or {}).keys())
    book.rosters = seasons[current].get("rosters") or {}
    if book.rosters:
        book.active = {n for names in book.rosters.values() for n in names}

    # season -> player -> stat totals. Single-game records are bumped per game, below.
    totals: dict[str, dict[str, dict[str, int]]] = {}

    def eat(season_key: str, g: dict) -> None:
        if g.get("playoff"):
            return
        # Games left is this season's schedule only. Team names repeat across seasons.
        if season_key == current:
            seen: set[str] = set()
            for sd in g.get("sides") or []:
                team = sd.get("team") or ""
                if team and team not in seen:
                    seen.add(team)
                    book.team_gp[team] = book.team_gp.get(team, 0) + 1
        if g.get("full") is False:
            return
        for sd in g.get("sides") or []:
            team = sd.get("team") or ""
            for p in sd.get("players") or []:
                if p.get("note") == "Graded out":
                    continue
                name = p.get("p")
                if not name:
                    continue
                bucket = totals.setdefault(season_key, {}).setdefault(name, {k: 0 for k, _, _ in CATS})
                pl = None
                if season_key == current:
                    pl = book.players.setdefault(name, _Player())
                    pl.gp += 1
                    pl.team = team or pl.team
                for k, _, _ in CATS:
                    v = _num(p.get(k))
                    bucket[k] += v
                    if v > 0:
                        _bump(book.game_rec[k], v, name, season_key)
                    if pl is None:
                        continue
                    pl.totals[k] += v
                    if v > pl.best[k]:
                        pl.best[k] = v
                        pl.best_date[k] = g.get("date") or ""
                        pl.best_label[k] = g.get("label") or ""
                    elif v == pl.best[k] and v > 0 and g.get("date"):
                        # Same high later in the file: the recent date is what the 21-day window sees.
                        pl.best_date[k] = g.get("date")
                        if g.get("label"):
                            pl.best_label[k] = g.get("label")

    for sk, S in seasons.items():
        for g in S.get("games") or []:
            eat(str(sk), g)
    extras = extra if isinstance(extra, list) else ([extra] if extra else [])
    for g in extras:
        eat(current, g)

    for sk, by_name in totals.items():
        for name, tots in by_name.items():
            for k, _, _ in CATS:
                _bump(book.season_rec[k], tots[k], name, sk)

    standings = seasons[current].get("standings") or []
    n = len(standings) or len(book.team_gp)
    book.schedule = _schedule_len(n)
    return book


def _team_of(book: _Book, name: str) -> str:
    for team, names in book.rosters.items():
        if name in names:
            return team
    pl = book.players.get(name)
    return pl.team if pl else ""


def _left(book: _Book, team: str) -> int:
    if not team or book.schedule <= 0:
        return 0
    return max(0, book.schedule - book.team_gp.get(team, 0))


def _in_reach(gap: int, gp: int, total: int, games_left: int) -> bool:
    """Gap is coverable in the games left at the current average. Integer math, so a
    gap that lands exactly on the average still counts."""
    if gap <= 0 or gp < MIN_GP or total <= 0 or games_left <= 0:
        return False
    return gap * gp <= total * games_left


def _season_close(gap: int, gp: int, total: int, games_left: int, stat: str) -> bool:
    """Inside the fixed gap, and still makeable at this pace before the schedule runs out."""
    if gap <= 0 or gap > SEASON_GAP[stat]:
        return False
    return _in_reach(gap, gp, total, games_left)


def _closeness(gap: int, limit: int) -> float:
    """Smaller means more imminent. A tie (gap 0) ranks ahead of every chase."""
    return gap / limit


def _holder_text(holders: list[tuple[str, str]], current: str, hidden: set[str]) -> str:
    visible = [h for h in holders if h[0] not in hidden]
    cur = sorted((h for h in visible if h[1] == current), key=lambda h: h[0].lower())
    old = sorted((h for h in visible if h[1] != current), key=lambda h: (int(h[1]) if str(h[1]).isdigit() else 0, h[0].lower()))
    parts = [h[0] for h in cur] + [f"{h[0]} in S{h[1]}" for h in old]
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return ", ".join(parts[:-1]) + ", and " + parts[-1]


def _mark(rec: _Rec, current: str, hidden: set[str]) -> str:
    who = _holder_text(rec.holders, current, hidden)
    return f"{rec.value}, {who}" if who else str(rec.value)


def _was(rec: _Rec, current: str, hidden: set[str], skip: str | None = None) -> str:
    holders = [h for h in rec.holders if not (skip and h[0] == skip and h[1] == current)]
    who = _holder_text(holders, current, hidden)
    return f"was {rec.value}, {who}" if who else f"was {rec.value}"


def _names(names: list[str]) -> str:
    names = sorted(names, key=str.lower)
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + ", and " + names[-1]


def _fresh(date_text: str, today: dt.date) -> bool:
    if not (date_text or "").strip():
        return True
    from .digest import game_date
    d = game_date(date_text, today)
    if d is None:
        return True
    if d > today:
        return False
    return (today - d).days <= SINGLE_GAME_DAYS


def _watched(book: _Book, name: str) -> bool:
    if name in book.hidden:
        return False
    if book.active is not None and name not in book.active:
        return False
    return True


def _collect(raw: dict, today: dt.date) -> tuple[list[_Item], list[_Item]]:
    book = _book(raw)
    if book is None:
        return [], []
    season: list[_Item] = []
    single: list[_Item] = []
    # Tie lines first, one per stat, covering every rostered player who shares the mark.
    for i, (k, _, many) in enumerate(CATS):
        rec = book.season_rec[k]
        if rec.value <= 0 or len(rec.holders) < 2:
            continue
        active = []
        for name, pl in book.players.items():
            if not _watched(book, name):
                continue
            if pl.totals[k] != rec.value or pl.gp <= 0:
                continue
            if _left(book, _team_of(book, name)) <= 0:
                continue
            active.append(name)
        if not active:
            continue
        label = _names(active)
        others = [h for h in rec.holders if not (h[1] == book.current and h[0] in active)]
        who = _holder_text(others, book.current, book.hidden)
        verb = "is" if len(active) == 1 else "are"
        text = f"{label} {verb} tied for the single-season {many} record at **{rec.value}**"
        if who:
            text += f" ({who})"
        text += ". One more owns it."
        # Already tied: gap 0, so this ranks ahead of every chase.
        season.append(_Item((_closeness(0, SEASON_GAP[k]), 0, i, label.lower()), set(active), text))

    for name, pl in book.players.items():
        if not _watched(book, name):
            continue
        left = _left(book, _team_of(book, name))
        for i, (k, _, _) in enumerate(CATS):
            rec = book.season_rec[k]
            gap = rec.value - pl.totals[k]
            if rec.value <= 0 or not _season_close(gap, pl.gp, pl.totals[k], left, k):
                continue
            text = (f"{name} needs **{gap}** more {_unit(i, gap)} for the single-season record "
                    f"({_mark(rec, book.current, book.hidden)})")
            season.append(_Item((_closeness(gap, SEASON_GAP[k]), gap, i, name.lower()), {name}, text))

        for i, (k, _, _) in enumerate(CATS):
            rec = book.game_rec[k]
            best = pl.best[k]
            if rec.value <= 0 or best <= 0:
                continue
            gap = rec.value - best
            if gap <= 0 or gap > SINGLE_GAME_GAP:
                continue
            if not _fresh(pl.best_date[k], today):
                continue
            text = (f"{name} is **{gap}** {_unit(i, gap)} off the single-game record "
                    f"({_mark(rec, book.current, book.hidden)})")
            single.append(_Item((_closeness(gap, SINGLE_GAME_GAP), gap, i, name.lower()), {name}, text))
    return season, single


def _pick(items: list[_Item]) -> list[_Item]:
    """Most imminent first (smallest gap / threshold). One line per player."""
    used: set[str] = set()
    out: list[_Item] = []
    for item in sorted(items, key=lambda it: it.rank):
        if len(out) >= DIGEST_CAP:
            break
        if item.players & used:
            continue
        out.append(item)
        used.update(item.players)
    return out


def digest_lines(raw: dict, today: dt.date) -> list[str]:
    """Lines for the Sunday digest's "Within reach" section, or [] when nobody qualifies."""
    season, single = _collect(raw, today)
    return [item.text for item in _pick(season + single)]


def _game_break_line(name: str, index: int, value: int, rec: _Rec, current: str, hidden: set[str]) -> str:
    return (f"{name}'s **{value}** {_unit(index, value)} is a new single-game record "
            f"({_was(rec, current, hidden, name)})")


def _publish_events(raw: dict, games: list[dict]) -> list[tuple]:
    """Record lines for one or more games that are not in ``raw`` yet. Same rules as a single publish."""
    games = [g for g in games if g and not g.get("playoff")]
    if not games:
        return []
    pre = _book(raw)
    post = _book(raw, games)
    if pre is None or post is None:
        return []
    events: list[tuple] = []
    current = post.current
    hidden = post.hidden

    for game in games:
        _events_for_game(game, pre, post, current, hidden, events)
    events.sort()
    return events


def _events_for_game(game, pre, post, current, hidden, events) -> None:
    for sd in game.get("sides") or []:
        team = sd.get("team") or ""
        for p in sd.get("players") or []:
            if p.get("note") == "Graded out" or p.get("greyed"):
                continue
            name = p.get("p")
            if not name or name in hidden:
                continue
            pre_pl = pre.players.get(name)
            post_pl = post.players.get(name)
            if post_pl is None:
                continue
            for i, (k, _, many) in enumerate(CATS):
                val = _num(p.get(k))
                pre_game = pre.game_rec[k]
                post_game = post.game_rec[k]
                holds = any(h[0] == name for h in pre_game.holders)
                if val > pre_game.value > 0:
                    events.append((_PRI_GAME_BREAK, -val, i, name.lower(),
                                   _game_break_line(name, i, val, pre_game, current, hidden)))
                elif val > 0 and val == pre_game.value == post_game.value:
                    who = _holder_text(pre_game.holders, current, hidden)
                    tail = f" ({who})" if who else ""
                    events.append((_PRI_GAME_TIE, 0, i, name.lower(),
                                   f"{name}'s **{val}** {_unit(i, val)} ties the single-game record{tail}"))
                elif (val > 0 and post_game.value == pre_game.value and not holds
                      and 0 < pre_game.value - val <= SINGLE_GAME_GAP):
                    # The record survived this game, and this player isn't already on it.
                    gap = pre_game.value - val
                    events.append((_PRI_GAME_NEAR, _closeness(gap, SINGLE_GAME_GAP), i, name.lower(),
                                   f"{name} is **{gap}** {_unit(i, gap)} off the single-game record "
                                   f"({_mark(pre_game, current, hidden)})"))

                pre_total = pre_pl.totals[k] if pre_pl else 0
                pre_gp = pre_pl.gp if pre_pl else 0
                post_total = post_pl.totals[k]
                srec = pre.season_rec[k]
                post_rec = post.season_rec[k]
                if srec.value > 0 and post_total > srec.value:
                    was = _was(srec, current, hidden, name)
                    others = [h for h in srec.holders if not (h[0] == name and h[1] == current)]
                    if others:
                        text = f"{name} takes the single-season {many} record with **{post_total}** ({was})"
                    else:
                        text = f"{name} extends the single-season {many} record to **{post_total}** ({was})"
                    events.append((_PRI_SEASON_BREAK, -post_total, i, name.lower(), text))
                elif srec.value > 0 and post_total == srec.value and pre_total < srec.value:
                    who = _holder_text(srec.holders, current, hidden)
                    tail = f" ({who})" if who else ""
                    events.append((_PRI_SEASON_TIE, 0, i, name.lower(),
                                   f"{name} ties the single-season {many} record at **{srec.value}**{tail}"))
                elif val > 0 and post_rec.value > post_total:
                    gap = post_rec.value - post_total
                    pre_gap = srec.value - pre_total
                    pre_team = _team_of(pre, name) if pre_pl else team
                    post_team = team or _team_of(post, name)
                    was_in = _season_close(pre_gap, pre_gp, pre_total, _left(pre, pre_team), k)
                    now_in = _season_close(gap, post_pl.gp, post_total, _left(post, post_team), k)
                    if now_in and not was_in:
                        events.append((_PRI_SEASON_NEAR, _closeness(gap, SEASON_GAP[k]), i, name.lower(),
                                       f"{name} needs **{gap}** more {_unit(i, gap)} for the single-season record "
                                       f"({_mark(post_rec, current, hidden)})"))

def _join_events(events: list[tuple], cap: int) -> str:
    lines: list[str] = []
    seen: set[str] = set()
    for *_, text in events:
        if text in seen:
            continue
        seen.add(text)
        lines.append(text)
        if len(lines) >= cap:
            break
    return "\n".join(lines)


def publish_note(raw: dict, game: dict) -> str:
    """Up to two lines about the game just published, or "" when it changes nothing in range.

    ``raw`` is league.json before this game is in it.
    """
    if not game or not isinstance(game, dict):
        return ""
    return _join_events(_publish_events(raw, [game]), PUBLISH_CAP)


def batch_notes(raw: dict, games: list[dict], cap: int = 4) -> str:
    """Reach lines for a batch of games published together. ``raw`` is league.json from before any of them."""
    return _join_events(_publish_events(raw, games), cap)


def published_message(done: str, recap: str, note: str) -> str:
    """The Discord message sent after an approved edit. Drops the reach note if the
    whole thing wouldn't fit in 2,000 characters, instead of cutting the recap."""
    def build(extra: str) -> str:
        lines = [f"Published: {done}."]
        if recap:
            lines.append(f"> {recap}")
        if extra:
            lines.append(extra)
        lines.append("The site rebuilds in about a minute.")
        return "\n".join(lines)

    text = build(note)
    if len(text) <= 2000:
        return text
    return build("")


MAX_WATCH_DAYS = 60
_STAT_NAMES = {
    "pt": "pts", "pts": "pts", "point": "pts", "points": "pts", "scoring": "pts",
    "reb": "reb", "rebound": "reb", "rebounds": "reb", "boards": "reb",
    "ast": "ast", "assist": "ast", "assists": "ast",
    "stl": "stl", "steal": "stl", "steals": "stl",
    "blk": "blk", "block": "blk", "blocks": "blk",
}


def _parse_stat(stat: str | None) -> str | None:
    if not stat or not str(stat).strip():
        return None
    key = _STAT_NAMES.get(str(stat).strip().lower())
    if key:
        return key
    raise ValueError(str(stat).strip())


def _parse_kind(kind: str | None) -> str:
    k = (kind or "both").strip().lower().replace("-", "_").replace(" ", "_")
    if k in ("single", "single_game", "game", "games", "near", "near_miss", "near_misses"):
        return "single_game"
    if k in ("season", "seasons", "total", "totals", "chase", "chases"):
        return "season"
    return "both"


def _within_days(date_text: str, today: dt.date, days: int) -> bool:
    if not (date_text or "").strip():
        return True
    from .digest import game_date
    d = game_date(date_text, today)
    if d is None:
        return True
    if d > today:
        return False
    return (today - d).days <= days


def _pace_note(gap: int, gp: int, total: int, left: int) -> str:
    if gp < MIN_GP:
        pace = f"{total / gp:.1f}/g" if gp else "no games"
        return f"{pace}, {left} left, pace not counted (under {MIN_GP} games)"
    pace = total / gp
    if left <= 0:
        return f"{pace:.1f}/g, 0 left, not reachable"
    if _in_reach(gap if gap > 0 else 1, gp, total, left):
        return f"{pace:.1f}/g, {left} left, reachable at that pace"
    return f"{pace:.1f}/g, {left} left, not reachable at that pace"


def records_watch(raw: dict, today: dt.date, kind: str = "both", days: int = SINGLE_GAME_DAYS,
                  player: str | None = None, stat: str | None = None, closest: int | None = None) -> str:
    """Plain-text record book for the Q&A agent. Numbers come only from regular-season box scores.

    Default gaps match the digest: 1–2 short of a single-game record, 50 points or 15 otherwise
    for a season total. ``closest`` returns that many nearest chasers even past those gaps.
    A named player is always included. ``days`` filters single-game near misses (max 60).
    """
    try:
        stat_key = _parse_stat(stat)
    except ValueError as e:
        return f"Unknown stat '{e}'. Use pts, reb, ast, stl, or blk."
    book = _book(raw)
    if book is None:
        return "No season data in league.json."
    try:
        days_n = int(days if days is not None else SINGLE_GAME_DAYS)
    except (TypeError, ValueError):
        days_n = SINGLE_GAME_DAYS
    capped = days_n > MAX_WATCH_DAYS
    days_n = min(MAX_WATCH_DAYS, max(1, days_n))
    try:
        top_n = None if closest is None or closest == "" else max(1, min(20, int(closest)))
    except (TypeError, ValueError):
        top_n = None
    which = _parse_kind(kind)
    want = [i for i, (k, _, _) in enumerate(CATS) if stat_key is None or k == stat_key]
    who = (player or "").strip()
    who_l = who.lower()

    def named(name: str) -> bool:
        return not who or name.lower() == who_l

    lines: list[str] = []
    if capped:
        lines.append(f"Lookback capped at {MAX_WATCH_DAYS} days.")
    if top_n:
        lines.append(f"Closest {top_n}, usual gaps not applied (digest uses 1–2 for a game, 50 points / 15 otherwise for a season).")
    else:
        lines.append("Digest gaps: a single game is close at 1–2 short. A season total is close at 50 points, or 15 for rebounds, assists, steals, and blocks, and only if that gap fits in the games left at the current pace.")

    def record_block(title: str, recs: dict) -> None:
        lines.append("")
        lines.append(title)
        for i in want:
            k, _, many = CATS[i]
            rec = recs[k]
            holder = _holder_text(rec.holders, book.current, book.hidden) if rec.value else ""
            lines.append(f"{many}: {rec.value}" + (f", {holder}" if holder else ", none yet"))

    if which in ("both", "single_game"):
        record_block("Single-game records (regular season, any season)", book.game_rec)
    if which in ("both", "season"):
        record_block("Single-season records (regular-season totals)", book.season_rec)

    if which in ("both", "single_game"):
        misses = []
        for name, pl in book.players.items():
            if name in book.hidden or not named(name) or not _watched(book, name):
                continue
            for i in want:
                k, one, many = CATS[i]
                rec = book.game_rec[k]
                best = pl.best[k]
                if rec.value <= 0 or best <= 0:
                    continue
                gap = rec.value - best
                if gap <= 0:
                    continue
                in_window = _within_days(pl.best_date[k], today, days_n)
                if not in_window and not who:
                    continue
                if top_n is None and not who and gap > SINGLE_GAME_GAP:
                    continue
                when = ", ".join(x for x in (pl.best_label[k], pl.best_date[k]) if x) or "date unknown"
                outside = "" if in_window else f", outside the {days_n}-day window"
                unit = one if gap == 1 else many
                holder = _holder_text(rec.holders, book.current, book.hidden) or "the record"
                misses.append((gap / max(SINGLE_GAME_GAP, 1), gap, i, name.lower(),
                               f"{name}: {best} {many}, {gap} {unit} short of {rec.value} ({holder}). {when}{outside}."))
        misses.sort()
        if top_n:
            misses = misses[:top_n]
        lines.append("")
        lines.append(f"Single-game near misses (last {days_n} days)" if not who else f"Single-game, {who}")
        if misses:
            lines += [m[-1] for m in misses]
        else:
            lines.append("None.")

    if which in ("both", "season"):
        chases = []
        for name, pl in book.players.items():
            if name in book.hidden or not named(name) or not _watched(book, name):
                continue
            left = _left(book, _team_of(book, name))
            for i in want:
                k, _, many = CATS[i]
                rec = book.season_rec[k]
                if rec.value <= 0:
                    continue
                gap = rec.value - pl.totals[k]
                if gap < 0 or pl.gp <= 0:
                    continue
                if gap == 0 and len(rec.holders) < 2:
                    continue
                # No games left means he can't add to the total, so he isn't closing in.
                if not who and left <= 0:
                    continue
                if top_n is None and not who and gap > SEASON_GAP[k]:
                    continue
                pace = _pace_note(max(gap, 1), pl.gp, pl.totals[k], left)
                holder = _holder_text(rec.holders, book.current, book.hidden) or "the record"
                if gap == 0:
                    text = f"{name}: {pl.totals[k]} {many}, tied for {rec.value} ({holder}). One more owns it. {pace}."
                    rank_gap = 0
                else:
                    text = f"{name}: {pl.totals[k]} {many}, needs {gap} more for {rec.value} ({holder}). {pace}."
                    rank_gap = gap
                chases.append((_closeness(rank_gap, SEASON_GAP[k]), rank_gap, i, name.lower(), text))
        chases.sort()
        if top_n:
            chases = chases[:top_n]
        lines.append("")
        lines.append(f"Season chases" + (f", {who}" if who else ""))
        if chases:
            lines += [c[-1] for c in chases]
        else:
            lines.append("None inside the gap with games left.")
    if who and not any(n.lower() == who_l for n in book.players):
        lines.append("")
        lines.append(f"No regular-season games for {who} this season.")
    text = "\n".join(lines).strip()
    if len(text) > 6000:
        text = text[:5999] + "…"
    return text
