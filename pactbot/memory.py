"""The bot's long-term memory: short notes it saves from conversations and reads before every reply.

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
MAX_NOTES = 80          # oldest notes fall off past this
MAX_LEN = 280           # one short sentence or two
RELOAD_SECONDS = 120    # pick up edits from another instance / a manual fix


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", (t or "").lower()).strip()


def add_note(notes: list[dict], text: str, by: str, today: dt.date, replaces: int | None = None,
             cap: int = MAX_NOTES) -> tuple[list[dict], str]:
    """Add (or replace) a note. Returns (new notes, message for the model)."""
    text = re.sub(r"\s+", " ", (text or "")).strip()[:MAX_LEN]
    if not text:
        return notes, "Nothing to save."
    notes = [dict(n) for n in notes]
    if replaces is not None:
        for n in notes:
            if n["id"] == replaces:
                n.update(text=text, by=by, at=today.isoformat())
                return notes, f"Updated note #{replaces}."
    if any(_norm(n["text"]) == _norm(text) for n in notes):
        return notes, "Already remembered."
    nid = max((n["id"] for n in notes), default=0) + 1
    notes.append({"id": nid, "text": text, "by": by, "at": today.isoformat()})
    dropped = ""
    if len(notes) > cap:
        old = notes.pop(0)
        dropped = f" (memory full, dropped the oldest note #{old['id']})"
    return notes, f"Saved as note #{nid}{dropped}."


def forget_note(notes: list[dict], ref: str, by: str, admin: bool) -> tuple[list[dict], str]:
    """Forget by id ("12" / "#12") or by text match. Admins can forget anything; others only their own notes."""
    ref = (ref or "").strip()
    m = re.fullmatch(r"#?(\d+)", ref)
    if m:
        hits = [n for n in notes if n["id"] == int(m.group(1))]
    else:
        q = _norm(ref)
        hits = [n for n in notes if q and q in _norm(n["text"])]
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
    return "\n".join(f"#{n['id']} ({n.get('at', '')}, per {n.get('by', '?')}): {n['text']}" for n in notes)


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

    async def remember(self, text: str, by: str, today: dt.date, replaces: int | None = None) -> str:
        return await self._mutate(lambda ns: add_note(ns, text, by, today, replaces))

    async def forget(self, ref: str, by: str, admin: bool) -> str:
        return await self._mutate(lambda ns: forget_note(ns, ref, by, admin))

    def render(self) -> str:
        return render(self.notes)
