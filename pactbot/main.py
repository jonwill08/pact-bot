"""Runs the Discord bot (slash commands) and, if MCP_SECRET is set, the MCP connector, in one process."""
from __future__ import annotations

import asyncio
import logging
import os

import discord
import uvicorn
from discord import app_commands

from . import commands
from .data import League
from .state import StateError

log = logging.getLogger("pactbot")


def env(name: str, default: str | None = None, required: bool = False) -> str | None:
    v = os.environ.get(name, default)
    if required and not v:
        raise SystemExit(f"Missing environment variable {name}. See README.md.")
    return v


async def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    token = env("DISCORD_TOKEN", required=True)
    guild_id = int(env("GUILD_ID", required=True))
    site = env("SITE_URL", "") or ((env("LEAGUE_DATA_URL", "") or "").rsplit("/", 1)[0] + "/" if env("LEAGUE_DATA_URL") else "")
    secret = env("MCP_SECRET")
    port = int(env("PORT", "8000"))
    categories = [c.strip() for c in (env("MCP_CATEGORIES", "") or "").split(",") if c.strip()]

    league = League(url=env("LEAGUE_DATA_URL"))
    league.load()
    log.info("Loaded %s from %s", league.name, league.source)

    intents = discord.Intents.default()
    intents.message_content = True  # needed so the connector can read message text
    client = discord.Client(intents=intents)
    tree = app_commands.CommandTree(client)
    guild = discord.Object(id=guild_id)
    from .ask import Asker
    asker = Asker(client, league)
    commands.setup(tree, league, guild, site, asker.agent.ids)
    from . import link_requests
    link_requests.setup(tree, guild, asker, league)
    if asker.enabled:
        ai, grok = asker.agent.ai, asker.banter.cfg
        log.info("@mention answers on (admins only), %d admin(s). League work: %s. Jokes: %s.",
                 len(asker.allowed) + len(asker.allowed_names), f"Claude {ai.model}" if ai.enabled else "off",
                 f"Grok {grok.model}" if grok.enabled else "stock lines, Grok is off")
        if env("AI_PROVIDER"):
            log.warning("AI_PROVIDER is no longer used: Claude does league work and Grok does jokes. AI_OFF switches either off")
    else:
        log.info("@mention answers and approvals off (set ALLOWED_USERNAMES or ALLOWED_USER_IDS to turn on)")

    watcher = media = None
    if asker.enabled:
        from .transactions import Watcher, setup as tx_setup, watching
        watcher = Watcher(asker.agent, asker.ok)
        tx_setup(tree, guild, watcher)
        log.info("#transactions watcher %s", "on" if watching() else "off (TRANSACTIONS_WATCH=0)")

        from . import media as media_questions
        media = media_questions.setup(tree, client, guild, asker, league)

    from . import game_center_ui
    game_center = game_center_ui.setup(tree, client, guild, asker, league, site)
    log.info("Game Center %s", "on" if game_center else "off (GAME_CENTER is not 1)")
    log.info("Game Night %s", "on" if game_center and game_center.night else "off (GAME_NIGHT_CHANNEL is not set)")

    @client.event
    async def on_message(message: discord.Message):
        if not asker.enabled:
            return
        if watcher is not None:
            try:
                if await watcher.on_message(message):
                    return
            except Exception:
                log.exception("transactions watcher failed")
        if media is not None:
            try:
                if await media.nudge(message):
                    return
            except Exception:
                log.exception("media questions reply failed")
        await asker.handle(message)

    @client.event
    async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
        if asker.enabled:
            await asker.agent.on_reaction(payload, asker.ok)

    from .agent import today_et
    from .digest import build_digest
    from . import find_missing
    find_missing.setup(tree, league, guild, asker)
    from . import editorial_commands
    editorial_commands.setup(tree, guild)
    from . import graphic_commands
    graphic_commands.setup(tree, league, guild)

    @tree.command(name="digest", description="Preview this week's league digest (only you see it)", guild=guild)
    async def digest_cmd(interaction: discord.Interaction):
        league.maybe_refresh()
        text = build_digest(league.raw, today_et(), site) or "No games were played in the last 7 days."
        await interaction.response.send_message(text, ephemeral=True)

    async def digest_loop():
        """Posts the digest once every Sunday evening (Eastern) to DIGEST_CHANNEL_ID."""
        chan = int(env("DIGEST_CHANNEL_ID", "0") or 0)
        hour = int(env("DIGEST_HOUR", "20") or 20)
        if not chan:
            log.info("DIGEST_CHANNEL_ID not set: weekly digest won't auto-post (/digest still previews it)")
            return
        from datetime import datetime
        from zoneinfo import ZoneInfo
        await client.wait_until_ready()
        posted = ""
        while not client.is_closed():
            try:
                now = datetime.now(ZoneInfo("America/New_York"))
                key = now.date().isoformat()
                if now.weekday() == 6 and now.hour >= hour and posted != key:
                    try:
                        state = await asker.agent.get_state("digest.json") if asker.enabled else {}
                    except StateError:
                        # Can't tell whether it already went out: skip this round rather than risk a double post.
                        log.warning("weekly digest skipped: private storage unavailable")
                        await asyncio.sleep(600)
                        continue
                    if state.get("last") == key:
                        posted = key
                    else:
                        league.load()
                        text = build_digest(league.raw, now.date(), site)
                        if text:
                            ch = client.get_channel(chan) or await client.fetch_channel(chan)
                            await ch.send(text, allowed_mentions=discord.AllowedMentions.none())
                            log.info("Posted the weekly digest to %s", chan)
                        posted = key
                        if asker.enabled:
                            await asker.agent.put_state("digest.json", {"last": key}, "PactBot weekly digest posted")
            except Exception:
                log.exception("weekly digest failed")
            await asyncio.sleep(600)

    async def league_sheet_loop():
        """With database moves on, league.json never sees approved moves. Keep answers on the database's sheet."""
        from .league_moves_db import database_moves_enabled, refresh_agent_sheet
        while database_moves_enabled():
            await refresh_agent_sheet(asker.agent)
            await asyncio.sleep(300)

    @client.event
    async def on_ready():
        synced = await tree.sync(guild=guild)
        log.info("Logged in as %s; synced %d slash commands", client.user, len(synced))
        if asker.enabled:
            await asker.agent.catch_up_reactions(asker.ok)
        if media is not None:
            try:
                await media.load()  # so the Answer button opens its form without waiting on the database
                await media.resume()
            except StateError:
                log.warning("media questions not loaded yet; they load on first use")

    from .llm import check_claude
    tasks = [client.start(token), check_claude(asker.agent.ai), digest_loop(), league_sheet_loop()]
    if game_center is not None:
        tasks.append(game_center.loop())
    from .editorial_http import install
    if secret:
        from .mcp_server import build
        mcp = build(client, guild_id, league, secret, categories)
        app = mcp.streamable_http_app()
        install(app)
        log.info("MCP connector on port %d at /<MCP_SECRET>/mcp", port)
    else:
        from starlette.applications import Starlette
        app = Starlette()
        install(app)
        log.info("MCP_SECRET not set: editorial HTTP only on port %d", port)
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="info"))
    tasks.append(server.serve())
    await asyncio.gather(*tasks)


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()

