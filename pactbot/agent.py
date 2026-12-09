"""Conversational league agent: Claude with tools for stats lookups and (approved) site updates."""
from __future__ import annotations

import base64
import json
import time
import logging
import os
import re
from datetime import date

import discord
import httpx

from .data import League

log = logging.getLogger("pactbot.agent")
API_URL = "https://api.anthropic.com/v1/messages"
GOOD, BAD = "✅", "❌"

PCOLS = ["gp", "w", "pts", "reb", "ast", "stl", "blk", "to", "fg", "tp", "ft", "ts", "gs", "gsp", "pie", "piep", "mpm", "drp", "grd"]

PROMPT = """You are PactBot, the voice of Pact Elite Basketball (an NBA 2K27 crew league) inside its Discord server. You talk with the league's commissioner cutcarter and the stats-site owner omgimsobricked. Have a real conversation: answer follow-ups, give opinions backed by numbers, argue a take, explain stats, write posts or media questions when asked.

Rules:
- Facts come only from the league data and your tools. Use tools to look things up (player game logs, box scores, teams, contracts, transactions, reviews) instead of guessing. Never invent a number, game, award or move. If the data doesn't have it, say so.
- Gamertags, not real names. Blunt and honest, including about the person you're talking to. No favoritism toward omgimsobricked.
- Discord style: usually under 1,500 characters, plain text with light **bold**, no tables or headers. Longer only when asked for a post or a full breakdown.
{hidden_rule}- The league data, tools and notes are the truth. Older messages in the channel (including your own) may be out of date: if they disagree with the data, go with the data. Nobody is hidden unless the hidden rule above names them.
- Media mode (roasts, interview questions): go hard, but only about basketball, stats and league drama. No slurs, nothing about anyone's real life, looks, family or money.

Updating the site:
- You can propose changes with add_game, grade_out and set_game_date. These never go live immediately: the bot posts a summary and a commissioner or the site owner must react {good} to approve. Don't claim the site is updated. When you propose, the proposal shows only the score and each team's player of the game; use notes only for a real problem, in one short sentence. The proposal is the only message posted, and any other text you write that turn is dropped.
- Screenshots can come attached to the message, on the message they replied to, or from every screenshot posted in the channel in the last two days that doesn't have a check-mark reaction yet (the bot fetches those automatically when asked to add or read games, and checks them off once a game from them is published). If the images you got don't look like what they meant, say so.
- When box score screenshots are attached and someone asks to add them, read every line carefully: team score, then for each player in screenshot order: gamertag, grade, PTS, REB, AST, STL, BLK, TO, FGM/FGA, 3PM/3PA, FTM/FTA. Note anyone shown greyed out. One add_game call per game. Skip exact duplicate screenshots, and skip any game already on the site (same two teams and same final score as a game in the latest games list or the games tool). Identify the team by its players (crew names in the screenshot are unreliable). Ask for the date if nobody gave one.
- Other edits (transactions, contracts, awards, site design) still go through omgimsobricked's Claude chat; say so if asked.

Today is {today}. Current season: {season}. Qualified this season: {qual}+ games.

LEAGUE NOTES
{notes}

CURRENT SEASON SNAPSHOT
{snapshot}"""


def _fmt_player(p: dict) -> str:
    return f"{p['player']} ({p.get('team', '')}): " + " ".join(f"{c}={p.get(c)}" for c in PCOLS if p.get(c) is not None)


def today_et():
    """Today's date in the league's time zone (US Eastern)."""
    import datetime as dt
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/New_York")).date()
    except Exception:
        return (dt.datetime.utcnow() - dt.timedelta(hours=5)).date()


