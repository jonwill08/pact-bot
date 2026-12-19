"""Who's who: Discord people <-> league gamertags.

Lookup order for a Discord user:
  1. a saved link for their Discord account (links.json in private state, set with link_gamertag)
  2. a saved link for one of their names (username, global name or server nickname)
  3. the league's alias list (league.json "aliases", e.g. "Mr. 2ndHalf" -> EmanDaGawd2140)
  4. a name that is exactly a gamertag once case, spaces and punctuation are ignored
Anything else is unknown; the bot asks or an admin tells it.
"""
from __future__ import annotations

import logging
import re
import time

from .state import StateError

log = logging.getLogger("pactbot.identity")

UNAVAILABLE = "Who's who storage is unavailable right now, so nothing was changed. Try again later."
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


def add_pings(text: str, people: dict, skip_ids: set | None = None, cap: int = 8,
              names: dict | None = None) -> tuple[str, list[int]]:
    """Turn the first mention of each known player's gamertag into a Discord ping.

    people: {gamertag: (discord_id, display_name)}. Returns (new text, ids pinged). Skips code spans, links,
    existing mentions and anyone in skip_ids; pings at most `cap` people, in the order they appear.
    """
    skip_ids = {int(i) for i in (skip_ids or set())}
    spans = []  # (start, end, tag, is_display_name)
    taken: list[tuple[int, int]] = []
    keys = [(t, t, False) for t in people] + [(n, t, True) for n, t in (names or {}).items() if t in people]
    done: set[str] = set()
    for key, tag, is_name in sorted(keys, key=lambda k: len(k[0]), reverse=True):
        uid, _ = people[tag]
        if not key or int(uid) in skip_ids:
            continue
        flags = 0 if is_name else re.I  # display names must match exactly; gamertags ignore case
        for m in re.finditer(r"(?<![\w@<#/.])" + re.escape(key) + r"(?![\w>])", text, flags):
            a, b = m.span()
            if text[:a].count("`") % 2 == 1:          # inside `code`
                continue
            if re.search(r"https?://\S*$", text[:a]):  # inside a link
                continue
            if any(a < y and b > x for x, y in taken):  # overlaps a longer tag already matched
                continue
            spans.append((a, b, tag, is_name))
            taken.append((a, b))
            break
    spans.sort()
    first: list = []
    for sp in spans:  # one ping per person: their first appearance, by name or gamertag
        if sp[2] not in done:
            done.add(sp[2])
            first.append(sp)
    first = first[:cap]
    out, ids = text, []
    for a, b, tag, is_name in reversed(first):
        uid, display = people[tag]
        same = is_name or norm(display) == norm(tag)
        rep_ = f"<@{int(uid)}>" + ("" if same else f" ({text[a:b]})")
        out = out[:a] + rep_ + out[b:]
        ids.append(int(uid))
    return out, list(reversed(ids))


def label(display: str, tag: str | None) -> str:
    if not tag:
        return f"{display} [gamertag unknown]"
    return display if norm(display) == norm(tag) else f"{display} [{tag}]"


