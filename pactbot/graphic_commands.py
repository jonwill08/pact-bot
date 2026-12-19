"""Admin-only previews, always backed by saved games or committed moves."""
from __future__ import annotations
import asyncio
import io
import logging
import discord
from discord import app_commands
from .find_missing import is_admin
from .graphics.payloads import ranking_payload, game_payload
from .graphics.templates import render_png
from .graphics_post import payload_for_game, payload_for_move

log = logging.getLogger("pactbot.graphics.cmd")
TX_TYPES = {"signing":{"signed","sign"}, "trade":{"trade"}, "resign":{"re-signed","resign","re-sign"}, "extension":{"extension","extended"}, "release":{"released","waived","cut","release"}, "option":{"option","option exercised"}}
KINDS = ["game", *TX_TYPES, "power","mvp","dpoy","stock","fraud","awards","championship"]

def select_move(rows, kind, query):
    q = query.strip().casefold()
    if not q:
        raise ValueError("Enter the exact gamertag or transaction ID.")
    matches = [r for r in rows if str(r.get("type","")).casefold() in TX_TYPES[kind] and
               (q == str(r.get("id","")).casefold() or q in [str(n).casefold() for n in r.get("who",[])])]
    if len(matches) != 1:
        raise ValueError("No unique confirmed move matches. Use an exact gamertag or transaction ID; ambiguous matches are not rendered.")
    return matches[0]

def select_game(games, query):
    if not query:
        return games[-1] if games else None
    q=query.strip().casefold()
    matches=[g for g in games if q in (str(g.get("key","")).casefold(),str(g.get("id","")),str(g.get("label","")).casefold())]
    if len(matches)!=1:
        raise ValueError("No unique verified game matches. Use its game key or numeric ID.")
    return matches[0]

def payload_for_preview(league, kind, s, query="", moves=None):
    games=league.games(s)
    logged=sum(not g.get("playoff") for g in games)
    data=league.season(s)
    canonical=(league.raw.get("graphics_data") or {}).get(s) or {}
    if kind=="game":
        g=select_game(games,query)
        if not g: raise ValueError("No verified game in that season.")
        return payload_for_game(g,s,logged)
    if kind=="championship":
        champion=data.get("champion")
        finals=next((r for r in data.get("series",[]) if r.get("round","").split(" · ")[0].lower() in ("final","finals")),None)
        if not champion or not finals or not finals.get("keys"):
            raise ValueError("No official champion and deciding Finals game recorded.")
        g=select_game(games,finals["keys"][-1])
        if query and select_game(games,query)!=g:
            raise ValueError("That game is not the recorded championship clincher.")
        a,b=g["sides"]
        if a["pts"]==b["pts"] or max((a,b),key=lambda x:x["pts"])["team"]!=champion:
            raise ValueError("The official champion and deciding game do not agree.")
        return game_payload(g,season=s,games_logged=logged,series=finals,championship=True)
    if kind in TX_TYPES:
        return payload_for_move(select_move(moves if moves is not None else canonical.get("transactions",[]),kind,query),s)
    if kind in ("mvp","dpoy","power","stock","fraud"):
        board=canonical.get("boards",{}).get(kind)
        if not board or board.get("games")!=logged:
            raise ValueError("The latest verified board is not published yet.")
        return ranking_payload(board,variant=kind)
    if kind=="awards":
        rows=[{"name":name,"value":a["award"]} for a in data.get("awards",[]) for name in (a.get("players") or ([a["team"]] if a.get("team") else []))]
        if not rows: raise ValueError("No official awards recorded for that season.")
        return ranking_payload({"season":s,"started":True,"games":logged,"title":"Official Awards","rows":rows},variant=kind)
    raise ValueError("Unknown graphic type.")

def setup(tree, league, guild):
    @tree.command(name="graphic",description="Admin only: preview a Pact Network graphic (not posted)",guild=guild)
    @app_commands.describe(kind="Graphic type",season="Season number",query="Exact game key or gamertag / transaction ID")
    @app_commands.choices(kind=[app_commands.Choice(name=k,value=k) for k in KINDS])
    async def graphic_cmd(inter:discord.Interaction,kind:str,season:str|None=None,query:str|None=None):
        if not is_admin(inter.user):
            await inter.response.send_message("League admins only.",ephemeral=True)
            return
        await inter.response.defer(ephemeral=True)
        try:
            await asyncio.to_thread(league.maybe_refresh)
            s=(season or (league.recording if kind in TX_TYPES else league.current)).lower().removeprefix("s")
            if s not in league.seasons(): raise ValueError("Unknown season.")
            moves=None
            if kind in TX_TYPES:
                from .league_moves_db import database_moves_enabled,league_database_url,league_season,load_sheet
                if database_moves_enabled() and "s"+s==league_season():
                    sheet=await load_sheet(league_database_url(),"s"+s)
                    if sheet is None: raise ValueError("The committed transaction log is unavailable.")
                    # The imported database includes historical rows. Do not relabel older moves S4.
                    historical = {(str(r.get("d")),str(r.get("team")),str(r.get("type"))) for sk,info in (league.raw.get("graphics_data") or {}).items() if sk != s for r in info.get("transactions",[])}
                    if not league.raw.get("graphics_data"):
                        raise ValueError("Wait for the verified graphics data feed before previewing live moves.")
                    moves=[r for r in sheet["TX"] if (str(r.get("d")),str(r.get("team")),str(r.get("type"))) not in historical]
            payload=payload_for_preview(league,kind,s,query or "",moves)
            raw=await asyncio.to_thread(render_png,payload,"poster")
        except ValueError as e:
            await inter.followup.send(str(e)[:300],ephemeral=True)
            return
        except Exception:
            log.exception("/graphic failed")
            await inter.followup.send("Could not render that graphic. Nothing was posted.",ephemeral=True)
            return
        await inter.followup.send("Preview only.",file=discord.File(io.BytesIO(raw),filename="pact-preview.png"),ephemeral=True)
