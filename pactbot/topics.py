"""What a conversation is about, so "what did I average against them?" still works 20 messages and a restart later.

After an answer the bot saves one small record: who and what it was about, which season and games, and the id of its own
reply. It holds names, filters and game numbers, never scores or anyone's words. The next question looks the facts up again,
so a corrected box score fixes the answer by itself.

Which record a message continues:
  a reply to one of the bot's answers      that answer's record
  a reply to a Game Night post             that matchup
  a reply to anything else                 none, the message it replies to is the subject
  a plain message                          that person's latest record in that channel, for a day

A record is only ever used in the channel it was made in, so a private channel or DM can't feed a public answer.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re

from . import lookup
from .data import is_all_seasons
from .state import StateError

log = logging.getLogger("pactbot.topics")

PATH = "topics.json"
LASTS = 24 * 3600     # seconds a subject stays alive after it was last used
PER_PERSON = 8        # answers per person and channel that can still be replied to
KEEP = 200            # records in all
RELOAD_SECONDS = 120

NEW_TOPIC = re.compile(r"^\W*(?:new (?:topic|subject)|change (?:the )?(?:topic|subject))\b[\s.,:;!-]*", re.I)

# Which lookup says most about the subject, when an answer used several.
WEIGHT = {"versus": 3, "game": 2, "player": 1, "team": 1, "games": 1}


def now() -> float:
    return dt.datetime.now(dt.timezone.utc).timestamp()


def place(msg) -> str:
    """server/channel (0 for a DM)."""
    return f"{getattr(getattr(msg, 'guild', None), 'id', 0) or 0}/{msg.channel.id}"


def where(msg) -> str:
    return f"{place(msg)}/{msg.author.id}"


def _record(asked: str, season, *, player=None, team=None, opponent=None, stage="both", games=(), also=()) -> dict:
    return {"subject": {"player": player, "team": team, "opponent": opponent}, "filter": {"season": season, "stage": stage},
            "games": list(games), "asked": asked, "also": list(also), "waiting_on": []}


def from_lookup(agent, name: str, a: dict) -> dict | None:
    """The subject of one lookup Claude made, or None when it isn't about a player, a team or a game."""
    L = agent.league
    try:
        every = is_all_seasons(a.get("season"))
        if name == "versus":
            who = a.get("team") or L.resolve(a.get("player") or "")
            if not who:
                return None
            m = lookup.meet(L, who, a.get("opponent", ""), a.get("season"), a.get("stage"), every, team=bool(a.get("team")))
            sides = {r["me"]["team"] for r in m["rows"]}
            return _record("versus", "all" if every else m["seasons"][0], player=None if m["team"] else m["who"],
                           team=m["who"] if m["team"] else (sides.pop() if len(sides) == 1 else None),
                           opponent=m["foe"], stage=m["stage"], games=[r["game"]["id"] for r in m["rows"]])
        if name == "player":
            who = L.resolve(a.get("name") or "")
            return _record("player", "all" if every else lookup.pick_season(L, a.get("season")), player=who) if who else None
        if name not in ("team", "games", "game"):
            return None
        s = lookup.pick_season(L, a.get("season"))
        if name == "game":
            g = agent.find_game(a.get("label"), s)
            return _record("game", s, team=g["sides"][0]["team"], opponent=g["sides"][1]["team"], games=[g["id"]]) if g else None
        t = agent._team(a["team"], s) if a.get("team") else None
        return _record(name, s, team=t) if t else None
    except (lookup.NoAnswer, KeyError, TypeError):
        return None


def people(rec: dict | None) -> list[str]:
    """Every player and team a record names."""
    return [x for x in [*((rec or {}).get("subject") or {}).values(), *((rec or {}).get("also") or [])] if x]


