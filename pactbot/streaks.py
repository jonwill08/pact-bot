"""Streak alerts: one short extra message after games are published.

Pure functions, no Discord and no network. The definitions mirror the site's Streaks
page (pact-stats web/src/lib/streaks.ts). Keep STREAK_TYPES in sync with the site.

- A streak is consecutive games a player (or team) was in where the condition held.
- Player streaks run across seasons (seasons in order, games in list order). Team
  streaks run inside one season only: teams are redrafted every season.
- Playoff and regular-season games both count. Games with ``full`` False are skipped.
- A player line with note "Graded out" neither extends nor breaks that player's streak
  and never affects team streaks.
- Hidden players (``raw["hidden"]``) are tracked but never named.

``raw`` is league.json from before the new games (same convention as reach.publish_note).
``base_games``, when given, is the authoritative list of the current season's games before
the new ones and replaces raw's list for that season (raw can be minutes stale).
"""
from __future__ import annotations

from dataclasses import dataclass


def _num(p: dict, k: str) -> float:
    v = p.get(k)
    return v if isinstance(v, (int, float)) else 0


def _made_att(x) -> tuple[int, int | None]:
    """"made/att" -> (made, att). Att is None when it's "?" or unreadable."""
    try:
        a, b = str(x).split("/")
        made = int(a)
    except (TypeError, ValueError):
        return 0, None
    try:
        return made, int(b)
    except ValueError:
        return made, None


def game_score(p: dict) -> float:
    """Same formula as the site. Missing FGA counts as 0 and missing FTA as FTM.
    (recap.game_score treats an unreadable "made/?" as 0/0, so it is not reused here.)"""
    fgm, fga = _made_att(p.get("fg"))
    ftm, fta = _made_att(p.get("ft"))
    fga = 0 if fga is None else fga
    fta = ftm if fta is None else fta
    return (_num(p, "pts") + 0.4 * fgm - 0.7 * fga - 0.4 * (fta - ftm) + 0.5 * _num(p, "reb")
            + _num(p, "stl") + 0.7 * _num(p, "ast") + 0.7 * _num(p, "blk") - _num(p, "to"))


def _double_double(p: dict) -> bool:
    return sum(1 for k in ("pts", "reb", "ast", "stl", "blk") if _num(p, k) >= 10) >= 2


@dataclass(frozen=True)
class StreakType:
    key: str
    scope: str           # "player" or "team"
    hot: bool            # hot / win = True; cold / loss = False
    label: str           # what the streak is, as on the site
    marks: tuple         # lengths worth an alert
    end_min: int         # shortest streak whose end is worth an alert
    test: object = None  # player condition (p -> bool); team types are decided by the score


# MUST MATCH the site's Streaks page (pact-stats web/src/lib/streaks.ts): definitions and thresholds.
STREAK_TYPES = [
    StreakType("pts15", "player", True, "15+ points", (3, 5, 8), 4, lambda p: _num(p, "pts") >= 15),
    StreakType("dd", "player", True, "double-doubles", (3, 5, 8), 3, _double_double),
    StreakType("ast10", "player", True, "10+ assists", (3, 5, 10), 3, lambda p: _num(p, "ast") >= 10),
    StreakType("reb10", "player", True, "10+ rebounds", (3, 5, 8), 4, lambda p: _num(p, "reb") >= 10),
    StreakType("gs15", "player", True, "Game Score 15+", (3, 5, 8), 4, lambda p: game_score(p) >= 15),
    StreakType("low8", "player", False, "under 8 points", (4, 6, 8), 5, lambda p: _num(p, "pts") < 8),
    StreakType("win", "team", True, "wins", (4, 6, 8, 10), 5),
    StreakType("loss", "team", False, "losses", (4, 6, 8, 10), 5),
]
TYPES = {t.key: t for t in STREAK_TYPES}
MAX_LINES = 4
MAX_CHARS = 2000


@dataclass
class StreakEvent:
    kind: str                       # "milestone", "record" or "end"
    type: str
    who: str                        # gamertag or team name
    length: int                     # length reached (milestone, record) or length that just ended (end)
    tie: bool = False               # record: ties rather than beats
    record: int = 0                 # record: the old record length
    holder: str | None = None       # record: who held it (None if unknown, hidden or the same streaker)
    holder_season: str | None = None
    opponent: str | None = None     # end of a team streak: the other team
    ended_by_tie: bool = False


