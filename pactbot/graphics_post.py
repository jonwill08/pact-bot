"""Attach a graphic to an approved announcement, or fall back to the existing text."""

from __future__ import annotations

import asyncio
import io
import logging
from typing import Any

from .graphics.announce import STATE_PATH, announce_enabled, announcement_key, record_sent, should_announce
from .graphics.payloads import game_payload, tx_payload
from .graphics.templates import render_png
from .recap import recap as recap_line

log = logging.getLogger("pactbot.graphics")


def _file(name: str, raw: bytes):
    import discord
    return discord.File(io.BytesIO(raw), filename=name)


def game_key(season: str, game: dict) -> str:
    gid = game.get("id")
    return announcement_key("game", season, gid if gid is not None else game.get("key") or "")


def tx_key(move: dict) -> str:
    who = ",".join(sorted(str(w).lower() for w in (move.get("who") or [])))
    return announcement_key("tx", move["id"]) if move.get("id") else announcement_key("tx", move.get("type"), move.get("team"), who, move.get("d") or "")


def payload_for_game(game: dict, season: str, games_logged: int) -> dict:
    text = recap_line(game) if game.get("sides") else ""
    return game_payload(game, season=season, games_logged=games_logged, recap=text,
                        championship=False)


def payload_for_move(move: dict, season: str) -> dict:
    return tx_payload(move, season=season)


def try_png(payload: dict, size: str = "poster") -> bytes | None:
    try:
        return render_png(payload, size)
    except Exception:
        log.exception("graphic render failed; using text announcement")
        return None


async def maybe_file(agent, change: dict, done, payload: dict | None, key: str):
    """Return a Discord file if auto-announce is on and this event is new. Never raises."""
    try:
        if not announce_enabled():
            return None
        lock = getattr(agent, "_graphics_lock", None)
        if lock is None:
            lock = agent._graphics_lock = asyncio.Lock()
        async with lock:
            state = await agent.get_state(STATE_PATH)
            if not should_announce(change, committed=bool(getattr(done, "committed", False)), key=key, state=state):
                return None
            if not payload:
                return None
            raw = await asyncio.to_thread(try_png, payload)
            if not raw:
                return None
            # Claim before sending: an uncertain Discord send must not create a duplicate.
            if not await agent.put_state(STATE_PATH, record_sent(state, key), "PactBot graphic claimed"):
                return None
            return _file("pact-network.png", raw)
    except Exception:
        log.exception("graphic announce skipped")
        return None


def season_of(agent) -> str:
    return str(getattr(getattr(agent, "league", None), "recording", None) or getattr(getattr(agent, "league", None), "current", "4"))


def logged_games(agent, season: str) -> int:
    try:
        return sum(1 for g in agent.league.games(season) if not g.get("playoff"))
    except Exception:
        return 0