def settle(before: dict | None, lookups: list[dict], named: list[tuple[str, bool]], season: str, reply: str) -> dict | None:
    """The record to save after an answer. `named` is [(name, is a team)] from the question, without the speaker."""
    if lookups:
        top = max(WEIGHT[r["asked"]] for r in lookups)
        best = [r for r in lookups if WEIGHT[r["asked"]] == top]
        others = [n for r in best[1:] for n in people(r)]
        return {**best[0], "also": list(dict.fromkeys(n for n in others if n not in people(best[0])))[:3]}
    new = [(n, t) for n, t in named if n not in people(before)]
    if before and before.get("subject"):
        if not new:
            return {**before, "waiting_on": []}
        if reply.rstrip(" *_~").endswith("?"):
            return {**before, "waiting_on": [n for n, _ in new][:3]}  # "What about EJ?" and the bot asked which way they meant it
    if not new:
        return None
    # Answered from the attached facts, with no lookup.
    (first, is_team), rest = new[0], [n for n, _ in new[1:]]
    return _record("facts", season, player=None if is_team else first, team=first if is_team else None,
                   opponent=rest[0] if len(rest) == 1 else None, also=rest[:3] if len(rest) > 1 else [])


def title(rec: dict) -> str:
    """The subject in words."""
    sub, f = rec["subject"], rec["filter"]
    who = sub.get("player")
    head = f"{who}" + (f" for {sub['team']}" if sub.get("team") else "") if who else sub.get("team") or ""
    if sub.get("opponent"):
        head += f" against {sub['opponent']}"
    if rec.get("also"):
        head += " (also " + ", ".join(rec["also"]) + ")"
    when = "every season" if f.get("season") == "all" else f"Season {f.get('season')}"
    return f"{head}. {when}, {lookup.STAGES.get(f.get('stage'), lookup.STAGES['both'])}"


def facts(agent, rec: dict) -> str:
    """The record's facts, looked up again now. Hidden players and old data are handled where every other lookup handles them."""
    sub, f, L = rec["subject"], rec["filter"], agent.league
    season, who, team, foe = f.get("season"), sub.get("player"), sub.get("team"), sub.get("opponent")
    if rec["asked"] == "game":
        return agent.run_tool("game", {"id": rec["games"][0], "season": season})
    if foe:
        args = {"opponent": foe, "season": season, "stage": f.get("stage"), **({"player": who} if who else {"team": team})}
        out = agent.run_tool("versus", args)
        fresh = from_lookup(agent, "versus", args)
        if fresh and rec["games"] and (extra := [str(i) for i in fresh["games"] if i not in rec["games"]]):
            out += f"\nNew since they last asked: game id {', '.join(extra)}. Say so if you count it."
        return out
    if who:
        return agent.run_tool("player", {"name": who, "season": season}).split("\nGame log:")[0]
    row = next(((i, t) for i, t in enumerate(L.standings(season), 1) if t["team"] == team), None) if season in L.seasons() else None
    return f"{team}, Season {season}: " + (f"{row[1]['w']}-{row[1]['l']}, {row[0]} of {len(L.standings(season))}" if row else "no games")


def note(agent, rec: dict | None, how: str, msg) -> str:
    """What Claude is told about the conversation so far."""
    if rec is None:
        return ""
    if not rec.get("subject"):
        return "\n[They asked for a new topic, so don't carry over anything from before it.]"
    out = [f"What this conversation was about, saved by the bot: {title(rec)}. Use it when their message follows on from it "
           '("them", "that game", "what about the playoffs"). A message that names its own subject wins.']
    starter = rec["where"].rsplit("/", 1)[-1] if rec.get("where") else ""
    if starter not in ("", str(msg.author.id)):
        me = agent.ids.gamertag(msg.author)
        out.append(f"Someone else asked about that first. \"I\" and \"me\" now mean {me or 'the person writing now'}.")
    if how == "game night":
        out.append("They replied to the bot's own Game Night post on this matchup.")
    if rec.get("waiting_on"):
        out.append(f"You had just asked them what they meant by {' and '.join(rec['waiting_on'])}, so this may be the answer.")
    try:
        out.append("Looked up again just now:\n" + facts(agent, rec)[:6000])
    except Exception:
        log.exception("couldn't look the subject up again")
        out.append("Its facts couldn't be looked up just now, so use your tools.")
    return "\n[" + "\n".join(out) + "]"


def _good(r) -> bool:
    return (isinstance(r, dict) and isinstance(r.get("where"), str) and isinstance(r.get("checked_at"), (int, float))
            and isinstance(r.get("subject"), dict) and isinstance(r.get("reply_to"), list)
            and (not r["subject"] or isinstance(r.get("filter"), dict) and isinstance(r.get("games"), list) and "asked" in r))


