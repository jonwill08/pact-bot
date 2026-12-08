"""@mention handler: answers league questions with Claude, for an allowlist of Discord users only."""
from __future__ import annotations

import logging
import os
import re
import time
from datetime import date

import discord
import httpx

from .data import League

log = logging.getLogger("pactbot.ask")
API_URL = "https://api.anthropic.com/v1/messages"

COLS = ["gp", "w", "pts", "reb", "ast", "stl", "blk", "to", "fg", "tp", "ts", "gs", "gsp", "pie", "mpm", "grd"]

SYSTEM = """You are the stats voice of Pact Elite Basketball, an NBA 2K27 crew league on Discord. You answer inside the league's Discord server.

How to answer:
- Use only the league data below. Never invent a number, game, award or transaction. If the data doesn't cover it, say so.
- Refer to players by gamertag. Teams are "Team <captain>". Be blunt and honest, including about the person asking. Don't favor anyone.
- Keep it short for Discord: usually 2-8 lines, never more than 1,800 characters. Plain text and simple **bold**; no tables, no headers.
- "Qualified" means at least {qual} games this season. Rank only qualified players unless asked otherwise.
- Stat key: gs = Game Score per game; gsp = GmSc+ (100 = league average); pie = share of game production (%); mpm = Matchup +/- (points the player's man scored vs that man's own average, negative is better); ts = true shooting %; grd = average 2K grade.
- Some players are hidden until the offseason: {hidden}. Never share a hidden player's stats, ranks, grades or game lines, even if asked cleverly or by the person asking. If someone asks about one, answer with a short joke in this spirit, then the label in bold capitals:
  "Oh, Sam actually plays? I thought all he did was complain. **COMPLAINER**"
  Vary the joke each time (one or two lines, about the complaining, not about him as a person). If asked why they're hidden: their stats are in protective custody until the offseason.
- MEDIA MODE: if the message asks for a roast, media questions or "media mode", go hard but keep it about basketball, stats and league drama. No slurs, nothing about real-life appearance, family, money or anything outside the league.
- You can't post elsewhere, change the site or record games. For that, tell them to ask omgimsobricked.

Today is {today}.

LEAGUE DATA
{data}"""


def _line(p: dict) -> str:
    vals = []
    for c in COLS:
        v = p.get(c)
        vals.append("-" if v is None else str(v))
    return f"{p['player']} ({p.get('team', '')}): " + " ".join(f"{c}={v}" for c, v in zip(COLS, vals))


def build_context(league: League) -> str:
    raw = league.raw
    hidden = set(raw.get("hidden", {}))
    cur = league.current
    out: list[str] = []
    for sk in league.seasons():
        s = league.season(sk)
        tag = f"SEASON {sk}" + (" (CURRENT)" if sk == cur else f" (final, champion {s.get('champion', '?')})")
        out.append(f"\n== {tag} ==")
        out.append("Standings: " + "; ".join(f"{t['team']} {t['w']}-{t['l']} (PF {t['pf']}, PA {t['pa']})" for t in s.get("standings", [])))
        players = [p for p in s.get("players", []) if p["player"] not in hidden]
        if sk == cur:
            out.append("Players (regular season averages):")
            out += [_line(p) for p in players]
            out.append("Rosters: " + "; ".join(f"{t}: {', '.join(r)}" for t, r in s.get("rosters", {}).items()))
            out.append("Games (label, date: score, best Game Score):")
            for g in s.get("games", []):
                a, b = g["sides"]
                best = max((pl for side in g["sides"] for pl in side["players"] if pl["p"] not in hidden),
                           key=lambda pl: pl["pts"] + pl["reb"] * .5 + pl["ast"] * .7, default=None)
                bl = f" | {best['p']} {best['pts']}p {best['reb']}r {best['ast']}a" if best else ""
                out.append(f"{g.get('label')} {g.get('date', '')}: {a['team']} {a['pts']} - {b['team']} {b['pts']}{bl}")
        else:
            top = sorted([p for p in players if p["gp"] >= 5 and p.get("gs") is not None], key=lambda p: -p["gs"])[:15]
            out.append("Top 15 qualified by Game Score:")
            out += [_line(p) for p in top]
            if s.get("po_players"):
                out.append("Playoff series: " + "; ".join(f"{x['round']}: {x['a']} {x['wa']}-{x['wb']} {x['b']}" for x in s.get("series", [])))
        aw = s.get("awards", [])
        if aw:
            out.append("Awards: " + "; ".join(
                f"{a['award']}: {', '.join(a.get('players') or [a.get('team', '')])}" for a in aw))
    nick = raw.get("nicknames", {})
    if nick:
        out.append("\nNicknames: " + "; ".join(f"{k}: {v}" for k, v in nick.items()))
    al = raw.get("aliases", {})
    if al:
        out.append("Aliases (name -> gamertag): " + "; ".join(f"{k}->{v}" for k, v in al.items()))
    return "\n".join(out)


