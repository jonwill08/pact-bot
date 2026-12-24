"""Plain jokes, answered by Grok. Everything else is Claude's.

route() picks the AI in code, before any request is built and without asking an AI. Only a message that clearly asks for
a joke and needs no league facts goes to Grok. Anything unclear goes to Claude.

Grok gets a short prompt and the joke request, plus its own last joke when someone replies to it. No tools, IDs, notes,
league data, screenshots or channel history. Its replies are plain text: they can't call a tool, approve anything or be
saved as a note. A joke that states a number, a season or a deal is swapped for a stock line.
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import re
from collections import OrderedDict

import discord
import httpx

from . import llm

log = logging.getLogger("pactbot.banter")

PROMPT = """You are PactBot, the loudest heckler in an NBA 2K crew league's group chat. Answer the joke request with a roast of two lines at most.
Talk like one of the guys. Swear if it fits. No slurs.
You don't know any league facts, so never mention past games, scores, stats, records, seasons, contracts or trades.
Keep it to basketball and 2K. Nothing about anyone's real life, looks, family, money or health."""

STOCK = ("I had one ready and it was too disrespectful even for me. Ask again.",
         "Not wasting good material on that right now. Try me again in a minute.",
         "My roast bricked off the side of the backboard. Run it back.")

MAX_ASK = 240    # a longer message is a conversation, not a joke request
MAX_REPLY = 400
JOKE_TIMEOUT = 30  # seconds, retries included
REMEMBERED = 200  # jokes someone can still reply to with "go harder"

JOKE = re.compile(r"\b(roast|clown|flame|insult|diss|jokes?|make fun|be funny|say something funny|(talk|talking) (some |your )?(shit|trash)|trash[- ]?talk)\b", re.I)
# Any of these means the answer could need a fact, a lookup or a change, quotes someone or touches their real life, so it isn't a plain joke.
FACT = re.compile(
    r"\d|https?:|<[@#]|[\"“”\n]|(^|\s)>|\b(stats?|stat ?lines?|points?|ppg|rebounds?|assists?|steals?|blocks?|average[ds]?|averaging|percent|record|scor(e|es|ed|ing)|games?|"
    r"seasons?|playoffs?|semis?|semifinals?|finals?|series|champ\w*|rings?|awards?|mvp|last|first|recent\w*|yesterday|today|tonight|week|"
    r"against|vs|versus|beat|lost|losing|lose|loss(es)?|won|win(s|ning)?|traded?|trades|contracts?|sign(s|ed|ing)?|re-?sign\w*|waived?|released?|"
    r"deals?|tokens?|rosters?|teams?|captains?|rules?|who|what|when|where|why|how|which|did|does|do|was|were|is|are|has|have|had|honest\w*|true|really|"
    r"using|based|because|about|said|says|remember|forget|look|find|check|search|read|add|fix|change|delete|approve|ready|book(ed)?|"
    r"predict\w*|receipts?|interview|article|column|questions?|screenshot|don'?t|stop|never|not|no more|"
    r"one|two|three|four|five|six|seven|eight|nine|ten|"
    r"mom|mother|dad|father|family|wife|girl(friend)?|kids?|job|hospital|sick|died|dead|suicide|kill)\b", re.I)
CLAIM = re.compile(r"\d|\b(seasons?|playoffs?|finals?|semis|semifinals?|mvp|champion\w*|points per|ppg|averag\w+|record|traded?|contracts?|signed|waived|released)\b", re.I)
SLUR = re.compile(r"\b(n[i1]gg|f[a4]gg?\b|f[a4]gg?[o0]t|r[e3]t[a4]rd|tr[a4]nn[yi]|k[i1]ke|ch[i1]nk\b|sp[i1]c\b)", re.I)


def _strip_names(text: str, names) -> str:
    for n in sorted((n for n in names if n), key=len, reverse=True):
        text = re.sub(r"(?<!\w)" + re.escape(n) + r"(?!\w)", " ", text, flags=re.I)
    return text


def names_in(text: str, names) -> list[str]:
    return [n for n in names if n and re.search(r"(?<!\w)" + re.escape(n) + r"(?!\w)", text, re.I)]


def league_names(league) -> dict[str, str]:
    """{name people type: gamertag or team}, for spotting who a joke is about."""
    raw = league.raw
    out = {p: p for p in league.all_players()} if raw.get("seasons") else {}
    out.update(raw.get("aliases") or {})
    for s in league.seasons() if raw.get("seasons") else ():
        out.update({t["team"]: t["team"] for t in league.season(s).get("standings") or [] if t.get("team")})
    return out