@dataclass
class Run:
    type: str
    who: str
    length: int
    season: str          # season the run ended in (or is still going in)
    active: bool = False


class _Tracker:
    def __init__(self, hidden: set[str]):
        self.hidden = hidden
        self.len: dict[tuple, int] = {}
        self.names: dict[str, str] = {}
        self.best: dict[str, tuple[int, str | None, str | None]] = {t.key: (0, None, None) for t in STREAK_TYPES}
        self.runs: list[Run] = []
        self.season = ""

    def _hidden(self, t: StreakType, who: str) -> bool:
        return t.scope == "player" and who.lower() in self.hidden

    def start_season(self, season: str) -> None:
        for key in [k for k in self.len if TYPES[k[0]].scope == "team"]:
            n = self.len.pop(key)
            if n:
                self.runs.append(Run(key[0], key[1], n, self.season))
        self.season = season

    def _step(self, t: StreakType, who: str, held: bool, new: bool, out: list, opponent=None, tie=False) -> None:
        key = (t.key, who.lower() if t.scope == "player" else who)
        if t.scope == "player":
            self.names[key[1]] = who
        prev = self.len.get(key, 0)
        if not held:
            if prev:
                self.runs.append(Run(t.key, who, prev, self.season))
            self.len[key] = 0
            if new and prev >= t.end_min and not self._hidden(t, who):
                out.append(StreakEvent("end", t.key, who, prev, opponent=opponent, ended_by_tie=tie))
            return
        n = prev + 1
        self.len[key] = n
        best, holder, hseason = self.best[t.key]
        quiet = not new or self._hidden(t, who)
        # Someone extending his own record: only say so at a mark or every 5, so one long run isn't posted every game.
        own = (bool(holder) and holder.lower() == who.lower() and prev == best
               and (t.scope == "player" or hseason == self.season))
        if not quiet and n >= t.marks[0] and n >= best and (not own or n in t.marks or n % 5 == 0):
            shown = holder if holder and holder.lower() not in self.hidden else None
            if shown and shown.lower() == who.lower() and (t.scope == "player" or hseason == self.season):
                shown = None
            out.append(StreakEvent("record", t.key, who, n, tie=n == best, record=best,
                                   holder=shown, holder_season=hseason if shown else None))
        elif not quiet and n in t.marks:
            out.append(StreakEvent("milestone", t.key, who, n))
        if n > best:
            self.best[t.key] = (n, who, self.season)

    def feed(self, game: dict, new: bool = False) -> list[StreakEvent]:
        out: list[StreakEvent] = []
        if game.get("full") is False:
            return out
        sides = game.get("sides") or []
        for sd in sides:
            for p in sd.get("players") or []:
                if p.get("note") == "Graded out" or not p.get("p"):
                    continue
                for t in STREAK_TYPES:
                    if t.scope == "player":
                        self._step(t, p["p"], bool(t.test(p)), new, out)
        if len(sides) == 2 and all(isinstance(s.get("pts"), (int, float)) and s.get("team") for s in sides):
            for me, other in ((sides[0], sides[1]), (sides[1], sides[0])):
                tie = me["pts"] == other["pts"]
                self._step(TYPES["win"], me["team"], me["pts"] > other["pts"], new, out, other["team"], tie)
                self._step(TYPES["loss"], me["team"], me["pts"] < other["pts"], new, out, other["team"], tie)
        return out


def _season_key(s: str):
    return (0, int(s)) if str(s).isdigit() else (1, str(s))


def _tracker(raw: dict, base_games: list[dict] | None, new_games: list[dict]) -> _Tracker:
    raw = raw or {}
    cur = str(raw.get("current_season") or "")
    seasons = {str(k): list((v or {}).get("games") or []) for k, v in (raw.get("seasons") or {}).items()}
    if base_games is not None:
        seasons[cur] = list(base_games)
    else:
        ids = {g.get("id") for g in new_games if g.get("id") is not None}
        seasons[cur] = [g for g in seasons.get(cur, []) if g.get("id") not in ids]
    order = sorted((s for s in seasons if s != cur), key=_season_key) + [cur]
    tr = _Tracker({str(k).lower() for k in (raw.get("hidden") or {})})
    for s in order:
        tr.start_season(s)
        for g in seasons[s]:
            tr.feed(g)
    return tr