class Identity:
    def __init__(self, agent, league):
        self.agent = agent      # get_state / put_state (private state repo, see state.py)
        self.league = league
        self.links: dict = {"by_id": {}, "by_name": {}, "seen": {}, "verified_by_id": {}}
        self.loaded_at = 0.0
        self.dirty = False
        self.flushed_at = 0.0

    async def load(self, force: bool = False) -> bool:
        """False when storage couldn't be read: the links already loaded stay as they are (never emptied)."""
        if not force and time.time() - self.loaded_at < 120:
            return True
        try:
            data = await self.agent.get_state(PATH)
        except StateError:
            return False
        if isinstance(data, dict) and ("by_id" in data or "by_name" in data or "seen" in data):
            seen = {**data.get("seen", {}), **(self.links.get("seen", {}) if self.dirty else {})}
            self.links = {"by_id": data.get("by_id", {}), "by_name": data.get("by_name", {}), "seen": seen,
                          "verified_by_id": data.get("verified_by_id", {})}
        self.loaded_at = time.time()
        return True

    def gamertag(self, user) -> str | None:
        tag = lookup(getattr(user, "id", ""), names_of(user), self.links,
                     self.league.raw.get("aliases", {}), self.league.all_players())[0]
        uid = getattr(user, "id", None)
        if tag and isinstance(uid, int) and not getattr(user, "bot", False):
            seen = self.links.setdefault("seen", {})
            disp = getattr(user, "display_name", None) or getattr(user, "name", "") or tag
            if seen.get(tag, {}).get("id") != uid or seen.get(tag, {}).get("name") != disp:
                seen[tag] = {"id": uid, "name": disp}
                self.dirty = True
        return tag

    def people(self) -> dict:
        """{gamertag: (discord id, display name)} for everyone whose Discord account is known.
        Explicit links win over accounts we matched from names we've seen."""
        out = {t: (v["id"], v.get("name") or t) for t, v in self.links.get("seen", {}).items() if v.get("id")}
        for uid, tag in self.links.get("by_id", {}).items():
            if str(uid).isdigit():
                out[tag] = (int(uid), out.get(tag, (0, tag))[1])
        return out

    def pings(self, text: str, skip_ids=None, cap: int | None = None) -> tuple[str, list[int]]:
        import os
        if os.environ.get("PINGS", "1").strip().lower() in ("0", "false", "off", "no"):
            return text, []
        cap = cap if cap is not None else int(os.environ.get("MAX_PINGS", "8") or 8)
        people = self.people()
        names = {}
        for tag, v in self.links.get("seen", {}).items():
            n = v.get("name") or ""
            if len(n) >= 4 and norm(n) != norm(tag):
                names[n] = tag
        for n, tag in self.links.get("by_name", {}).items():
            if len(n) >= 4:
                names.setdefault(n, tag)
        return add_pings(text, people, skip_ids, cap, names)

    async def flush(self) -> None:
        """Save newly matched Discord accounts (at most every 5 minutes) so pings survive a restart."""
        if not self.dirty or time.time() - self.flushed_at < 300:
            return
        seen = dict(self.links.get("seen", {}))
        if not await self.load(force=True):
            return  # stays dirty; retried on the next flush
        self.links.setdefault("seen", {}).update(seen)
        if await self.agent.put_state(PATH, self.links, "PactBot who's who"):
            self.dirty = False
            self.flushed_at = time.time()

    def label(self, user) -> str:
        return label(getattr(user, "display_name", None) or getattr(user, "name", "?"), self.gamertag(user))

    async def link(self, user, name: str, gamertag: str, *, verified: bool = False) -> str:
        """Save a link. `user` is the Discord account if we found it, else link by the name given."""
        tag = self.league.resolve(gamertag or "")
        if not tag:
            return f"{gamertag!r} isn't a gamertag in the league data. Check the spelling (new players show up after their first box score)."
        if not await self.load(force=True):
            return UNAVAILABLE
        if user is not None:
            uid = str(user.id)
            self.links["by_id"][uid] = tag
            approvals = self.links.setdefault("verified_by_id", {})
            if verified:
                approvals[uid] = tag
            elif approvals.get(uid) != tag:
                approvals.pop(uid, None)
            self.links.setdefault("seen", {})[tag] = {"id": user.id, "name": getattr(user, "display_name", None) or name}
            for n in names_of(user):
                self.links["by_name"][n] = tag
            who = getattr(user, "display_name", name)
        else:
            self.links["by_name"][name.strip().lstrip("@")] = tag
            who = name.strip().lstrip("@")
        ok = await self.agent.put_state(PATH, self.links, "PactBot who's who")
        return f"Linked {who} → {tag}." + (" My Pact identity confirmed." if verified and user is not None and ok else " Name-only chat link; My Pact is not verified. Use /my-pact-requests after the member requests a link." if user is None and ok else "") + ("" if ok else " (Couldn't save it, so it only lasts until the next restart.)")

    async def unlink(self, user, name: str) -> str:
        if not await self.load(force=True):
            return UNAVAILABLE
        hit = False
        if user is not None:
            old = self.links["by_id"].pop(str(user.id), None)
            verified_old = self.links.setdefault("verified_by_id", {}).pop(str(user.id), None)
            hit = hit or bool(verified_old)
            for t, v in list(self.links.get("seen", {}).items()):
                if v.get("id") == user.id:
                    self.links["seen"].pop(t)
                    hit = True
            hit = hit or bool(old)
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

