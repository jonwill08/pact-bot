"""The bot's long-term memory: short notes it saves from conversations. Each has a source, a date and a type.

A message gets the league rulings and the notes that match it, not the whole list; the `notes` tool reads the rest. When the
list is full, jokes go first and rulings last. A note saved in a private channel or DM is only ever seen there.

Stored as memory.json in the private state repo (same place as pending approvals, see state.py), so a
redeploy keeps it. If storage can't be read, the notes already loaded stay and remember/forget are refused. The pure functions (add_note, forget_note, render) are what the tests cover; Memory
wraps them with load/save.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import time

from .state import StateError

log = logging.getLogger("pactbot.memory")

UNAVAILABLE = "Memory storage is unavailable right now, so nothing was saved or forgotten. Tell them to try again later."

PATH = "memory.json"
MAX_NOTES = 80          # past this the least important note goes, oldest first
MAX_SENT = 15           # notes attached to one message
TYPES = ("joke", "prediction", "preference", "lore", "ruling")  # least important first
MAX_LEN = 280           # one short sentence or two
RELOAD_SECONDS = 120    # pick up edits from another instance / a manual fix


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", (t or "").lower()).strip()


RULING = re.compile(r"\b(rul(e|es|ed|ing|ings)|allowed|not allowed|decided|commissioner|official(ly)?|counts? as|correct(ed|ion))\b", re.I)
COMMON = set("about after again against also back been before best could does doing dont even ever everyone from game games gets going good have here into just know "
             "last like make more most much need only over play played player players really said saying says season should some still team teams tell than that "
             "their them then there these they thing think this those time today want were what when where which will with would your youre "
             "ago all am an and any are as at be bro but by can did do does each few for get go got guy had has he her him his how if im in is it its ive let lol man may me "
             "my new no nor not now of off oh ok on one or our out own per put ran run saw say see set she so some ten the to too two up us use vs was way we who why won yes yet yo you".split())


def kind(n: dict) -> str:
    """A note's type. Notes from before types existed count as rulings when they read like one, otherwise as lore."""
    return n["type"] if n.get("type") in TYPES else "ruling" if RULING.search(n.get("text", "")) else "lore"


def visible(notes: list[dict], place: str | None = None) -> list[dict]:
    """The notes that may be used in a channel: public ones, plus those saved privately in that same channel."""
    return [n for n in notes if n.get("only_in") in (None, place)]


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_]{2,}", (text or "").lower()) if w not in COMMON}


def relevant(notes: list[dict], text: str, limit: int = MAX_SENT) -> list[dict]:
    """The rulings and the notes sharing a word with `text`, in the order they were saved."""
    want = words(text)
    hits = sorted((n for n in notes if words(n["text"]) & want), key=lambda n: (-len(words(n["text"]) & want), -n["id"]))
    rulings = sorted((n for n in notes if kind(n) == "ruling" and n not in hits), key=lambda n: -n["id"])
    return sorted([*hits, *rulings][:limit], key=lambda n: n["id"])


def add_note(notes: list[dict], text: str, by: str, today: dt.date, replaces: int | None = None,
             cap: int = MAX_NOTES, type: str | None = None, only_in: str | None = None) -> tuple[list[dict], str]:
    """Add (or replace) a note. Returns (new notes, message for the model). only_in keeps it to one private channel."""
    text = re.sub(r"\s+", " ", (text or "")).strip()[:MAX_LEN]
    if not text:
        return notes, "Nothing to save."
    notes = [dict(n) for n in notes]
    if replaces is not None:
        for n in notes:
            if n["id"] == replaces and n.get("only_in") == only_in:  # a private note never rewrites a public one, or the reverse
                n.update(text=text, by=by, at=today.isoformat(), type=type if type in TYPES else kind(n))
                return notes, f"Updated note #{replaces}."
    if any(_norm(n["text"]) == _norm(text) for n in visible(notes, only_in)):
        return notes, "Already remembered."
    nid = max((n["id"] for n in notes), default=0) + 1
    new = {"id": nid, "text": text, "by": by, "at": today.isoformat(), **({"type": type} if type in TYPES else {}), **({"only_in": only_in} if only_in else {})}
    notes.append(new)
    dropped = ""
    if len(notes) > cap:
        old = min(notes, key=lambda n: (TYPES.index(kind(n)), n["id"]))
        if old is new:
            return notes[:-1], "Memory is full of notes that matter more, so that wasn't saved. An admin can have you forget some."
        notes.remove(old)
        dropped = f" (memory full, dropped {'note #' + str(old['id']) if old in visible(notes + [old], only_in) else 'an older note'})"
    return notes, f"Saved as note #{nid}{dropped}." + (" It stays in this private channel." if only_in else "")


