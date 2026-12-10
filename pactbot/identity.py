"""Who's who: Discord people <-> league gamertags.

Lookup order for a Discord user:
  1. a saved link for their Discord account (links.json on the bot-state branch, set with link_gamertag)
  2. a saved link for one of their names (username, global name or server nickname)
  3. the league's alias list (league.json "aliases", e.g. "Mr. 2ndHalf" -> EmanDaGawd2140)
  4. a name that is exactly a gamertag once case, spaces and punctuation are ignored
Anything else is unknown; the bot asks or an admin tells it.
"""
from __future__ import annotations

import logging
import re
import time

log = logging.getLogger("pactbot.identity")
PATH = "links.json"


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def names_of(user) -> list[str]:
    out = []
    for attr in ("display_name", "global_name", "name", "nick"):
        v = getattr(user, attr, None)
        if isinstance(v, str) and v and v not in out:
            out.append(v)
    return out


def lookup(user_id, names: list[str], links: dict, aliases: dict, gamertags: list[str]) -> tuple[str | None, str]:
    """(gamertag or None, where it came from)."""
    by_id = links.get("by_id", {})
    if str(user_id) in by_id:
        return by_id[str(user_id)], "linked"
    by_name = {norm(k): v for k, v in links.get("by_name", {}).items()}
    al = {norm(k): v for k, v in (aliases or {}).items()}
    tags = {norm(t): t for t in gamertags}
    for n in names:
        k = norm(n)
        if not k:
            continue
        if k in by_name:
            return by_name[k], "linked"
        if k in tags:
            return tags[k], "gamertag"
        if k in al:
            return al[k], "alias"
    return None, ""


def label(display: str, tag: str | None) -> str:
    if not tag:
        return f"{display} [gamertag unknown]"
    return display if norm(display) == norm(tag) else f"{display} [{tag}]"


class Identity:
    def __init__(self, agent, league):
        self.agent = agent      # get_state / put_state on the bot-state branch
        self.league = league
        self.links: dict = {"by_id": {}, "by_name": {}}
        self.loaded_at = 0.0

    async def load(self, force: bool = False) -> None:
        if not force and time.time() - self.loaded_at < 120:
            return
        data = await self.agent.get_state(PATH)
        if isinstance(data, dict) and ("by_id" in data or "by_name" in data):
            self.links = {"by_id": data.get("by_id", {}), "by_name": data.get("by_name", {})}
        self.loaded_at = time.time()

    def gamertag(self, user) -> str | None:
        return lookup(getattr(user, "id", ""), names_of(user), self.links,
                      self.league.raw.get("aliases", {}), self.league.all_players())[0]

    def label(self, user) -> str:
        return label(getattr(user, "display_name", None) or getattr(user, "name", "?"), self.gamertag(user))

    async def link(self, user, name: str, gamertag: str) -> str:
        """Save a link. `user` is the Discord account if we found it, else link by the name given."""
        tag = self.league.resolve(gamertag or "")
        if not tag:
            return f"{gamertag!r} isn't a gamertag in the league data. Check the spelling (new players show up after their first box score)."
        await self.load(force=True)
        if user is not None:
            self.links["by_id"][str(user.id)] = tag
            for n in names_of(user):
                self.links["by_name"][n] = tag
            who = getattr(user, "display_name", name)
        else:
            self.links["by_name"][name.strip().lstrip("@")] = tag
            who = name.strip().lstrip("@")
        ok = await self.agent.put_state(PATH, self.links, "PactBot who's who")
        return f"Linked {who} → {tag}." + ("" if ok else " (Couldn't save it, so it only lasts until the next restart.)")

    async def unlink(self, user, name: str) -> str:
        await self.load(force=True)
        hit = False
        if user is not None and self.links["by_id"].pop(str(user.id), None):
            hit = True
        for n in ([*names_of(user)] if user is not None else []) + [name.strip().lstrip("@")]:
            for k in list(self.links["by_name"]):
                if norm(k) == norm(n):
                    self.links["by_name"].pop(k)
                    hit = True
        if not hit:
            return "No saved link for that person."
        await self.agent.put_state(PATH, self.links, "PactBot who's who")
        return "Unlinked."

    def directory(self) -> str:
        """For the prompt: every known Discord name / nickname -> gamertag."""
        pairs: dict[str, str] = {}
        for k, v in self.league.raw.get("aliases", {}).items():
            pairs[k] = v
        for k, v in self.links.get("by_name", {}).items():
            pairs[k] = v
        by_tag: dict[str, list[str]] = {}
        for name, tag in pairs.items():
            if norm(name) != norm(tag):
                by_tag.setdefault(tag, []).append(name)
        return "; ".join(f"{tag} = {', '.join(sorted(set(ns), key=str.lower))}" for tag, ns in sorted(by_tag.items(), key=lambda kv: kv[0].lower())) or "(none yet)"
