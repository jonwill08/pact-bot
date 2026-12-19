"""Admin HTTP for editorial generate. Publish/retract stay on Supabase RPCs. No AI keys leave this process."""
from __future__ import annotations

import json
import logging
import os

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import editorial, journalists
from .editorial_facts import packet_for_game, packet_for_moves, season4_offseason_packets

log = logging.getLogger("pactbot.editorial.http")


def _supabase():
    origin = (os.environ.get("PACT_SUPABASE_URL") or "").rstrip("/")
    key = (os.environ.get("PACT_PUBLISHABLE_KEY") or "").strip()
    if origin.startswith("https://") and key:
        return origin, key
    return None, None


async def admin_ok(request: Request) -> bool:
    auth = request.headers.get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        return False
    token = auth.split(" ", 1)[1].strip()
    origin, key = _supabase()
    if not origin:
        return False
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(
                f"{origin}/rest/v1/rpc/editorial_admin_ping",
                headers={
                    "apikey": key,
                    "authorization": f"Bearer {token}",
                    "content-type": "application/json",
                },
                json={},
            )
        if r.status_code >= 400:
            return False
        data = r.json()
        return bool(data.get("ok") if isinstance(data, dict) else data is True)
    except Exception:
        log.exception("editorial admin ping failed")
        return False


async def health(_request: Request):
    return JSONResponse({
        "ok": True,
        "auto_generate": editorial.auto_generate_enabled(),
        "auto_publish": editorial.auto_publish_enabled(),
        "journalists": journalists.public_journalists(),
    })


async def generate(request: Request):
    if not await admin_ok(request):
        return JSONResponse({"ok": False, "error": "League admin required"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    desk = str(body.get("desk") or "").strip().lower()
    angle = str(body.get("angle") or "").strip().lower()
    kind = str(body.get("kind") or "").strip().lower()
    season = str(body.get("season") or "s4")
    revision = body.get("revision")
    try:
        if angle:
            moves = body.get("moves") or []
            contracts4 = body.get("contracts4") or []
            free_agents = body.get("free_agents") or []
            packets = {p["angle"]: p for p in season4_offseason_packets(moves, contracts4, free_agents)}
            facts = packets.get(angle)
            if not facts:
                return JSONResponse({"ok": False, "error": "Unknown angle"}, status_code=400)
            if not desk:
                desk = {
                    "algorithm-repeat": "historian",
                    "ivflight-trade": "insider",
                    "remaining-free-agents": "insider",
                    "roster-construction": "analyst",
                    "most-to-prove": "hater",
                }.get(angle, "reporter")
        elif kind == "game" and isinstance(body.get("game"), dict):
            facts = packet_for_game(body["game"], season, revision)
            desk = desk or "reporter"
        elif kind == "moves" and isinstance(body.get("moves"), list):
            facts = packet_for_moves(body["moves"], season, revision, body.get("pid"))
            desk = desk or "insider"
        else:
            return JSONResponse({"ok": False, "error": "Need an angle or a confirmed event"}, status_code=400)
        if not journalists.journalist(desk):
            return JSONResponse({"ok": False, "error": "Unknown desk"}, status_code=400)
        store = editorial.EditorialStore()
        row = await editorial.generate_for_facts(desk, facts, store=store if store.db.configured else None)
        row = json.loads(json.dumps(row, default=str))
        return JSONResponse({"ok": True, "article": row, "duplicate": bool(row.get("duplicate"))})
    except Exception:
        log.exception("editorial HTTP generate failed")
        return JSONResponse({"ok": False, "error": "Generation failed"}, status_code=500)


def routes():
    return [
        Route("/editorial/health", health, methods=["GET"]),
        Route("/editorial/generate", generate, methods=["POST"]),
    ]


def install(app) -> None:
    existing = getattr(app, "routes", None)
    if existing is None:
        return
    for route in routes():
        existing.insert(0, route)