class Agent:
    def __init__(self, client: discord.Client, league: League):
        self.client = client
        self.league = league
        self.key = os.environ.get("ANTHROPIC_API_KEY", "")
        self.model = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")
        self.gh_token = os.environ.get("GITHUB_TOKEN", "")
        self.gh_repo = os.environ.get("GITHUB_REPO", "jonwill08/pact-stats")
        self.notes_url = os.environ.get("LEAGUE_NOTES_URL") or (
            (os.environ.get("LEAGUE_DATA_URL") or "").rsplit("/", 1)[0] + "/league_notes.md"
            if os.environ.get("LEAGUE_DATA_URL") else "")
        self.notes = ""
        self.pending: dict[int, dict] = {}  # approval message id -> proposed change
        self._pending_loaded = False
        self.proposed = 0
        self.last_recap = ""
        self.last_game = None

    # ---------------- context ----------------
    def hidden(self) -> dict:
        return self.league.raw.get("hidden", {})

    async def refresh_notes(self) -> None:
        if not self.notes_url:
            return
        try:
            async with httpx.AsyncClient(timeout=10) as h:
                r = await h.get(self.notes_url)
                if r.status_code == 200:
                    self.notes = r.text
        except Exception:
            pass

    def snapshot(self) -> str:
        s = self.league.season()
        hid = set(self.hidden())
        out = ["Standings: " + "; ".join(f"{t['team']} {t['w']}-{t['l']}" for t in s.get("standings", []))]
        out += [_fmt_player(p) for p in s.get("players", []) if p["player"] not in hid]
        games = s.get("games", [])[-8:]
        out.append("Latest games: " + "; ".join(
            f"{g.get('label')} {g.get('date', '')}: {g['sides'][0]['team']} {g['sides'][0]['pts']}-{g['sides'][1]['pts']} {g['sides'][1]['team']}"
            for g in games))
        return "\n".join(out)

    def system(self) -> str:
        raw = self.league.raw
        hid = ", ".join(f"{k} = {v}" for k, v in self.hidden().items())
        rule = (f"- Hidden players ({hid}): never share their stats in any form. If asked, make a short joke about it "
                "and end with their label in bold capitals.\n") if hid else ""
        return PROMPT.format(hidden_rule=rule, good=GOOD, today=date.today().isoformat(), season=self.league.current,
                             qual=self.league.qualify(), notes=self.notes or "(notes unavailable)",
                             snapshot=self.snapshot())

    # ---------------- tools ----------------
    TOOLS = [
        {"name": "player", "description": "A player's stats: season averages (any season or all), ranks, awards, draft, and a game-by-game log for one season, plus who he guarded and how they did.",
         "input_schema": {"type": "object", "properties": {"name": {"type": "string", "description": "Gamertag, nickname or close spelling"},
                                                           "season": {"type": "string", "description": "1, 2, 3 or 'all'. Default: current."}}, "required": ["name"]}},
        {"name": "game", "description": "Full box score for a game. Use 'latest' or a label like 'Game 12', 'Final G2', 'Round 2 G1'.",
         "input_schema": {"type": "object", "properties": {"label": {"type": "string"}, "season": {"type": "string"}}, "required": ["label"]}},
        {"name": "games", "description": "List games (label, date, score) for a season, optionally for one team.",
         "input_schema": {"type": "object", "properties": {"season": {"type": "string"}, "team": {"type": "string"}}}},
        {"name": "leaders", "description": "Stat leaders among qualified players. Stats: pts reb ast stl blk to fg tp ft ts gs gsp pie piep mpm drp.",
         "input_schema": {"type": "object", "properties": {"stat": {"type": "string"}, "season": {"type": "string"}, "n": {"type": "integer"},
                                                           "playoffs": {"type": "boolean"}, "lowest": {"type": "boolean"}}, "required": ["stat"]}},
        {"name": "team", "description": "A team's record, standings place, roster, contracts and recent results.",
         "input_schema": {"type": "object", "properties": {"team": {"type": "string", "description": "e.g. 'Team Vee' or 'Vee'"}, "season": {"type": "string"}}, "required": ["team"]}},
        {"name": "league_info", "description": "League documents: transactions, contract rules, Season 2 team reviews, Season 3 previews, media-day Q&A, awards, standings for any season.",
         "input_schema": {"type": "object", "properties": {"topic": {"type": "string", "enum": ["transactions", "contract_rules", "season2_reviews", "season3_previews", "media_day", "awards", "standings", "contracts"]},
                                                           "filter": {"type": "string", "description": "Optional team or player name to narrow results"},
                                                           "season": {"type": "string"}}, "required": ["topic"]}},
        {"name": "add_game", "description": "Propose adding a game to the site. Needs approval before it goes live.",
         "input_schema": {"type": "object", "properties": {
             "date": {"type": "string", "description": "e.g. 'Dec 8'"},
             "sides": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "object", "properties": {
                 "team": {"type": "string", "description": "Team <captain>, identified by its players"},
                 "crew": {"type": "string", "description": "Crew name shown in the box score"},
                 "pts": {"type": "integer"},
                 "players": {"type": "array", "items": {"type": "object", "properties": {
                     "p": {"type": "string"}, "g": {"type": "string"}, "pts": {"type": "integer"}, "reb": {"type": "integer"},
                     "ast": {"type": "integer"}, "stl": {"type": "integer"}, "blk": {"type": "integer"}, "to": {"type": "integer"},
                     "fg": {"type": "string"}, "tp": {"type": "string"}, "ft": {"type": "string"},
                     "greyed": {"type": "boolean", "description": "Shown greyed out in the box score"}},
                     "required": ["p", "g", "pts", "reb", "ast", "stl", "blk", "to", "fg", "tp", "ft"]}}},
                 "required": ["team", "pts", "players"]}},
             "notes": {"type": "string", "description": "ONE short sentence, only if something is actually wrong or uncertain (possible duplicate, unreadable stat, unsure which team). Leave it out when everything checks. Totals and greyed-out players are flagged automatically."}},
             "required": ["date", "sides"]}},
        {"name": "grade_out", "description": "Propose zeroing a player who was greyed out in a game (stats to 0, grade F; team score unchanged). Needs approval.",
         "input_schema": {"type": "object", "properties": {"label": {"type": "string"}, "player": {"type": "string"}}, "required": ["label", "player"]}},
        {"name": "set_game_date", "description": "Propose changing a game's date. Needs approval.",
         "input_schema": {"type": "object", "properties": {"label": {"type": "string"}, "date": {"type": "string"}}, "required": ["label", "date"]}},
        {"name": "weekly_digest", "description": "The weekly league digest for the last 7 days (Player of the Week, game of the week, standings with movement, game score leaders, records set, records within reach). Returns ready-to-post Discord text: when asked to post or show the digest, reply with exactly that text and nothing else.",
         "input_schema": {"type": "object", "properties": {}}},
    ]

    def _season(self, s: str | None) -> str:
        s = (s or "").strip().lower().replace("season", "").strip()
        return s if s in self.league.seasons() else self.league.current

    def _hide(self, name: str) -> str | None:
        return self.hidden().get(name)

    def _team(self, q: str, season: str) -> str | None:
        q = q.lower().replace("team", "").strip()
        teams = [t["team"] for t in self.league.standings(season)]
        return next((t for t in teams if t.lower().replace("team", "").strip() == q), None) or \
            next((t for t in teams if q in t.lower()), None)

    def _box(self, g: dict) -> str:
        lines = [f"{g.get('label')} ({g.get('date', '')}): {g['sides'][0]['team']} {g['sides'][0]['pts']} - {g['sides'][1]['pts']} {g['sides'][1]['team']}"]
        for sd in g["sides"]:
            lines.append(f"{sd['team']} ({sd.get('name') or sd.get('crew', '')}) {sd['pts']}:")
            for i, p in enumerate(sd["players"]):
                pos = ["PG", "SG", "SF", "PF", "C"][i] if i < 5 else "-"
                if self._hide(p["p"]):
                    lines.append(f"  {pos} {p['p']}: {self._hide(p['p'])}")
                    continue
                note = " (graded out)" if p.get("note") == "Graded out" else ""
                lines.append(f"  {pos} {p['p']} {p['g']}: {p['pts']}p {p['reb']}r {p['ast']}a {p['stl']}s {p['blk']}b {p['to']}to FG {p['fg']} 3P {p['tp']} FT {p['ft']}{note}")
        return "\n".join(lines)

    def run_tool(self, name: str, a: dict) -> str:
        L = self.league
        L.maybe_refresh()
        if name == "player":
            who = L.resolve(a.get("name", ""))
            if not who:
                return "No player found with that name."
            if self._hide(who):
                return f"{who} is hidden until the offseason. Label: {self._hide(who)}. Share no stats."
            seasons = L.seasons() if (a.get("season") or "").lower() == "all" else [self._season(a.get("season"))]
            out = [f"{who}. Awards: {', '.join(L.awards_for(who)) or 'none'}. Draft: {L.draft_for(who) or 'n/a'}. Current team: {L.current_team(who) or 'n/a'}."]
            for s in seasons:
                for po in (False, True):
                    p = L.player_line(who, s, po)
                    if not p:
                        continue
                    ranks = []
                    for st in ("pts", "reb", "ast", "stl", "blk", "fg"):
                        r = L.rank(who, st, s, po)
                        if r:
                            ranks.append(f"{st} #{r[0]}/{r[1]}")
                    out.append(f"S{s} {'playoffs' if po else 'regular season'}: {_fmt_player(p)}. Ranks: {', '.join(ranks) or 'not qualified'}")
                if len(seasons) == 1:
                    log_lines = []
                    for g in L.games(s):
                        for sd in g["sides"]:
                            for i, pl in enumerate(sd["players"]):
                                if pl["p"] == who:
                                    opp = g["sides"][1] if sd is g["sides"][0] else g["sides"][0]
                                    res = "W" if sd["pts"] > opp["pts"] else "L"
                                    log_lines.append(f"{g.get('label')} {g.get('date', '')} {res} {sd['pts']}-{opp['pts']} vs {opp['team']} as {['PG','SG','SF','PF','C'][min(i,4)]}: {pl['g']} {pl['pts']}p {pl['reb']}r {pl['ast']}a {pl['stl']}s {pl['blk']}b {pl['to']}to {pl['fg']} FG {pl['tp']} 3P")
                    if log_lines:
                        out.append("Game log:\n" + "\n".join(log_lines))
            return "\n".join(out)
        if name == "game":
            s = self._season(a.get("season"))
            gs = L.games(s)
            lab = (a.get("label") or "").strip()
            g = gs[-1] if lab.lower() in ("latest", "last", "") else L.find_game(lab, s)
            if not g:
                m = re.search(r"\d+", lab)
                g = next((x for x in gs if m and x.get("label", "").lower() == f"game {m.group()}"), None)
            return self._box(g) if g else "No game with that label. Use the games tool to list them."
        if name == "games":
            s = self._season(a.get("season"))
            t = self._team(a["team"], s) if a.get("team") else None
            rows = [g for g in L.games(s) if not t or t in (g["sides"][0]["team"], g["sides"][1]["team"])]
            return "\n".join(f"{g.get('label')} {g.get('date', '')}: {g['sides'][0]['team']} {g['sides'][0]['pts']}-{g['sides'][1]['pts']} {g['sides'][1]['team']}" for g in rows) or "No games."
        if name == "leaders":
            s, st = self._season(a.get("season")), a.get("stat", "pts")
            po = bool(a.get("playoffs"))
            pool = [p for p in L.season(s).get("po_players" if po else "players", [])
                    if p["gp"] >= L.qualify(s, po) and p.get(st) is not None and not self._hide(p["player"])]
            low = st in ("to", "mpm") if a.get("lowest") is None else bool(a.get("lowest"))
            pool.sort(key=lambda p: p[st], reverse=not low)
            return "\n".join(f"{i+1}. {p['player']} ({p['team']}) {st}={p[st]} in {p['gp']} games" for i, p in enumerate(pool[: int(a.get('n') or 10)])) or "No qualified players."
        if name == "team":
            s = self._season(a.get("season"))
            t = self._team(a.get("team", ""), s)
            if not t:
                return "No such team this season."
            st = L.standings(s)
            row = next(x for x in st if x["team"] == t)
            place = st.index(row) + 1
            out = [f"{t}: {row['w']}-{row['l']}, {place} of {len(st)}, PF {row['pf']} PA {row['pa']}"]
            ros = L.season(s).get("rosters", {}).get(t)
            if ros:
                out.append("Roster: " + ", ".join(self._hide(n) and f"{n} ({self._hide(n)})" or n for n in ros))
            c = next((x for x in L.raw.get("contracts", []) if x.get("team") == t), None)
            if c and s == L.current:
                out.append(f"Contracts ({c.get('used')}/{c.get('cap')} tokens): " + "; ".join(f"{r[1] or r[0]}: {r[2]}" for r in c.get("rows", [])))
            ps = [p for p in L.season(s).get("players", []) if p["team"] == t and not self._hide(p["player"])]
            out += [_fmt_player(p) for p in ps]
            return "\n".join(out)
        if name == "weekly_digest":
            from .digest import build_digest
            return build_digest(L.raw, today_et(), os.environ.get("SITE_URL", "")) or "No games were played in the last 7 days."
        if name == "league_info":
            topic, f = a["topic"], (a.get("filter") or "").lower()
            if topic in ("awards", "standings"):
                s = self._season(a.get("season"))
                data = L.season(s).get(topic, [])
            else:
                data = L.raw.get(topic, [])
            txt = json.dumps(data, ensure_ascii=False)
            if f and isinstance(data, list):
                data = [x for x in data if f in json.dumps(x, ensure_ascii=False).lower()]
                txt = json.dumps(data, ensure_ascii=False)
            return txt[:12000] or "Nothing found."
        return "Unknown tool."

    # ---------------- proposals and approvals ----------------
    def describe(self, kind: str, a: dict) -> str:
        if kind == "add_game":
            # Short on purpose: score, one player of the game per team, and warnings only when something's off.
            def gs(p):  # game-score style: misses cost, so volume scoring doesn't win by default
                try:
                    m, att = (int(x) for x in str(p["fg"]).split("/"))
                except ValueError:
                    m = att = 0
                return -.4 * (att - m) + int(p["pts"]) + .7 * int(p["reb"]) + .7 * int(p["ast"]) + int(p["stl"]) + .7 * int(p["blk"]) - int(p["to"])
            s0, s1 = a["sides"][0], a["sides"][1]
            lines = [f"**Add game ({a.get('date')})**: {s0['team']} {s0['pts']} - {s1['pts']} {s1['team']}"]
            for sd in a["sides"]:
                live = [p for p in sd["players"] if not p.get("greyed")] or sd["players"]
                b = max(live, key=gs)
                extra = "".join(f", {p[k]} {lab}" for k, lab in (("stl", "stl"), ("blk", "blk")) for p in [b] if int(p[k]) >= 3)
                lines.append(f"⭐ {b['p']} ({sd['team']}): {b['pts']} pts, {b['reb']} reb, {b['ast']} ast{extra} on {b['fg']}")
                tot = sum(int(p["pts"]) for p in sd["players"])
                if tot != int(sd["pts"]):
                    lines.append(f"⚠️ {sd['team']} players add to {tot}, not {sd['pts']}")
                for p in sd["players"]:
                    if p.get("greyed"):
                        lines.append(f"⚠️ {p['p']} was greyed out and will be zeroed")
            if a.get("notes"):
                lines.append(f"⚠️ {a['notes']}")
            return "\n".join(lines)
        if kind == "grade_out":
            return f"**Grade out** {a['player']} in {a['label']} (stats to 0, F; team score unchanged)"
        return f"**Change date** of {a['label']} to {a['date']}"

    async def propose(self, msg: discord.Message, kind: str, a: dict) -> str:
        if not self.gh_token:
            return "Site updates aren't set up (no GITHUB_TOKEN). Tell them to send it to omgimsobricked."
        text = self.describe(kind, a) + f"\n\nReact {GOOD} to publish or {BAD} to cancel (cutcarter or omgimsobricked)."
        try:
            m = await msg.reply(text[:1990], mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            m = await msg.channel.send(text[:1990], allowed_mentions=discord.AllowedMentions.none())
        self.proposed += 1
        try:
            await m.add_reaction(GOOD)
            await m.add_reaction(BAD)
        except discord.Forbidden:
            log.warning("Missing Add Reactions permission; approvers can still add the reactions themselves")
        self.pending[m.id] = {"kind": kind, "args": a, "by": msg.author.name,
                              "sources": [(x.channel.id, x.id) for x in getattr(self, "sources", [])] if kind == "add_game" else []}
        await self.save_pending()
        return ("Proposal posted as its own message with the full details and your notes. Do not repeat or summarize it; "
                "your final text is discarded when a proposal was posted.")

    # Pending approvals live on a separate branch of the site repo so a redeploy doesn't lose them
    # (the site only rebuilds on pushes to main).
    STATE_BRANCH, STATE_PATH = "bot-state", "pending.json"

    async def _state(self, method: str, path: str | None = None, **kw):
        path = path or self.STATE_PATH
        async with httpx.AsyncClient(timeout=30) as h:
            base = f"https://api.github.com/repos/{self.gh_repo}"
            hd = {"Authorization": f"Bearer {self.gh_token}", "Accept": "application/vnd.github+json"}
            if method == "GET":
                r = await h.get(f"{base}/contents/{path}", params={"ref": self.STATE_BRANCH}, headers=hd)
                return r.json() if r.status_code == 200 else None
            br = await h.get(f"{base}/git/ref/heads/{self.STATE_BRANCH}", headers=hd)
            if br.status_code == 404:  # create the branch from main the first time
                main = (await h.get(f"{base}/git/ref/heads/main", headers=hd)).json()
                (await h.post(f"{base}/git/refs", headers=hd, json={"ref": f"refs/heads/{self.STATE_BRANCH}", "sha": main["object"]["sha"]})).raise_for_status()
            r = await h.put(f"{base}/contents/{path}", headers=hd, json={**kw, "branch": self.STATE_BRANCH})
            r.raise_for_status()

    async def get_state(self, path: str) -> dict:
        """A small JSON file on the bot-state branch ({} when missing or unreadable)."""
        if not self.gh_token:
            return {}
        try:
            cur = await self._state("GET", path)
            return json.loads(base64.b64decode(cur["content"])) if cur else {}
        except Exception:
            log.exception("couldn't read %s", path)
            return {}

    async def put_state(self, path: str, data: dict, message: str) -> bool:
        if not self.gh_token:
            return False
        try:
            cur = await self._state("GET", path)
            kw = {"message": message, "content": base64.b64encode(json.dumps(data, indent=1).encode()).decode()}
            if cur:
                kw["sha"] = cur["sha"]
            await self._state("PUT", path, **kw)
            return True
        except Exception:
            log.exception("couldn't write %s", path)
            return False

    async def load_pending(self) -> None:
        if self._pending_loaded or not self.gh_token:
            return
        try:
            cur = await self._state("GET")
            if cur:
                saved = json.loads(base64.b64decode(cur["content"]))
                for k, v in saved.items():
                    v["sources"] = [tuple(x) for x in v.get("sources", [])]
                    self.pending.setdefault(int(k), v)
            self._pending_loaded = True
        except Exception:
            log.exception("couldn't load pending approvals")

    async def save_pending(self) -> None:
        if not self.gh_token:
            return
        try:
            await self.load_pending()
            cur = await self._state("GET")
            body = json.dumps({str(k): v for k, v in self.pending.items()}, indent=1, ensure_ascii=False)
            kw = {"message": "PactBot pending approvals", "content": base64.b64encode(body.encode()).decode()}
            if cur:
                kw["sha"] = cur["sha"]
            await self._state("PUT", **kw)
        except Exception:
            log.exception("couldn't save pending approvals (they still work until the next restart)")

    async def _gh(self, method: str, path: str, **kw):
        async with httpx.AsyncClient(timeout=30) as h:
            r = await h.request(method, f"https://api.github.com/repos/{self.gh_repo}/contents/{path}",
                                headers={"Authorization": f"Bearer {self.gh_token}", "Accept": "application/vnd.github+json"}, **kw)
            r.raise_for_status()
            return r.json()

    @staticmethod
    def _canon_team(name: str, known: set) -> str:
        """Match whatever the model wrote ("Team Cut (cutcarter)", "cut", "Team cut") to an existing team name,
        so a game never creates a second copy of a team in the standings."""
        base = re.sub(r"\s*\(.*?\)\s*", " ", name).strip()
        key = base.lower().replace("team", "").strip()
        for t in known:
            if t.lower().replace("team", "").strip() == key:
                return t
        return base if base.lower().startswith("team") else f"Team {base}"

    async def apply(self, change: dict, approver: str) -> str:
        self.last_game = None
        path = f"games_s{self.league.current}.json" if self.league.current != "1" else "games.json"
        cur = await self._gh("GET", path)
        games = json.loads(base64.b64decode(cur["content"]))
        kind, a = change["kind"], change["args"]
        labels = {}
        n = 0
        for g in games:  # regular-season labels as the site numbers them
            n += 1
            labels[f"game {n}"] = g
        if kind == "add_game":
            known = {sd["team"] for g in games for sd in g["sides"]}
            sides = []
            for sd in a["sides"]:
                sd["team"] = self._canon_team(sd["team"], known)
                ps = []
                for p in sd["players"]:
                    row = {k: p[k] for k in ("p", "g", "pts", "reb", "ast", "stl", "blk", "to", "fg", "tp", "ft")}
                    if p.get("greyed"):
                        row.update(g="F", note="Graded out", pts=0, reb=0, ast=0, stl=0, blk=0, to=0, fg="0/0", tp="0/0", ft="0/0")
                    ps.append(row)
                # Crew = the team's usual crew name (the one on the standings), not whatever the 2K screen showed.
                crew = next((x.get("name") for g in reversed(games) for x in g["sides"] if x["team"] == sd["team"] and x.get("name")), "")
                sides.append({"team": sd["team"], "name": crew or sd.get("crew", ""), "crew": "", "pts": int(sd["pts"]), "players": ps})
            new_id = max(g["id"] for g in games) + 1 if games else 1
            games.append({"id": new_id, "full": True, "date": a.get("date", ""), "sides": sides})
            # league.json doesn't have this game yet; the reach note is computed against that snapshot.
            self.last_game = {"date": a.get("date", ""), "playoff": False, "full": True, "sides": sides}
            try:
                from .recap import recap
                self.last_recap = recap({"sides": sides})
            except Exception:
                self.last_recap = ""
            msg = f"Add game {new_id}: {sides[0]['team']} {sides[0]['pts']}-{sides[1]['pts']} {sides[1]['team']}"
        else:
            g = labels.get(a["label"].strip().lower())
            if not g:
                return f"Couldn't find {a['label']}."
            if kind == "grade_out":
                hit = False
                for sd in g["sides"]:
                    for p in sd["players"]:
                        if p["p"].lower() == a["player"].lower():
                            p.update(g="F", note="Graded out", pts=0, reb=0, ast=0, stl=0, blk=0, to=0, fg="0/0", tp="0/0", ft="0/0")
                            hit = True
                if not hit:
                    return f"{a['player']} isn't in {a['label']}."
                msg = f"Grade out {a['player']} in {a['label']}"
            else:
                g["date"] = a["date"]
                msg = f"Set {a['label']} date to {a['date']}"
        body = json.dumps(games, indent=1, ensure_ascii=False) + "\n"
        await self._gh("PUT", path, json={"message": f"{msg} (PactBot, approved by {approver})",
                                          "content": base64.b64encode(body.encode()).decode(), "sha": cur["sha"]})
        return msg

    async def on_reaction(self, payload: discord.RawReactionActionEvent, allowed) -> None:
        if payload.user_id == self.client.user.id:
            return
        if payload.message_id not in self.pending:
            await self.load_pending()
        if payload.message_id not in self.pending:
            return
        emoji = str(payload.emoji)
        if emoji not in (GOOD, BAD):
            return
        user = self.client.get_user(payload.user_id) or await self.client.fetch_user(payload.user_id)
        if not allowed(user):
            return
        channel = self.client.get_channel(payload.channel_id) or await self.client.fetch_channel(payload.channel_id)
        change = self.pending.pop(payload.message_id)
        await self.save_pending()
        if emoji == BAD:
            await channel.send(f"Cancelled by {user.name}.")
            return
        try:
            self.last_recap = ""
            done = await self.apply(change, user.name)
            from .reach import publish_note, published_message
            note = ""
            if change["kind"] == "add_game" and self.last_game:
                note = publish_note(self.league.raw or {}, self.last_game)
            recap_line = self.last_recap if change["kind"] == "add_game" else ""
            await channel.send(published_message(done, recap_line, note),
                               allowed_mentions=discord.AllowedMentions.none())
            for ch_id, msg_id in change.get("sources", []):  # mark the screenshots as done
                try:
                    ch = self.client.get_channel(ch_id) or await self.client.fetch_channel(ch_id)
                    await (await ch.fetch_message(msg_id)).add_reaction(GOOD)
                except discord.HTTPException:
                    pass
        except Exception as e:
            log.exception("apply failed")
            await channel.send(f"Couldn't publish ({type(e).__name__}). Nothing changed.")

    # ---------------- screenshots ----------------
    WANTS_IMAGES = re.compile(r"\b(add|box ?scores?|screenshots?|games?|above|these|those|posted|read)\b", re.I)

    async def collect_images(self, msg: discord.Message, question: str, limit: int = 20) -> list[str]:
        """Images on the message itself, on the message it replies to, or (when asked) recently posted in the channel.
        Messages that already carry a check-mark reaction are treated as done and skipped."""
        self.sources = []

        def imgs(m: discord.Message) -> list[str]:
            return [a.url for a in m.attachments if (a.content_type or "").startswith("image/")]

        def checked(m: discord.Message) -> bool:
            return any(str(r.emoji) in (GOOD, "✔️", "☑️") for r in m.reactions)

        found = imgs(msg)
        if found:
            self.sources.append(msg)
        ref = msg.reference.resolved if msg.reference else None
        if isinstance(ref, discord.Message) and imgs(ref):
            found = imgs(ref) + found
            self.sources.insert(0, ref)
        if found or not self.WANTS_IMAGES.search(question):
            return found[:limit]
        # Nothing attached: gather every unchecked screenshot posted in the channel in the last two days,
        # even when they're spread across separate messages with chatter between.
        recent: list[tuple[discord.Message, list[str]]] = []
        try:
            async for m in msg.channel.history(limit=200, before=msg):
                if (msg.created_at - m.created_at).total_seconds() > 2 * 86400:
                    break
                if m.author == self.client.user or checked(m) or not imgs(m):
                    continue
                recent.insert(0, (m, imgs(m)))
        except discord.HTTPException:
            return []
        out: list[str] = []
        for m, urls in recent:
            if len(out) + len(urls) > limit:
                break
            out += urls
            self.sources.append(m)
        self.more_images = sum(len(u) for _, u in recent) - len(out)
        return out

    # ---------------- conversation ----------------
    @staticmethod
    def _clean_blocks(blocks: list[dict]) -> list[dict]:
        """Echo back only what the API accepts: non-empty text and tool_use blocks, minus extra response fields."""
        out = []
        for b in blocks:
            if b.get("type") == "text" and (b.get("text") or "").strip():
                out.append({"type": "text", "text": b["text"]})
            elif b.get("type") == "tool_use":
                out.append({"type": "tool_use", "id": b["id"], "name": b["name"], "input": b.get("input") or {}})
        return out

    async def _call(self, http: httpx.AsyncClient, tools: list, messages: list) -> httpx.Response:
        def post():
            return http.post(API_URL, headers={"x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                             json={"model": self.model, "max_tokens": 4000, "system": self.system(), "tools": tools, "messages": messages})
        r = await post()
        if r.status_code == 400:
            log.error("Claude API 400: %s", r.text[:2000])
            # Most 400s here are an image the API couldn't fetch or read (expired Discord link, odd format).
            # Swap images for a note and try once more rather than failing the whole question.
            swapped = False
            for m in messages:
                if isinstance(m.get("content"), list):
                    for i, b in enumerate(m["content"]):
                        if b.get("type") == "image":
                            m["content"][i] = {"type": "text", "text": "[screenshot couldn't be loaded]"}
                            swapped = True
            if swapped:
                r = await post()
        r.raise_for_status()
        return r

    async def answer(self, msg: discord.Message, history: list[dict], question: str) -> str:
        # Keep notes and league data fresh (site changes land within ~5 minutes, no restart needed).
        if not self.notes or time.time() - getattr(self, "notes_at", 0) > 300:
            await self.refresh_notes()
            self.notes_at = time.time()
        self.league.maybe_refresh()
        imgs = await self.collect_images(msg, question)
        more = getattr(self, "more_images", 0)
        self.more_images = 0
        note = (f" [{len(imgs)} screenshot(s) attached, oldest first" + (f"; {more} more were posted after these, ask again after approving these and the rest will be picked up" if more else "") + "]") if imgs else ""
        content: list[dict] = [{"type": "text", "text": f"{msg.author.name}: {question}{note}"}]
        content += [{"type": "image", "source": {"type": "url", "url": u}} for u in imgs]
        messages = history + [{"role": "user", "content": content}]
        tools = self.TOOLS if self.gh_token else [t for t in self.TOOLS if t["name"] not in ("add_game", "grade_out", "set_game_date")]
        final = ""
        self.proposed = 0
        async with httpx.AsyncClient(timeout=120) as http:
            for _ in range(8):
                r = await self._call(http, tools, messages)
                body = r.json()
                blocks = self._clean_blocks(body.get("content", []))
                messages.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "(no text)"}]})
                final = "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
                uses = [b for b in blocks if b.get("type") == "tool_use"]
                if body.get("stop_reason") != "tool_use" or not uses:
                    break
                results = []
                for u in uses:
                    try:
                        if u["name"] in ("add_game", "grade_out", "set_game_date"):
                            out = await self.propose(msg, u["name"], u["input"])
                        else:
                            out = self.run_tool(u["name"], u["input"])
                    except Exception as e:
                        log.exception("tool %s failed", u["name"])
                        out = f"Tool error: {type(e).__name__}"
                    out = str(out or "Nothing found.")[:15000]
                    results.append({"type": "tool_result", "tool_use_id": u["id"], "content": out})
                messages.append({"role": "user", "content": results})
        if self.proposed:
            return ""  # the proposal message already says everything
        return final or "Done."
