"""League data: loads league.json (from a URL or the local file) and answers stat questions.

Everything here is pure Python with no Discord dependency, so it can be unit tested.
"""
from __future__ import annotations

import json
import time
from difflib import get_close_matches
from pathlib import Path

import httpx

LOCAL_FILE = Path(__file__).resolve().parent.parent / "data" / "league.json"

# Stat keys in league.json -> display labels. "low" means lower is better.
STATS = {
    "pts": ("Points", False), "reb": ("Rebounds", False), "ast": ("Assists", False),
    "stl": ("Steals", False), "blk": ("Blocks", False), "to": ("Turnovers", True),
    "fg": ("FG%", False), "tp": ("3P%", False), "ft": ("FT%", False),
    "opp": ("Opponent PPG", True), "net": ("Net", False),
}


class League:
    def __init__(self, url: str | None = None, refresh_seconds: int = 600):
        self.url = url
        self.refresh_seconds = refresh_seconds
        self.raw: dict = {}
        self.loaded_at = 0.0
        self.source = ""

    # ---------- loading ----------
    def load(self) -> None:
        """Load from the URL if set, else the bundled file. Keeps old data if a refresh fails."""
        if self.url:
            try:
                r = httpx.get(self.url, timeout=10, follow_redirects=True)
                r.raise_for_status()
                self.raw = r.json()
                self.source = self.url
                self.loaded_at = time.time()
                return
            except Exception:
                if self.raw:
                    return
        self.raw = json.loads(LOCAL_FILE.read_text())
        self.source = str(LOCAL_FILE)
        self.loaded_at = time.time()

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

    def season(self, s: str | int | None = None) -> dict:
        return self.raw["seasons"][str(s or self.current)]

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

    def current_team(self, name: str) -> str | None:
        for team, roster in self.season().get("rosters", {}).items():
            if name in roster:
                return team
        return None

    # ---------- league tables ----------
    def standings(self, s: str | None = None) -> list[dict]:
        return self.season(s).get("standings", [])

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
