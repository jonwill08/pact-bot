"""Admin-only review for website gamertag requests; no LLM or league writes."""
from __future__ import annotations

import asyncio

import discord

from .media import is_player
from .postgres_state import PostgresState
from .state import StateError

STORAGE_DOWN = "My Pact request storage is unavailable. Try again later."
QUIET = discord.AllowedMentions.none()


async def pending_requests(state):
    async with state.connection("my_pact_link_requests") as db:
        cur = await db.execute(
            "SELECT request_id,discord_id,gamertag FROM pact_private.my_pact_link_requests "
            "WHERE status='pending' ORDER BY requested_at,request_id")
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


# What the list says once a request has been answered. These lose their buttons.
SETTLED = {
    "approved": "✅ Approved. They'll see it when they press Refresh account in My Pact.",
    "declined": "❌ Rejected. No link was changed.",
    "not_pending": "This request changed or was already reviewed.",
}
# These are still waiting, so the buttons stay.
STUCK = {
    "conflict": "⚠️ That gamertag or Discord account is already linked to someone else. Fix that link first, or reject this.",
    "identity_changed": "⚠️ Their Discord sign-in changed. Ask them to sign in and send it again.",
}


async def decide(state, league, guild, request_id, approve, admin_id) -> tuple[bool, str]:
    """Answer one request. Returns (settled, what to tell the admin). Raises StateError when storage is down."""
    row = await pending_request(state, request_id)
    if row is None:
        return True, SETTLED["not_pending"]
    did, tag = row
    canonical = None
    if approve:
        if guild is None or not did.isdigit():
            return False, "⚠️ Couldn't check this Discord member. Nothing was changed."
        try:
            await guild.fetch_member(int(did))
        except discord.NotFound:
            return False, "⚠️ This person isn't in the server, so they can't be approved."
        except discord.HTTPException:
            return False, "⚠️ Couldn't check this Discord member. Nothing was changed, so try again."
        # Preserve the exact roster spelling if it exists. New gamertags
        # are allowed when the commissioner explicitly confirms them.
        league.maybe_refresh()
        canonical = spelling(league, tag)
    outcome = await review_request(state, request_id, approve, admin_id, canonical)
    if outcome in SETTLED:
        return True, SETTLED[outcome]
    return False, STUCK.get(outcome, "⚠️ Couldn't review this request. Nothing was changed.")


def spelling(league, tag: str) -> str:
    return next((p for p in league.all_players() if p.casefold() == tag.casefold()), tag)


PER_MESSAGE = 5  # Discord allows five rows of buttons on a message, and each request gets its own row


class RequestPanel(discord.ui.View):
    """Up to five requests, each with its own Approve and Reject. Seen only by the admin who ran the command.

    There's no time limit: every press brings a fresh token to edit the message with. A bot restart does end it.
    """

    def __init__(self, state, league, is_admin, rows, first: int):
        super().__init__(timeout=None)
        self.state, self.league, self.is_admin = state, league, is_admin
        self.lock = asyncio.Lock()  # quick presses on one message are answered one at a time, so no edit undoes another
        self.requests = [{"n": n, "id": rid, "discord_id": did, "tag": tag, "known": is_player(league, spelling(league, tag)),
                          "settled": False, "note": ""} for n, (rid, did, tag) in enumerate(rows, first)]
        self.draw()

    def draw(self) -> None:
        self.clear_items()
        for row, r in enumerate(self.requests):
            if not r["settled"]:
                self.add_item(ReviewButton(r, True, row))
                self.add_item(ReviewButton(r, False, row))

    def text(self) -> str:
        lines = []
        for r in self.requests:
            tag = discord.utils.escape_markdown(discord.utils.escape_mentions(r["tag"]))
            lines.append(f"**{r['n']}.** <@{r['discord_id']}> wants **{tag}**" + ("" if r["known"] else " (not in the league data yet)"))
            if r["note"]:
                lines.append(r["note"])
        return "\n".join(lines)

    async def pressed(self, inter: discord.Interaction, r: dict, approve: bool) -> None:
        if not self.is_admin(inter.user):
            await inter.response.send_message("League admins only.", ephemeral=True)
            return
        await inter.response.defer()
        async with self.lock:
            if r["settled"]:
                return
            try:
                r["settled"], r["note"] = await decide(self.state, self.league, inter.guild, r["id"], approve, inter.user.id)
            except StateError:
                await inter.followup.send(STORAGE_DOWN, ephemeral=True)
                return
            self.draw()
            await inter.edit_original_response(content=self.text(), view=self, allowed_mentions=QUIET)


class ReviewButton(discord.ui.Button):
    def __init__(self, request: dict, approve: bool, row: int):
        super().__init__(label=f"Approve {request['tag']}" if approve else "Reject", row=row,
                         style=discord.ButtonStyle.success if approve else discord.ButtonStyle.danger)
        self.request, self.approve = request, approve

    async def callback(self, inter: discord.Interaction) -> None:
        await self.view.pressed(inter, self.request, self.approve)


def setup(tree, guild, asker, league):
    state = getattr(getattr(asker, "agent", None), "state", None)
    # The feature uses the same private database as PactBot identity state.
    if not isinstance(state, PostgresState):
        return

    @tree.command(name="my-pact-requests", description="Approve or reject website gamertag links (admin)", guild=guild)
    async def requests(inter: discord.Interaction):
        if not asker.ok(inter.user):
            await inter.response.send_message("League admins only.", ephemeral=True)
            return
        await inter.response.defer(ephemeral=True)
        try:
            rows = await pending_requests(state)
        except StateError:
            await inter.followup.send(STORAGE_DOWN, ephemeral=True)
            return
        if not rows:
            await inter.followup.send("No gamertag requests are waiting.", ephemeral=True)
            return
        league.maybe_refresh()
        count = "1 gamertag request is" if len(rows) == 1 else f"{len(rows)} gamertag requests are"
        await inter.followup.send(f"**{count} waiting.** Make sure each Discord member really is that player before you approve. "
                                  "If a button stops working, run this command again.", ephemeral=True)
        for i in range(0, len(rows), PER_MESSAGE):
            panel = RequestPanel(state, league, asker.ok, rows[i:i + PER_MESSAGE], i + 1)
            await inter.followup.send(panel.text(), view=panel, ephemeral=True, allowed_mentions=QUIET)