def merge(*lists, at: float | None = None) -> list[dict]:
    """Every live record once, oldest first, with the oldest dropped past the limits."""
    at = now() if at is None else at
    every = {(r["where"], r["checked_at"]): r for rs in lists for r in rs if _good(r) and at - r["checked_at"] < LASTS}
    out, seen = [], {}
    for r in sorted(every.values(), key=lambda r: r["checked_at"], reverse=True):
        seen[r["where"]] = seen.get(r["where"], 0) + 1
        if seen[r["where"]] <= PER_PERSON:
            out.append(r)
    return out[:KEEP][::-1]


class Topics:
    def __init__(self, agent):
        self.agent = agent  # get_state / put_state (private storage)
        self.records: list[dict] = []
        self.loaded_at = 0.0
        self.drafts: dict[int, dict] = {}  # message id -> the record to save once the reply is up
        self.lock = asyncio.Lock()

    async def load(self) -> None:
        """Pick up what was saved before a restart. If storage is down, what this process remembers still works."""
        if now() - self.loaded_at < RELOAD_SECONDS or not self.agent.state.configured:
            return
        try:
            async with self.lock:
                self.records = merge((await self.agent.get_state(PATH)).get("topics") or [], self.records)
            self.loaded_at = now()
        except StateError:
            pass

    async def find(self, msg) -> tuple[dict | None, str]:
        """(the record this message continues, how it was found)."""
        await self.load()
        self.records = merge(self.records)
        here = [r for r in self.records if r["where"].startswith(place(msg) + "/")]
        ref = getattr(msg, "reference", None)
        if ref is not None and getattr(ref, "message_id", None):
            rec = next((r for r in reversed(here) if str(ref.message_id) in r["reply_to"]), None)
            if rec:
                return rec, "reply"
            rec = await self.game_night(ref.message_id, msg.channel.id)
            return (rec, "game night") if rec else (None, "reply to something else")
        rec = next((r for r in reversed(here) if r["where"] == where(msg)), None)
        return (rec, "latest") if rec else (None, "nothing saved")

    async def game_night(self, message_id, channel_id) -> dict | None:
        """The matchup behind one of the bot's Game Night posts: the game for a review, every past meeting for a preview."""
        night = getattr(self.agent.game_center, "night", None)
        if night is None:
            return None
        try:
            got = await night.about(message_id, channel_id)
        except Exception as e:
            log.warning("couldn't check whether that's a Game Night post: %s", type(e).__name__)
            return None
        if not got:
            return None
        season = str(got["season"]).removeprefix("s")
        if got["game_id"] and any(g["id"] == got["game_id"] for g in self.agent.league.games(season)):
            return _record("game", season, team=got["a"], opponent=got["b"], games=[got["game_id"]])
        return _record("versus", "all", team=got["a"], opponent=got["b"])

    def draft(self, msg, rec: dict | None) -> None:
        if rec:
            self.drafts[msg.id] = rec

    async def keep(self, msg, sent: list) -> None:
        """Save the answer's record under the ids of the messages it went out as."""
        rec = self.drafts.pop(msg.id, None)
        if rec and sent:
            await self._add({**rec, "where": where(msg), "reply_to": [str(i) for i in sent], "checked_at": now()})

    async def clear(self, msg) -> None:
        """"New topic": plain messages start fresh. Replying to an older answer still brings it back."""
        await self._add({"where": where(msg), "reply_to": [], "subject": {}, "checked_at": now()})

    async def _add(self, rec: dict) -> None:
        async with self.lock:
            self.records = merge(self.records, [rec])
            if not self.agent.state.configured:
                return
            for _ in range(3):  # another copy of the bot may save at the same moment during a deploy
                try:
                    saved = (await self.agent.get_state(PATH)).get("topics") or []
                except StateError:
                    return
                self.records = merge(saved, self.records)
                if await self.agent.put_state(PATH, {"topics": self.records}, "PactBot conversation subjects"):
                    return
            log.warning("a conversation's subject wasn't saved; it's only remembered until a restart")