def route(text: str, *, names=(), hidden=(), attachment: bool = False, private: bool = False, reply: str | None = None) -> tuple[str, str]:
    """("grok" or "claude", why). reply: None, "joke" for one of Grok's own jokes, "other" for any other message."""
    if attachment:
        return "claude", "attachment"
    if private:
        return "claude", "private channel"
    if reply == "other":
        return "claude", "reply"
    if len(text) > MAX_ASK or not JOKE.search(text):
        return "claude", "not a plain joke"
    if names_in(text, hidden):
        return "claude", "hidden player"
    if FACT.search(_strip_names(text, names)):
        return "claude", "may need facts"
    return "grok", "plain joke"


def is_private(msg) -> bool:
    """True unless everyone in the server can read the channel. BANTER_CHANNELS (names or ids) opens others to jokes."""
    ch, guild = msg.channel, getattr(msg, "guild", None)
    if guild is None:
        return True
    opened = {x.strip().lower().lstrip("#") for x in os.environ.get("BANTER_CHANNELS", "").split(",") if x.strip()}
    if str(getattr(ch, "name", "")).lower() in opened or str(ch.id) in opened:
        return False
    try:
        return getattr(ch, "type", None) == discord.ChannelType.private_thread or not ch.permissions_for(guild.default_role).view_channel
    except Exception:
        return True


def has_attachment(msg) -> bool:
    return any(getattr(msg, k, None) for k in ("attachments", "embeds", "stickers", "message_snapshots", "poll"))


def body(cfg: llm.AIConfig, text: str, last_joke: str = "") -> dict:
    """The whole request Grok sees."""
    messages = [{"role": "user", "content": "Roast somebody."}, {"role": "assistant", "content": last_joke}] if last_joke else []
    return {"model": cfg.model, "max_tokens": 200, "system": PROMPT, "messages": [*messages, {"role": "user", "content": text}]}


def usable(text: str, names=()) -> bool:
    return bool(text) and len(text) <= MAX_REPLY and "<@" not in text and not SLUR.search(text) and not CLAIM.search(_strip_names(text, names))


class Banter:
    def __init__(self, cfg: llm.AIConfig | None = None, http: httpx.AsyncClient | None = None):
        self.cfg = cfg or llm.grok_config()
        self.http = http
        self.jokes: OrderedDict[int, str] = OrderedDict()  # bot message id -> the joke, until the next restart

    def ask_text(self, msg, me) -> str:
        """The message with mentions as plain display names, never IDs or gamertags."""
        text = msg.content or ""
        for u in msg.mentions:
            text = re.sub(rf"<@!?{u.id}>", "" if u == me else u.display_name, text)
        return re.sub(r"[^\S\n]+", " ", re.sub(r"<a?(:\w+:)\d+>", r"\1", text)).strip()

    def pick(self, msg, me, league) -> tuple[str, str]:
        names = league_names(league)
        off_limits = set(league.raw.get("hidden") or {})
        hidden = [n for n, tag in names.items() if tag in off_limits]
        ref = msg.reference
        reply = None if ref is None else "joke" if ref.message_id in self.jokes else "other"
        others = [u.display_name for u in msg.mentions if u != me]
        # A mention could be a hidden player under a name the league doesn't list.
        if off_limits and others:
            hidden += others
        return route(self.ask_text(msg, me), names=[*names, *others], hidden=hidden, attachment=has_attachment(msg),
                     private=is_private(msg), reply=reply)

    async def joke(self, msg, me, league) -> str:
        """Grok's line, or a stock one when it's off, down or said something it can't know."""
        text = self.ask_text(msg, me)
        said = await self._ask(text, self.jokes.get(msg.reference.message_id, "") if msg.reference else "")
        names = [*league_names(league), *(u.display_name for u in msg.mentions if u != me)]
        if said and not usable(said, names):
            log.info("joke dropped: it was too long or stated a league fact")
            said = ""
        return said or random.choice(STOCK)

    def remember(self, message_id: int, joke: str) -> None:
        self.jokes[message_id] = joke
        while len(self.jokes) > REMEMBERED:
            self.jokes.popitem(last=False)

    async def _ask(self, text: str, last_joke: str) -> str:
        if not self.cfg.enabled:
            return ""
        http = self.http or httpx.AsyncClient(timeout=self.cfg.timeout)
        try:
            r = await asyncio.wait_for(llm.send(http, self.cfg, body(self.cfg, text, last_joke), "joke"), JOKE_TIMEOUT)
            if r.status_code != 200:
                return ""
            return "".join(b.get("text") or "" for b in r.json().get("content") or [] if isinstance(b, dict) and b.get("type") == "text").strip()
        except Exception as e:
            log.warning("no joke from %s: %s", self.cfg.name, type(e).__name__)
            return ""
        finally:
            if self.http is None:
                await http.aclose()
