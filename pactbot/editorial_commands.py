"""Admin slash commands for editorial generate, list, publish, and retract."""
from __future__ import annotations

import logging

import discord
from discord import app_commands

from . import editorial, journalists
from .find_missing import is_admin

log = logging.getLogger("pactbot.editorial.commands")

ANGLES = [
    "algorithm-repeat",
    "ivflight-trade",
    "remaining-free-agents",
    "roster-construction",
    "most-to-prove",
]


def setup(tree: app_commands.CommandTree, guild: discord.Object) -> None:
    desks = [app_commands.Choice(name=j["title"], value=j["desk"]) for j in journalists.JOURNALISTS]
    angles = [app_commands.Choice(name=a.replace("-", " "), value=a) for a in ANGLES]

    @tree.command(name="editorial-generate", description="Draft a reviewable Pact Network column (admin)", guild=guild)
    @app_commands.describe(angle="Season 4 offseason angle", desk="Journalist desk")
    @app_commands.choices(angle=angles, desk=desks)
    async def generate_cmd(inter: discord.Interaction, angle: str, desk: str | None = None):
        if not is_admin(inter.user):
            await inter.response.send_message("League admins only.", ephemeral=True)
            return
        await inter.response.defer(ephemeral=True)
        try:
            from .editorial_facts import season4_offseason_packets
            src = editorial.load_s4_source()
            packets = {p["angle"]: p for p in season4_offseason_packets(src.get("TX") or [], src.get("CONTRACTS4") or [], src.get("FREE_AGENTS") or [])}
            facts = packets.get(angle)
            if not facts:
                await inter.followup.send("Unknown angle.", ephemeral=True)
                return
            desk = desk or {
                "algorithm-repeat": "historian",
                "ivflight-trade": "insider",
                "remaining-free-agents": "insider",
                "roster-construction": "analyst",
                "most-to-prove": "hater",
            }.get(angle, "reporter")
            store = editorial.EditorialStore()
            row = await editorial.generate_for_facts(desk, facts, store=store if store.db.configured else None)
            extra = " (already stored)" if row.get("duplicate") else ""
            await inter.followup.send(
                f"Drafted for review{extra} (auto-publish is off):\n**{row['headline']}** · {row['desk']} · `{row['slug']}` · {row['status']}",
                ephemeral=True,
            )
        except Exception:
            log.exception("editorial-generate failed")
            await inter.followup.send("Generation failed. The bot is still running.", ephemeral=True)

    @tree.command(name="editorial-publish", description="Publish a reviewed column (admin)", guild=guild)
    @app_commands.describe(slug="Article slug")
    async def publish_cmd(inter: discord.Interaction, slug: str):
        if not is_admin(inter.user):
            await inter.response.send_message("League admins only.", ephemeral=True)
            return
        await inter.response.defer(ephemeral=True)
        store = editorial.EditorialStore()
        if not store.db.configured:
            await inter.followup.send("Database is not configured.", ephemeral=True)
            return
        try:
            ok = await store.set_status(slug.strip(), "published")
            await inter.followup.send("Published." if ok else "Could not publish that slug.", ephemeral=True)
        except Exception:
            log.exception("editorial-publish failed")
            await inter.followup.send("Publish failed.", ephemeral=True)

    @tree.command(name="editorial-retract", description="Retract a published column (admin)", guild=guild)
    @app_commands.describe(slug="Article slug")
    async def retract_cmd(inter: discord.Interaction, slug: str):
        if not is_admin(inter.user):
            await inter.response.send_message("League admins only.", ephemeral=True)
            return
        await inter.response.defer(ephemeral=True)
        store = editorial.EditorialStore()
        if not store.db.configured:
            await inter.followup.send("Database is not configured.", ephemeral=True)
            return
        try:
            ok = await store.set_status(slug.strip(), "retracted")
            await inter.followup.send("Retracted." if ok else "Could not retract that slug.", ephemeral=True)
        except Exception:
            log.exception("editorial-retract failed")
            await inter.followup.send("Retract failed.", ephemeral=True)