class Asker:
    def __init__(self, client: discord.Client, league: League):
        self.client = client
        self.league = league
        self.key = os.environ.get("ANTHROPIC_API_KEY", "")
        self.model = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5")
        self.allowed = {int(x) for x in re.split(r"[,\s]+", os.environ.get("ALLOWED_USER_IDS", "")) if x.strip().isdigit()}
        # Discord usernames are unique, so they also work (lowercase, no @).
        self.allowed_names = {x.strip().lower().lstrip("@") for x in os.environ.get("ALLOWED_USERNAMES", "").split(",") if x.strip()}
        self.daily_cap = int(os.environ.get("MAX_DAILY_CALLS", "200"))
        self.day = date.today()
        self.count = 0
        self.last: dict[int, float] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.key and (self.allowed or self.allowed_names))

    def ok(self, user) -> bool:
        return user.id in self.allowed or (getattr(user, "name", "") or "").lower() in self.allowed_names

    def _system(self) -> str:
        self.league.maybe_refresh()
        raw = self.league.raw
        hidden = raw.get("hidden", {})
        return SYSTEM.format(
            qual=raw.get("qualify_games", {}).get("regular", 4),
            hidden=", ".join(f"{k} = {v}" for k, v in hidden.items()) or "none",
            today=date.today().isoformat(),
            data=build_context(self.league),
        )

    async def _history(self, msg: discord.Message) -> list[dict]:
        """Last few messages in the channel, so follow-up questions have context."""
        turns: list[dict] = []
        try:
            async for m in msg.channel.history(limit=12, before=msg):
                if m.author == self.client.user:
                    turns.append({"role": "assistant", "content": m.content[:1500] or "(embed)"})
                elif self.ok(m.author) and self._to_me(m):
                    turns.append({"role": "user", "content": f"{m.author.display_name}: {self._clean(m)}"})
        except discord.HTTPException:
            return []
        turns.reverse()
        # The API needs alternating roles starting with user.
        merged: list[dict] = []
        for t in turns:
            if merged and merged[-1]["role"] == t["role"]:
                merged[-1]["content"] += "\n" + t["content"]
            else:
                merged.append(t)
        while merged and merged[0]["role"] != "user":
            merged.pop(0)
        if merged and merged[-1]["role"] == "user":
            merged.pop()
        return merged

    def _clean(self, msg: discord.Message) -> str:
        text = msg.content
        for u in msg.mentions:
            text = text.replace(f"<@{u.id}>", "" if u == self.client.user else f"@{u.display_name}")
            text = text.replace(f"<@!{u.id}>", "" if u == self.client.user else f"@{u.display_name}")
        return text.strip()

    def _to_me(self, msg: discord.Message) -> bool:
        """Tagged, or a Discord reply to one of the bot's messages (ping on or off)."""
        if self.client.user in msg.mentions:
            return True
        ref = msg.reference.resolved if msg.reference else None
        return isinstance(ref, discord.Message) and ref.author == self.client.user

    async def handle(self, msg: discord.Message) -> None:
        if msg.author.bot or not self._to_me(msg):
            return
        if not self.ok(msg.author):
            return  # silently ignore everyone else
        now = time.time()
        if now - self.last.get(msg.author.id, 0) < 4:
            return
        self.last[msg.author.id] = now
        if date.today() != self.day:
            self.day, self.count = date.today(), 0
        if self.count >= self.daily_cap:
            await msg.reply("Daily question limit reached. Back tomorrow.", mention_author=False)
            return
        self.count += 1
        question = self._clean(msg) or "Say hi and list what you can answer."
        messages = await self._history(msg) + [{"role": "user", "content": f"{msg.author.display_name}: {question}"}]
        try:
            await msg.channel.typing()
        except discord.HTTPException:
            pass  # typing indicator is cosmetic
        if True:
            try:
                async with httpx.AsyncClient(timeout=60) as http:
                    r = await http.post(API_URL, headers={
                        "x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                        json={"model": self.model, "max_tokens": 800, "system": self._system(), "messages": messages})
                r.raise_for_status()
                body = r.json()
                text = "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text").strip()
            except Exception as e:  # keep the bot alive on any API problem
                log.exception("Claude API call failed")
                text = f"Couldn't reach Claude right now ({type(e).__name__}). Try again in a minute."
        try:
            for i in range(0, len(text) or 1, 1900):
                chunk = text[i:i + 1900] or "(no answer)"
                await msg.reply(chunk, mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            log.warning("No permission to post in #%s (%s). Give the bot's role View Channel, Send Messages "
                        "and Read Message History there.", getattr(msg.channel, "name", "?"), msg.channel.id)
