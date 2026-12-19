"""Admin-only review for website gamertag requests; no LLM or league writes."""
from __future__ import annotations

import logging
from uuid import UUID

import discord

from .postgres_state import PostgresState
from .state import StateError

log = logging.getLogger(__name__)


async def pending_requests(state, limit=12):
    async with state.connection("my_pact_link_requests") as db:
        cur = await db.execute(
            "SELECT request_id,discord_id,gamertag FROM pact_private.my_pact_link_requests "
            "WHERE status='pending' ORDER BY requested_at,request_id LIMIT %s", (limit,))
        return await cur.fetchall()


async def pending_request(state, request_id):
    async with state.connection("my_pact_link_requests") as db:
        cur = await db.execute(
            "SELECT discord_id,gamertag FROM pact_private.my_pact_link_requests "
            "WHERE status='pending' AND request_id=%s", (request_id,))
        return await cur.fetchone()


async def review_request(state, request_id, approve, admin_id, canonical=None):
    async with state.connection("my_pact_link_requests", "write") as db:
        cur = await db.execute(
            "SELECT pact_private.review_my_pact_link(%s,%s,%s,%s)",
            (request_id, approve, str(admin_id), canonical))
        return (await cur.fetchone())[0]


def setup(tree, guild, asker, league):
    state = getattr(getattr(asker, "agent", None), "state", None)
    # The feature uses the same private database as PactBot identity state.
    if not isinstance(state, PostgresState):
        return

    @tree.command(name="my-pact-requests", description="Review pending website gamertag links (admin)", guild=guild)
    async def requests(inter: discord.Interaction):
        if not asker.ok(inter.user):
            await inter.response.send_message("League admins only.", ephemeral=True)
            return
        await inter.response.defer(ephemeral=True)
        try:
            rows = await pending_requests(state)
        except StateError:
            await inter.followup.send("My Pact request storage is unavailable. Try again later.", ephemeral=True)
            return
        if not rows:
            await inter.followup.send("No pending My Pact link requests.", ephemeral=True)
            return
        lines = ["Pending links — confirm the Discord member's gamertag before approving."]
        for rid, did, tag in rows:
            safe = discord.utils.escape_markdown(discord.utils.escape_mentions(tag))
            lines.append(f"<@{did}> → **{safe}** · `{rid}`")
        lines.append("Use /my-pact-review with the request ID and approve True or False.")
        await inter.followup.send("\n".join(lines), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @tree.command(name="my-pact-review", description="Approve or decline a website gamertag link (admin)", guild=guild)
    async def review(inter: discord.Interaction, request_id: str, approve: bool):
        if not asker.ok(inter.user):
            await inter.response.send_message("League admins only.", ephemeral=True)
            return
        try:
            rid = UUID(request_id.strip())
        except ValueError:
            await inter.response.send_message("Use a request ID from /my-pact-requests.", ephemeral=True)
            return
        await inter.response.defer(ephemeral=True)
        try:
            row = await pending_request(state, rid)
            if row is None:
                await inter.followup.send("That request is no longer pending. Check /my-pact-requests.", ephemeral=True)
                return
            did, tag = row
            canonical = None
            if approve:
                if inter.guild is None or not did.isdigit():
                    await inter.followup.send("Cannot verify the request's Discord member.", ephemeral=True)
                    return
                try:
                    await inter.guild.fetch_member(int(did))
                except discord.HTTPException:
                    await inter.followup.send("Couldn't verify this member in the server. No changes made.", ephemeral=True)
                    return
                # Preserve the exact roster spelling if it exists. New gamertags
                # are allowed when the commissioner explicitly confirms them.
                league.maybe_refresh()
                canonical = next((p for p in league.all_players() if p.casefold() == tag.casefold()), tag)
            outcome = await review_request(state, rid, approve, inter.user.id, canonical)
        except StateError:
            await inter.followup.send("My Pact request storage is unavailable. Try again later.", ephemeral=True)
            return
        messages = {
            "approved": "Verified. Their next My Pact refresh will pick up the gamertag.",
            "declined": "Request declined. No identity was changed.",
            "conflict": "A different account or verified gamertag is already linked. Resolve the existing link first.",
            "not_pending": "That request changed or was already reviewed. Check /my-pact-requests.",
            "identity_changed": "The Discord identity changed. Ask the member to sign in and submit again.",
        }
        await inter.followup.send(messages.get(outcome, "Unable to review this request. No changes made."), ephemeral=True)
