"""Read-only MCP connector so Claude can read league channels and box score images.

Served over streamable HTTP at /<MCP_SECRET>/mcp. The secret path is the access control:
claude.ai custom connectors connect by URL, so keep the full URL private.
"""
from __future__ import annotations

import datetime as dt
from urllib.parse import urlparse

import discord
import httpx
from mcp.server.fastmcp import FastMCP, Image

from .data import League

DISCORD_MEDIA_HOSTS = {"cdn.discordapp.com", "media.discordapp.net"}
MAX_IMAGE_BYTES = 8 * 1024 * 1024


def build(client: discord.Client, guild_id: int, league: League, secret: str,
          allowed_categories: list[str] | None = None) -> FastMCP:
    mcp = FastMCP(
        "pact-league",
        instructions=("Read-only access to the Pact Elite Basketball Discord: list channels, read messages, "
                      "and fetch box score images. Box scores are screenshots; read them with get_image."),
        streamable_http_path=f"/{secret}/mcp",
        stateless_http=True,
    )
    allowed = {c.lower() for c in (allowed_categories or [])}

    def guild() -> discord.Guild:
        g = client.get_guild(guild_id)
        if g is None:
            raise RuntimeError("The bot isn't in the league server yet, or hasn't finished starting.")
        return g

    def readable(ch: discord.abc.GuildChannel) -> bool:
        if not isinstance(ch, discord.TextChannel):
            return False
        if allowed and (ch.category is None or ch.category.name.lower() not in allowed):
            return False
        return ch.permissions_for(ch.guild.me).read_message_history

    def find_channel(name_or_id: str) -> discord.TextChannel:
        g = guild()
        key = name_or_id.strip().lstrip("#")
        for ch in g.text_channels:
            if (str(ch.id) == key or ch.name == key) and readable(ch):
                return ch
        raise ValueError(f"No readable channel '{name_or_id}'. Call list_channels to see the options.")

    @mcp.tool()
    async def list_channels() -> list[dict]:
        """List the text channels the bot can read, with their category."""
        return [{"id": str(ch.id), "name": ch.name, "category": ch.category.name if ch.category else None}
                for ch in guild().text_channels if readable(ch)]

    @mcp.tool()
    async def read_messages(channel: str, since: str | None = None, limit: int = 50, newest_first: bool = False) -> list[dict]:
        """Read messages from a channel (name like 'reg-box-scores' or an id).

        since: ISO date or datetime (UTC), e.g. '2026-11-07' or '2026-11-07T20:00'. Only newer messages are returned.
        limit: up to 200. Attachments include URLs you can pass to get_image.
        """
        ch = find_channel(channel)
        limit = max(1, min(int(limit), 200))
        after = None
        if since:
            after = dt.datetime.fromisoformat(since)
            if after.tzinfo is None:
                after = after.replace(tzinfo=dt.timezone.utc)
        out = []
        async for m in ch.history(limit=limit, after=after, oldest_first=not newest_first if after else None):
            out.append({
                "id": str(m.id),
                "time_utc": m.created_at.isoformat(timespec="minutes"),
                "author": m.author.display_name,
                "content": m.clean_content,
                "reply_to": str(m.reference.message_id) if m.reference and m.reference.message_id else None,
                "attachments": [{"url": a.url, "filename": a.filename, "content_type": a.content_type, "size": a.size}
                                for a in m.attachments],
                "poll": ({"question": m.poll.question,
                          "answers": [{"text": a.text, "votes": a.vote_count} for a in m.poll.answers],
                          "closed": m.poll.is_finalised()} if m.poll else None),
            })
        if not after and not newest_first:
            out.reverse()  # history() without 'after' is newest first; return oldest first by default
        return out

    @mcp.tool()
    async def get_image(url: str) -> Image:
        """Fetch a Discord image attachment (a box score screenshot) so it can be read."""
        host = urlparse(url).hostname or ""
        if host not in DISCORD_MEDIA_HOSTS:
            raise ValueError("Only Discord attachment URLs (cdn.discordapp.com, media.discordapp.net) are allowed.")
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as http:
            r = await http.get(url)
            r.raise_for_status()
        if len(r.content) > MAX_IMAGE_BYTES:
            raise ValueError("Image is larger than 8 MB.")
        ctype = r.headers.get("content-type", "image/png").split(";")[0]
        return Image(data=r.content, format=ctype.split("/")[-1] if ctype.startswith("image/") else "png")

    @mcp.tool()
    async def league_snapshot() -> dict:
        """Current league data: season, standings, rosters and how many games are recorded."""
        league.maybe_refresh()
        s = league.season()
        return {"league": league.name, "current_season": league.current, "standings": s.get("standings", []),
                "rosters": s.get("rosters", {}), "games_recorded": len(s.get("games", [])), "data_source": league.source}

    return mcp
