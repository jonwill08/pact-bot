"""League data: loads league.json (from a URL or the local file) and answers stat questions.

Everything here is pure Python with no Discord dependency, so it can be unit tested.
"""
from __future__ import annotations

import json
import math
import re
import time
from collections import defaultdict
from difflib import get_close_matches
from pathlib import Path

import httpx

from .moves import rosters
from .recap import game_score

LOCAL_FILE = Path(__file__).resolve().parent.parent / "data" / "league.json"

# Stat keys in league.json -> display labels. "low" means lower is better.
STATS = {
    "pts": ("Points", False), "reb": ("Rebounds", False), "ast": ("Assists", False),
    "stl": ("Steals", False), "blk": ("Blocks", False), "to": ("Turnovers", True),
    "fg": ("FG%", False), "tp": ("3P%", False), "ft": ("FT%", False),
    "opp": ("Opponent PPG", True), "net": ("Net", False),
}


STALE_SECONDS = 3600  # both sources are normally read every five minutes


def _ago(seconds: float) -> str:
    n, unit = (seconds / 3600, "hour") if seconds < 172800 else (seconds / 86400, "day")
    return f"{int(n)} {unit}{'s' * (int(n) != 1)}"


class League:
    def __init__(self, url: str | None = None, refresh_seconds: int = 300):
        self.url = url
        self.refresh_seconds = refresh_seconds
        self.raw: dict = {}
        self.loaded_at = 0.0
        self.source = ""
        self.sheet: dict | None = None  # contract sheet read from the league database, when that is the writer
        self.sheet_at = 0.0  # when that sheet was last read
        self.sheet_expected = False  # contracts live in the database, so league.json's copy misses approved moves

    # ---------- loading ----------
    def load(self) -> None:
        """Load from the URL if set, else the bundled file. Keeps old data if a refresh fails."""
        if self.url:
            try:
                r = httpx.get(self.url, timeout=10, follow_redirects=True)
                r.raise_for_status()
                self.raw = r.json()
                self._overlay()
                self.source = self.url
                self.loaded_at = time.time()
                return
            except Exception:
                if self.raw:
                    return
        self.raw = json.loads(LOCAL_FILE.read_text())
        self._overlay()
        self.source = str(LOCAL_FILE)
        self.loaded_at = time.time()

    @property
    def on_backup(self) -> bool:
        """True while answers come from the copy packed in the bot because the published feed couldn't be read.

        That copy can be a season behind, so it is good enough to read from and never to save a game against."""
        return bool(self.url) and self.source == str(LOCAL_FILE)

    def stale(self) -> str:
        """What an answer has to admit when the data behind it is old. Empty when everything is fresh."""
        out, now = [], time.time()
        if self.on_backup:
            out.append("The stats site can't be read, so this comes from a copy packed in the bot that can be a season behind.")
        elif self.url and now - self.loaded_at > STALE_SECONDS:
            out.append(f"The stats site hasn't answered for {_ago(now - self.loaded_at)}, so newer games may be missing.")
        if self.sheet and now - self.sheet_at > STALE_SECONDS:
            out.append(f"The contract sheet was last read {_ago(now - self.sheet_at)} ago, so newer moves may be missing.")
        elif self.sheet_expected and not self.sheet:
            out.append("The live contract sheet can't be read, so contracts and current teams come from an older copy and may miss approved moves.")
        return " ".join(out)

    def use_sheet(self, sheet: dict | None, read_at: float | None = None) -> None:
        """Answer contract, transaction and free-agent questions from the league database's sheet.

        With database moves on, approved moves never reach league.json, so its copies stay frozen."""
        if sheet and sheet.get("CONTRACTS4"):
            self.sheet, self.sheet_at = sheet, time.time() if read_at is None else read_at
            self._overlay()

    def _overlay(self) -> None:
        if self.sheet:
            # The database keeps years and options but not when a deal was signed. The site's posted sheet does.
            self.raw.setdefault("contracts_s4_posted", self.raw.get("contracts_s4") or [])
            self.raw.setdefault("transactions_posted", self.raw.get("transactions") or [])
            self.raw.update(contracts_s4=self.sheet["CONTRACTS4"], transactions=self.sheet["TX"],
                            free_agents=self.sheet["FREE_AGENTS"])
        self._fill_rosters()

    def _fill_rosters(self) -> None:
        """league.json has no rosters for Season 4. Without them /roster and /scout go blank at its first game."""
        season = (self.raw.get("seasons") or {}).get("4")
        sheets = self.raw.get("contracts_s4")
        if season is None or not sheets or (season.get("rosters") and not self.sheet):
            return
        captains = (self.sheet or {}).get("CAPT3") or season.get("captains") or self.season("3").get("captains") or {}
        season.update(captains=captains, rosters=rosters({"CONTRACTS4": sheets, "CAPT3": captains}))

    def maybe_refresh(self) -> None:
        if not self.raw or time.time() - self.loaded_at > self.refresh_seconds:
            self.load()

    # ---------- basics ----------
    @property
    def name(self) -> str:
        return self.raw.get("league", "League")

    @property
    def current(self) -> str:
        return str(self.raw.get("current_season", "1"))

    @property
    def recording(self) -> str:
        """Season new games are written to (games_s<recording_season>.json).

        league.json "recording_season" when the site publishes it, otherwise "current_season".
        Display (labels, standings, leaders, rosters, prompts) keeps using "current_season", which is
        the newest season with games; during an offseason the two differ.
        """
        v = self.raw.get("recording_season")
        return str(v) if v not in (None, "") else self.current

    def season(self, s: str | int | None = None) -> dict:
        # A current season the export doesn't list yet reads as an empty season instead of raising.
        return self.raw["seasons"].get(str(s or self.current)) or {}

    def seasons(self) -> list[str]:
        return sorted(self.raw["seasons"].keys(), key=int)

    def all_players(self) -> list[str]:
        names: set[str] = set()
        for s in self.raw["seasons"].values():
            names |= {p["player"] for p in s.get("players", []) + s.get("po_players", [])}
            for roster in s.get("rosters", {}).values():
                names |= set(roster)
        return sorted(names, key=str.lower)

    def resolve(self, query: str) -> str | None:
        """Match a gamertag, Discord nickname or close misspelling to a gamertag."""
        q = query.strip()
        names = self.all_players()
        lower = {n.lower(): n for n in names}
        if q.lower() in lower:
            return lower[q.lower()]
        aliases = {k.lower(): v for k, v in self.raw.get("aliases", {}).items()}
        if q.lower() in aliases:
            return aliases[q.lower()]
        starts = [n for n in names if n.lower().startswith(q.lower())]
        if len(starts) == 1:
            return starts[0]
        close = get_close_matches(q.lower(), list(lower), n=1, cutoff=0.6)
        return lower[close[0]] if close else None

    def qualify(self, s: str | int | None = None, playoffs: bool = False) -> int:
        q = self.raw.get("qualify_games", {})
        if playoffs:
            return q.get("playoffs", 2)
        return q.get("by_season", {}).get(str(s or self.current), q.get("regular", 5))

    # ---------- players ----------
    def player_line(self, name: str, s: str | None = None, playoffs: bool = False) -> dict | None:
        key = "po_players" if playoffs else "players"
        return next((p for p in self.season(s).get(key, []) if p["player"] == name), None)

    def rank(self, name: str, stat: str, s: str | None = None, playoffs: bool = False) -> tuple[int, int] | None:
        """League rank among qualified players, or None if the player doesn't qualify."""
        need = self.qualify(s, playoffs)
        pool = [p for p in self.season(s).get("po_players" if playoffs else "players", [])
                if p["gp"] >= need and p.get(stat) is not None]
        me = next((p for p in pool if p["player"] == name), None)
        if not me:
            return None
        low = STATS[stat][1]
        better = sum(1 for p in pool if (p[stat] < me[stat] if low else p[stat] > me[stat]))
        return better + 1, len(pool)

    def awards_for(self, name: str) -> list[str]:
        out = []
        for sk in self.seasons():
            for a in self.season(sk).get("awards", []):
                if name in a.get("players", []):
                    out.append(f"S{sk} {a['award']}")
        return out

    def draft_for(self, name: str) -> str | None:
        d = self.raw.get("draft", {})
        pick = d.get("picks", {}).get(name)
        if not pick:
            return None
        n, team = pick
        return f"S{d.get('season', '1')} pick {n} (round {(n - 1) // 6 + 1}) by {team}"

    @property
    def roster_season(self) -> str:
        """Whose rosters are the current ones: the season being recorded once its contract sheets are posted."""
        return self.recording if self.season(self.recording).get("rosters") else self.current

    def current_team(self, name: str) -> str | None:
        """Who a player is on now, by the newest contract sheet. Box scores say who they played for in a past season."""
        for team, roster in (self.season(self.roster_season).get("rosters") or {}).items():
            if name in roster:
                return team
        return None

    # ---------- teams across seasons ----------
    def _season_teams(self, s: str) -> set[str]:
        d = self.season(s)
        teams = {sd["team"] for g in d.get("games", []) for sd in g.get("sides", []) if sd.get("team")}
        teams |= {t["team"] for t in d.get("standings", []) if t.get("team")}
        return teams

    def _crews(self, s: str) -> dict:
        """season_meta.json sN.crews, if the site's league.json publishes it (per season or at the top level)."""
        for src in (self.season(s).get("crews"), (self.raw.get("crews") or {}).get(f"s{s}") if isinstance(self.raw.get("crews"), dict) else None,
                    (self.raw.get("season_meta") or {}).get(f"s{s}", {}).get("crews") if isinstance(self.raw.get("season_meta"), dict) else None):
            if isinstance(src, dict) and src:
                return src
        return {}

    def known_teams(self, s: str | None = None) -> set[str]:
        """Teams of a season. Before that season has games: its crews list from league.json if published,
        otherwise the previous season's teams."""
        s = str(s or self.current)
        teams = self._season_teams(s)
        if teams:
            return teams
        crews = self._crews(s)
        if crews:
            return set(crews)
        if s.isdigit():
            for prev in range(int(s) - 1, 0, -1):
                teams = self._season_teams(str(prev))
                if teams:
                    return teams
        return set()

    def reference_games(self, s: str | None = None) -> list[dict]:
        """Games used to tell which team a set of players belongs to. Before a season has games, the previous season's."""
        s = str(s or self.current)
        games = self.games(s)
        if games or not s.isdigit():
            return games
        for prev in range(int(s) - 1, 0, -1):
            if self.games(str(prev)):
                return self.games(str(prev))
        return []

    def crew_of(self, team: str, s: str | None = None) -> str:
        """Crew name for a team: from this season's games, else its crews list, else the previous season's games."""
        s = str(s or self.current)
        order = [s] + ([str(p) for p in range(int(s) - 1, 0, -1)] if s.isdigit() else [])
        for k in order:
            for g in reversed(self.games(k)):
                for x in g.get("sides", []):
                    if x.get("team") == team and x.get("name"):
                        return x["name"]
            c = self._crews(k).get(team)
            if c:
                return c
        return ""

    # ---------- league tables ----------
    def standings(self, s: str | None = None) -> list[dict]:
        """The table in the site's order (web/src/lib/standings.ts sortedStandings): the commissioner's seeds once
        they're set, win percentage while a season is being played, and the published order otherwise."""
        d = self.season(s)
        rows, seeds = list(d.get("standings") or []), d.get("seeds") or []
        if seeds:
            at = {t: i for i, t in enumerate(seeds)}
            rows.sort(key=lambda t: (at.get(t["team"], 99), -t["w"], t["l"]))
        elif str(s or self.current) == self.current:
            rows.sort(key=lambda t: (-(t["w"] / t["gp"] if t.get("gp") else 0), -t["w"], t.get("pa", 0) - t.get("pf", 0)))
        return rows

    def leaders(self, stat: str, s: str | None = None, playoffs: bool = False, n: int = 10) -> list[dict]:
        need = self.qualify(s, playoffs)
        pool = [p for p in self.season(s).get("po_players" if playoffs else "players", [])
                if p["gp"] >= need and p.get(stat) is not None]
        return sorted(pool, key=lambda p: p[stat], reverse=not STATS[stat][1])[:n]

    def games(self, s: str | None = None) -> list[dict]:
        return self.season(s).get("games", [])

    def find_game(self, label: str, s: str | None = None) -> dict | None:
        lab = label.strip().lower()
        return next((g for g in self.games(s) if g.get("label", "").lower() == lab), None)

    # ---------- career (all-time) ----------
    def career_qualify(self, playoffs: bool = False) -> int:
        """Career games minimum, same rule as the site's qualifyAll (records page, 'all seasons').

        Regular season: half the average team schedule, added up over every season, rounded up.
        Right now that is S1 9.2 + S2 10.57 + S3 7.75 = 27.5 team games, so 14+ games.
        Playoffs: 2+ playoff games.
        """
        if playoffs:
            return self.raw.get("qualify_games", {}).get("playoffs", 2)
        total = 0.0
        for s in self.seasons():
            games = [g for g in self.games(s) if not g.get("playoff")]
            teams = {sd["team"] for g in games for sd in g["sides"]}
            if teams:
                total += 2 * len(games) / len(teams)
        return max(1, math.ceil(total / 2 - 1e-9))

    def career_rows(self, playoffs: bool = False) -> list[dict]:
        """One row per player across every season, summed from the per-game box scores.

        Regular season only unless playoffs=True (same split as the single-season leaders).
        Graded-out lines count as games played with zero stats, as in the site's season averages.
        Hidden players are left out.
        """
        hidden = set(self.raw.get("hidden", {}))
        acc: dict[str, dict] = {}
        team_games: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
        seasons_of: dict[str, set[str]] = defaultdict(set)
        lg_gs: list[float] = []
        for s in self.seasons():
            all_games = self.games(s)
            reg = [g for g in all_games if not g.get("playoff")]
            base_games = list(reg)
            if s == "3":  # compute2.py: the S3 PIE+ slot baseline also uses S2 games before id 238
                base_games += [g for g in self.games("2") if g.get("id", 0) < 238]
            elif s.isdigit() and int(s) > 3:  # compute2.py: a new season borrows every earlier season's games
                base_games += [g for k in self.seasons() if k.isdigit() and int(k) < int(s) for g in self.games(k)]
            slotb = _slot_base(base_games)
            for g in all_games:
                if bool(g.get("playoff")) != playoffs or len(g.get("sides", [])) < 2:
                    continue
                tot = sum(_pie_ev(p) for sd in g["sides"] for p in sd["players"]) or 1
                for si, sd in enumerate(g["sides"]):
                    o = g["sides"][1 - si]
                    won = sd["pts"] > o["pts"]
                    for r, p in enumerate(sd["players"]):
                        n = p["p"]
                        a = acc.setdefault(n, defaultdict(float))
                        a["gp"] += 1
                        a["w"] += won
                        for k in ("pts", "reb", "ast", "stl", "blk", "to"):
                            a[k] += p.get(k, 0)
                        for k in ("fg", "tp", "ft"):
                            m, at = _shot(p.get(k))
                            a[k + "m"] += m
                            a[k + "a"] += at
                        gs = game_score(p)
                        if g.get("full", True):
                            a["gs"] += gs
                            a["gsn"] += 1
                            a["pie"] += 100 * _pie_ev(p) / tot
                            a["xpie"] += slotb[min(r, 4)]
                            lg_gs.append(gs)
                        team_games[n][s][sd["team"]] += 1
                        seasons_of[n].add(s)
        # MPM and DRtg+ depend on matchup rules the bot's data doesn't carry, so use the site's own
        # per-season components (msum/mn, dop/dx) from the season summaries and add them up.
        key = "po_players" if playoffs else "players"
        for s in self.seasons():
            for p in self.season(s).get(key, []):
                a = acc.get(p["player"])
                if a is None:
                    continue
                for k in ("msum", "mn", "dop", "dx", "dposs"):
                    if p.get(k) is not None:
                        a[k] += p[k]
        league_gs = sum(lg_gs) / len(lg_gs) if lg_gs else None
        rows = []
        for n, a in acc.items():
            if n in hidden:
                continue
            gp = a["gp"]
            pc = lambda m, at: round(100 * m / at, 1) if at else None
            avg = lambda k: round(a[k] / gp, 1)
            tsa = 2 * (a["fga"] + .44 * a["fta"])
            gsr = a["gs"] / a["gsn"] if a["gsn"] else None
            latest = max(team_games[n], key=int)
            team = max(team_games[n][latest], key=lambda t: team_games[n][latest][t])
            row = dict(
                player=n, team=team, gp=int(gp), w=int(a["w"]),
                seasons=sorted(seasons_of[n], key=int),
                pts=avg("pts"), reb=avg("reb"), ast=avg("ast"), stl=avg("stl"), blk=avg("blk"), to=avg("to"),
                fg=pc(a["fgm"], a["fga"]), tp=pc(a["tpm"], a["tpa"]), ft=pc(a["ftm"], a["fta"]),
                ts=round(100 * a["pts"] / tsa, 1) if tsa else None,
                gs=round(gsr, 1) if gsr is not None else None,
                gsp=round(100 * gsr / league_gs) if gsr is not None and league_gs else None,
                pie=round(a["pie"] / a["gsn"], 1) if a["gsn"] else None,
                piep=round(100 * a["pie"] / a["xpie"]) if a["xpie"] else None,
                mpm=round(a["msum"] / (a["mn"] + _MSHRINK), 1) if a["mn"] else None,
                drp=round(100 * a["dx"] / max(a["dop"], 1)) if a["dposs"] else None,
            )
            # Unrounded values, only used to order ties that round to the same displayed number.
            row["_raw"] = {k: row[k] for k in CAREER_STATS}
            for k in ("pts", "reb", "ast", "stl", "blk", "to"):
                row["_raw"][k] = a[k] / gp
            for k in ("fg", "tp", "ft"):
                row["_raw"][k] = 100 * a[k + "m"] / a[k + "a"] if a[k + "a"] else None
            row["_raw"]["ts"] = 100 * a["pts"] / tsa if tsa else None
            row["_raw"]["gs"] = gsr
            row["_raw"]["gsp"] = 100 * gsr / league_gs if gsr is not None and league_gs else None
            row["_raw"]["pie"] = a["pie"] / a["gsn"] if a["gsn"] else None
            row["_raw"]["piep"] = 100 * a["pie"] / a["xpie"] if a["xpie"] else None
            row["_raw"]["mpm"] = a["msum"] / (a["mn"] + _MSHRINK) if a["mn"] else None
            row["_raw"]["drp"] = 100 * a["dx"] / max(a["dop"], 1) if a["dposs"] else None
            rows.append(row)
        return rows

    def career_leaders(self, stat: str, playoffs: bool = False, n: int = 10, lowest: bool | None = None) -> list[dict]:
        need = self.career_qualify(playoffs)
        pool = [r for r in self.career_rows(playoffs) if r["gp"] >= need and r.get(stat) is not None]
        low = stat in ("to", "mpm") if lowest is None else bool(lowest)
        def raw(r):
            v = r.get("_raw", {}).get(stat)
            return r[stat] if v is None else v
        pool.sort(key=lambda r: r["player"].lower())
        pool.sort(key=raw, reverse=not low)
        return pool[:n]