def forget_note(notes: list[dict], ref: str, by: str, admin: bool, place: str | None = None) -> tuple[list[dict], str]:
    """Forget by id ("12" / "#12") or by text match. Admins can forget anything they can see; others only their own notes."""
    seen = visible(notes, place)
    ref = (ref or "").strip()
    m = re.fullmatch(r"#?(\d+)", ref)
    if m:
        hits = [n for n in seen if n["id"] == int(m.group(1))]
    else:
        q = _norm(ref)
        hits = [n for n in seen if q and q in _norm(n["text"])]
    if not hits:
        return notes, "No note matches that."
    allowed = [n for n in hits if admin or n.get("by", "").lower() == by.lower()]
    if not allowed:
        return notes, "Only an admin (cutcarter, omgimsobricked or ahmadgaming77) or whoever saved that note can make me forget it."
    ids = {n["id"] for n in allowed}
    return [n for n in notes if n["id"] not in ids], "Forgot " + ", ".join(f"#{i}" for i in sorted(ids)) + "."


def render(notes: list[dict]) -> str:
    if not notes:
        return "(nothing saved yet)"
    return "\n".join(f"#{n['id']} ({kind(n)}, {n.get('at', '')}, per {n.get('by', '?')}): {n['text']}" for n in notes)


class Memory:
    def __init__(self, agent):
        self.agent = agent          # uses agent.get_state / agent.put_state (private state repo)
        self.notes: list[dict] = []
        self.loaded_at = 0.0

    async def load(self, force: bool = False) -> bool:
        """False when storage couldn't be read: the notes already loaded stay as they are (never emptied)."""
        if not force and time.time() - self.loaded_at < RELOAD_SECONDS:
            return True
        try:
            data = await self.agent.get_state(PATH)
        except StateError:
            return False
        if isinstance(data, dict) and isinstance(data.get("notes"), list):
            self.notes = data["notes"]
        self.loaded_at = time.time()
        return True

    async def _mutate(self, fn) -> str:
        # Apply to a fresh read and keep the result only once it's saved; a conflicting save re-reads once.
        for _ in range(2):
            if not await self.load(force=True):
                return UNAVAILABLE
            new, msg = fn(list(self.notes))
            if await self.agent.put_state(PATH, {"notes": new}, "PactBot memory"):
                self.notes = new
                return msg
        log.warning("memory save failed twice; nothing changed")
        return "Couldn't save that right now (storage busy or down). Nothing changed. Tell them to try again."

    async def remember(self, text: str, by: str, today: dt.date, replaces: int | None = None, type: str | None = None,
                       only_in: str | None = None) -> str:
        return await self._mutate(lambda ns: add_note(ns, text, by, today, replaces, type=type, only_in=only_in))

    async def forget(self, ref: str, by: str, admin: bool, place: str | None = None) -> str:
        return await self._mutate(lambda ns: forget_note(ns, ref, by, admin, place))

    def for_message(self, text: str, place: str | None = None) -> str:
        """The notes to attach to one message, or "" when none fit."""
        seen = visible(self.notes, place)
        picked = relevant(seen, text)
        if not picked:
            return ""
        more = len(seen) - len(picked)
        return render(picked) + (f"\n({more} more saved; the notes tool shows them.)" if more else "")

    def listing(self, find: str = "", place: str | None = None) -> str:
        """What the notes tool returns: every note that may be seen here, or those with `find` in them."""
        q = _norm(find)
        return render([n for n in visible(self.notes, place) if not q or q in _norm(n["text"])]) if self.notes else render([])
