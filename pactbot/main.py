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
    site = env("SITE_URL", "")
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
    commands.setup(tree, league, guild, site)

    from .ask import Asker
    asker = Asker(client, league)
    if asker.enabled:
        log.info("@mention answers on for %d user(s), model %s", len(asker.allowed) + len(asker.allowed_names), asker.model)
    else:
        log.info("@mention answers off (set ANTHROPIC_API_KEY and ALLOWED_USERNAMES or ALLOWED_USER_IDS to turn on)")

    @client.event
    async def on_message(message: discord.Message):
        if asker.enabled:
            await asker.handle(message)

    @client.event
    async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
        if asker.enabled:
            await asker.agent.on_reaction(payload, asker.ok)

    @client.event
    async def on_ready():
        synced = await tree.sync(guild=guild)
        log.info("Logged in as %s; synced %d slash commands", client.user, len(synced))

    tasks = [client.start(token)]
    if secret:
        from .mcp_server import build
        mcp = build(client, guild_id, league, secret, categories)
        app = mcp.streamable_http_app()
        server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="info"))
        tasks.append(server.serve())
        log.info("MCP connector on port %d at /<MCP_SECRET>/mcp", port)
    else:
        log.info("MCP_SECRET not set: running the bot only, no connector")
    await asyncio.gather(*tasks)


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