def streak_events(raw: dict, new_games: list[dict], base_games: list[dict] | None = None) -> list[StreakEvent]:
    """Notable events from publishing ``new_games`` in order: deduped and ordered for display, not capped."""
    tr = _tracker(raw, base_games, new_games)
    events: list[StreakEvent] = []
    for g in new_games:
        events += tr.feed(g, new=True)
    rank = {"record": 0, "end": 1, "milestone": 2}
    best: dict[tuple, StreakEvent] = {}
    for e in events:
        k = (e.type, e.who.lower())
        old = best.get(k)
        if old is None or (rank[e.kind], -e.length) < (rank[old.kind], -old.length):
            best[k] = e
    return sorted(best.values(), key=lambda e: (rank[e.kind], -e.length, e.who.lower(), e.type))


def _season_label(s: str | None) -> str:
    return f"S{s}" if s and str(s).isdigit() else str(s or "")


_RUN = {"pts15": "15+ point games", "dd": "double-doubles", "ast10": "10+ assists", "reb10": "10+ rebounds",
        "gs15": "Game Score 15+ games"}
_STRAIGHT = {"pts15": "straight 15+ point games", "dd": "straight double-doubles", "ast10": "straight 10+ assist games",
             "reb10": "straight 10+ rebound games", "gs15": "straight games with a Game Score of 15+"}


def _line(e: StreakEvent) -> str:
    t = TYPES[e.type]
    if e.kind == "end":
        if t.scope == "team":
            word = "win" if t.hot else "losing"
            how = ""
            if e.opponent:
                if e.ended_by_tie:
                    how = f", ended in a tie with {e.opponent}"
                else:
                    how = f", snapped by {e.opponent}" if t.hot else f", ended with a win over {e.opponent}"
            return f"🛑 {e.who}'s {e.length}-game {word} streak is over{how}"
        if not t.hot:
            return f"🛑 {e.who} finally broke out after {e.length} straight games under 8 points"
        return f"🛑 {e.who}'s {e.length}-game run of {_RUN[e.type]} is over"
    icon = "🔥" if t.hot else "🧊"
    if t.scope == "team":
        body = f"{e.who} has {'won' if t.hot else 'lost'} {e.length} straight"
    elif e.type == "low8":
        body = f"{e.who} has scored under 8 points in {e.length} straight games"
    else:
        body = f"{e.who} has {e.length} {_STRAIGHT[e.type]}"
    if e.kind == "record":
        what = "league record" if t.scope == "team" else "record"
        held = f" ({e.holder}, {_season_label(e.holder_season)})" if e.holder else ""
        if e.tie:
            body += f", tying the {what} of {e.record}{held}"
        else:
            body += f", a new {what}" + (f", passing {e.record}{held}" if e.record else "")
    return f"{icon} {body}"


def format_events(events: list[StreakEvent]) -> str:
    lines = [_line(e) for e in events[:MAX_LINES]]
    if not lines:
        return ""
    text = "**Streaks**"
    kept = 0
    for ln in lines:
        if len(text) + 1 + len(ln) > MAX_CHARS:
            break
        text += "\n" + ln
        kept += 1
    if not kept:  # one line too long for the message: cut that line, not the header
        text += "\n" + lines[0][:MAX_CHARS - len(text) - 2] + "…"
    return text


def streak_alerts(raw: dict, new_games: list[dict], base_games: list[dict] | None = None) -> str:
    """The extra Discord message for the newly published games, or "" when nothing is notable."""
    if not new_games:
        return ""
    return format_events(streak_events(raw, new_games, base_games))


@dataclass
class Streak:
    type: str
    who: str
    length: int
    season: str = ""


def current_streaks(raw: dict) -> list[Streak]:
    """Active streaks as of raw, longest first. Hidden players are left out."""
    tr = _tracker(raw, None, [])
    out = [Streak(k[0], tr.names.get(k[1], k[1]), n, tr.season) for k, n in tr.len.items()
           if n and not tr._hidden(TYPES[k[0]], k[1])]
    return sorted(out, key=lambda s: (-s.length, s.who.lower(), s.type))


def all_time_streaks(raw: dict) -> list[Run]:
    """Every streak ever (finished or still active), longest first. Hidden players are left out."""
    tr = _tracker(raw, None, [])
    runs = list(tr.runs) + [Run(k[0], tr.names.get(k[1], k[1]), n, tr.season, True)
                            for k, n in tr.len.items() if n]
    runs = [r for r in runs if not tr._hidden(TYPES[r.type], r.who)]
    return sorted(runs, key=lambda r: (-r.length, r.who.lower(), r.type))
