"""Admin HTTP for editorial generate. Publish/retract stay on Supabase RPCs. No AI keys leave this process."""
from __future__ import annotations

import logging
import os
from urllib.parse import urlsplit

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import editorial, journalists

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


async def _generate(request: Request):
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
    if set(body) - {"angle", "desk"} or angle not in editorial.DEFAULT_DESKS:
        return JSONResponse({"ok": False, "error": "Select a verified offseason angle"}, status_code=400)
    desk = desk or editorial.DEFAULT_DESKS[angle]
    if desk not in journalists.DESKS:
        return JSONResponse({"ok": False, "error": "Unknown desk"}, status_code=400)
    try:
        facts = await editorial.current_offseason_facts(angle)
        row = await editorial.generate_for_facts(desk, facts, store=editorial.EditorialStore(), require_ai=True)
        return JSONResponse({"ok": True, "slug": row["slug"], "duplicate": bool(row.get("duplicate"))})
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)[:300]}, status_code=400)
    except Exception:
        log.exception("editorial HTTP generate failed")
        return JSONResponse({"ok": False, "error": "Generation failed"}, status_code=500)


def _allowed_origin(request):
    site = urlsplit(os.environ.get("SITE_URL") or os.environ.get("LEAGUE_DATA_URL") or "")
    expected = f"{site.scheme}://{site.netloc}"
    return expected if site.scheme == "https" and request.headers.get("origin") == expected else None


async def generate(request: Request):
    origin = _allowed_origin(request)
    if request.headers.get("origin") and not origin:
        return JSONResponse({"ok": False, "error": "Origin not allowed"}, status_code=403)
    if request.method == "OPTIONS":
        response = JSONResponse({})
    else:
        response = await _generate(request)
    if origin:
        response.headers.update({"Access-Control-Allow-Origin": origin,
                                 "Access-Control-Allow-Methods": "POST, OPTIONS",
                                 "Access-Control-Allow-Headers": "Authorization, Content-Type",
                                 "Vary": "Origin"})
    return response


def routes():
    return [
        Route("/editorial/health", health, methods=["GET"]),
        Route("/editorial/generate", generate, methods=["POST", "OPTIONS"]),
    ]


def install(app) -> None:
    existing = getattr(app, "routes", None)
    if existing is None:
        return
    for route in routes():
        existing.insert(0, route)
