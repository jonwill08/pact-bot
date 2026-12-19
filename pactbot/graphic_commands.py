"""Admin-only /graphic preview. Does not post to the league."""

from __future__ import annotations

import io
import logging

import discord
from discord import app_commands

from .find_missing import is_admin
from .graphics.payloads import ranking_payload
from .graphics.templates import render_png
from .graphics_post import payload_for_game, payload_for_move
from . import rankings as R

log = logging.getLogger("pactbot.graphics.cmd")

KINDS = [
    "game", "signing", "trade", "resign", "extension", "release", "option",
    "power", "mvp", "dpoy", "stock", "fraud", "awards", "championship",
]


def setup(tree: app_commands.CommandTree, league, guild: discord.Object) -> None:
    choices = [app_commands.Choice(name=k, value=k) for k in KINDS]

    @tree.command(name="graphic", description="Admin only: preview a Pact Network graphic (not posted)", guild=guild)
    @app_commands.describe(kind="Graphic type", season="Season number", query="Game label, gamertag, or team")
    @app_commands.choices(kind=choices)
    async def graphic_cmd(inter: discord.Interaction, kind: str, season: str | None = None, query: str | None = None):
        if not is_admin(inter.user):
            await inter.response.send_message("League admins only.", ephemeral=True)
            return
        await inter.response.defer(ephemeral=True)
        league.maybe_refresh()
        s = season or league.current
        try:
            payload = _payload(league, kind, s, query or "")
            raw = render_png(payload, "poster")
        except ValueError as e:
            await inter.followup.send(str(e)[:300], ephemeral=True)
            return
        except Exception:
            log.exception("/graphic failed")
            await inter.followup.send("Could not render that graphic. Nothing was posted.", ephemeral=True)
            return
        file = discord.File(io.BytesIO(raw), filename="pact-preview.png")
        await inter.followup.send(f"Preview only. Auto-announce is off unless GRAPHICS_ANNOUNCE=1.", file=file, ephemeral=True)

    def _payload(league, kind: str, s: str, query: str) -> dict:
        games = league.games(s)
        logged = sum(1 for g in games if not g.get("playoff"))
        if kind in ("game", "championship"):
            g = league.find_game(query, s) if query else None
            if g is None and games:
                g = next((x for x in reversed(games) if kind != "championship" or x.get("playoff")), games[-1])
            if not g:
                raise ValueError("No verified game in that season.")
            payload = payload_for_game(g, s, logged)
            if kind == "championship":
                payload["kind"] = "championship"
            return payload
        if kind in ("signing", "trade", "resign", "extension", "release", "option"):
            name = league.resolve(query) if query else None
            team = league.current_team(name) if name else None
            if not name or not team:
                raise ValueError("Need a verified gamertag on a posted roster. Contract years are shown only when they are already in a confirmed note.")
            tx_kind = {
                "signing": "Signed", "trade": "Trade", "resign": "Re-signed",
                "extension": "Extension", "release": "Released", "option": "Option",
            }[kind]
            return payload_for_move({"type": tx_kind, "team": team, "who": [name], "note": ""}, s)
        if kind == "power":
            board = R.build_board(league, s)
            if not board.get("started"):
                raise ValueError(board.get("reason") or "Need logged games.")
            return ranking_payload({**board, "title": "Power Rankings"}, variant="power")
        if kind == "stock":
            board = R.stock_board(league, s)
            if not board.get("ready"):
                raise ValueError(board.get("reason") or "Need logged games.")
            return ranking_payload({**board, "games": logged, "title": "Stock Up / Stock Down"}, variant="stock")
        if kind == "fraud":
            col = R.fraud_items(league, s)
            if not col.get("ready"):
                raise ValueError(col.get("reason") or "Need logged games.")
            return ranking_payload({**col, "games": logged, "title": "Fraud Watch", "rows": col.get("items") or []}, variant="fraud")
        if kind in ("mvp", "dpoy", "awards"):
            return _awards(league, s, kind, logged)
        raise ValueError("Unknown graphic type")

    def _awards(league, s, kind, logged):
        data = league.season(s)
        players = [p for p in (data.get("players") or []) if (p.get("gp") or 0) >= league.qualify(s)]
        if kind == "awards":
            rows = []
            for a in data.get("awards") or []:
                for name in a.get("players") or []:
                    rows.append({"name": name, "value": a.get("award") or a.get("name") or "Award"})
            if not rows:
                raise ValueError("No official awards recorded for that season.")
            return ranking_payload({"season": s, "started": True, "games": logged, "title": "Official Awards", "rows": rows}, variant="awards")
        if kind == "mvp":
            ranked = sorted(players, key=lambda p: -(p.get("gs") or 0))[:8]
            rows = [{"name": p["player"], "team": p.get("team") or "", "rank": i, "value": f"{p.get('gs') or 0:.1f}"} for i, p in enumerate(ranked, 1)]
            return ranking_payload({"season": s, "started": True, "games": logged, "title": "MVP Ladder", "rows": rows}, variant="mvp")
        ranked = sorted(players, key=lambda p: -((p.get("stl") or 0) + (p.get("blk") or 0) + 0.25 * (p.get("reb") or 0)))[:8]
        rows = [{"name": p["player"], "team": p.get("team") or "", "rank": i, "value": f"{(p.get('stl') or 0)+(p.get('blk') or 0):.1f}"} for i, p in enumerate(ranked, 1)]
        return ranking_payload({"season": s, "started": True, "games": logged, "title": "DPOY Ladder", "rows": rows}, variant="dpoy")