# ---------- career (all-time) leaders ----------
# Every season in league.json carries its per-game box scores, so career numbers are summed game by game
# across S1, S2, S3, ... (games-weighted), the same way the site's compute2.py builds season averages.

ALL_SEASONS = {"all", "career", "alltime", "all time", "all seasons"}
CAREER_STATS = ("pts", "reb", "ast", "stl", "blk", "to", "fg", "tp", "ft", "ts", "gs", "gsp", "pie", "piep", "mpm", "drp")
_MSHRINK = 3  # compute2.py MSHRINK


def is_all_seasons(s: str | None) -> bool:
    t = re.sub(r"[\s_\-]+", " ", (s or "").strip().lower())
    t = re.sub(r"\bseasons?\b", " ", t).strip()
    return re.sub(r"\s+", " ", t) in ALL_SEASONS


def _shot(x) -> tuple[int, int]:
    """'m/a' -> (made, attempted). Like compute2._sp: '?' means unknown, and an unknown attempt counts as the makes."""
    try:
        a, b = str(x).split("/")
        a = int(a) if a != "?" else 0
        b = int(b) if b != "?" else a
        return a, b
    except Exception:
        return 0, 0


def _pie_ev(p: dict) -> float:
    fm, fa = _shot(p.get("fg"))
    tm, ta = _shot(p.get("ft"))
    return (p.get("pts", 0) + fm + tm - fa - ta + .75 * p.get("reb", 0) + p.get("ast", 0) + p.get("stl", 0)
            + .5 * p.get("blk", 0) - p.get("to", 0))


def _slot_base(games: list[dict]) -> list[float]:
    b = [[0.0, 0] for _ in range(5)]
    for g in games:
        if not g.get("full", True):
            continue
        tot = sum(_pie_ev(p) for sd in g["sides"] for p in sd["players"]) or 1
        for sd in g["sides"]:
            for i, p in enumerate(sd["players"][:5]):
                if p.get("note") == "Graded out":
                    continue
                b[i][0] += 100 * _pie_ev(p) / tot
                b[i][1] += 1
    return [x[0] / x[1] if x[1] else 10.0 for x in b]
