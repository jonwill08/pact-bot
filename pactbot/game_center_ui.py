"""Game Center in Discord: /ready, the one post per ready team, its buttons, and the admin commands.

Off unless GAME_CENTER=1. The rules live in game_center.py; this file only asks it and shows the answer. Buttons carry the
id of what they act on, so they keep working after a restart, and a stale one gets a private explanation.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import re
from uuid import UUID

import discord
from discord import app_commands

from .game_center import WINDOWS, GameCenter, Refused, plural, read_official
from .game_night import GameNight, channel_id
from .state import StateError

log = logging.getLogger("pactbot.game_center")

GOLD, GREEN, GREY = 0xE0B060, 0x3BA55D, 0x7A8594
QUIET = discord.AllowedMentions.none()
LOOP_SECONDS = 30     # how often expired posts are closed and missed edits are retried
GAMES_SECONDS = 120   # how often approved games are re-read when nobody is pressing anything
DOWN = "Game Center storage is unavailable right now, so nothing changed. Try again in a minute."
NEEDS = {"view_channel": "View Channel", "send_messages": "Send Messages", "embed_links": "Embed Links", "read_message_history": "Read Message History"}


def enabled(env=None) -> bool:
    return ((env or os.environ).get("GAME_CENTER") or "0").strip().lower() in ("1", "true", "on", "yes")


def missing_permissions(perms) -> list[str]:
    return [label for attr, label in NEEDS.items() if not getattr(perms, attr, False)]


def when(t: dt.datetime, style="t") -> str:
    """A Discord time, shown in each reader's own time zone."""
    return f"<t:{int(t.timestamp())}:{style}>"


# ---------------- the post ----------------
def result_line(k: dict, g: dict, link: str | None) -> str:
    sides = [(k["a"], g["score_a"]), (k["b"], g["score_b"])]
    text = ", ".join(f"{t} {p}" for t, p in sorted(sides, key=lambda x: -x[1]))
    return text + (f" · [Box score]({link})" if link else "")


def post_embed(v: dict, box_link=lambda game_id: None) -> discord.Embed:
    embed = _embed(v, box_link)
    if v["testing"]:
        embed.title = f"TEST · {embed.title}"
        embed.set_footer(text="This is a test. No real games are booked.")
    return embed


def _embed(v: dict, box_link) -> discord.Embed:
    k = v["booking"]
    if k:
        total, done = k["games"] - k["released"], len(k["results"])
        lines = [f"{done} of {total} results recorded" if total else "No games were played."]
        lines += [result_line(k, g, box_link(g["game_id"])) for g in k["results"]]
        if k["released"]:
            lines.append(f"{plural(k['released'])} released")
        if k["status"] == "pending" and done < total:
            lines.append("Played. Waiting for an admin to approve the box scores.")
        if k["review_note"]:
            lines.append("⚠️ A league admin needs to check this one.")
        state = {"confirmed": f"{plural(total)} confirmed", "pending": "Awaiting results", "released": "Released"}.get(k["status"], "Final")
        return discord.Embed(title=f"{k['a']} vs {k['b']} · {state}", description="\n".join(lines), color=GREY if k["status"] == "released" else GREEN)
    if v["status"] != "open":
        return discord.Embed(title=f"{v['team']} is no longer ready", description=v["closed_note"], color=GREY)
    lines = []
    for o in v["opponents"]:
        free = o["remaining"] - o["reserved"]
        lines.append(f"{o['name']} · " + (f"{plural(free)} left" if free else "") + (", " if free and o["reserved"] else "") + (f"{o['reserved']} booked" if o["reserved"] else ""))
    waiting = [c for c in v["challenges"] if c["status"] == "open"]
    if waiting:
        lines.append("")
    lines += [f"**{c['team']}** wants to play {plural(c['games'])}. {v['team']}, answer by {when(c['expires_at'])}" for c in waiting]
    last = {c["team_id"]: c for c in v["challenges"]}
    lines += [f"{c['team']}'s challenge wasn't answered in time." for c in last.values() if c["status"] == "expired"]
    return discord.Embed(title=f"{v['team']} has five · Ready until {when(v['expires_at'])}", description="\n".join(lines), color=GOLD)


ACTS = "challenge|cancel|accept|decline|played|release|password|setpw|ask1|ask2|open"


class GameButton(discord.ui.DynamicItem[discord.ui.Button], template=rf"gc:(?P<act>{ACTS}):(?P<ref>[0-9a-f-]+)"):
    """One class for every button. The custom id says what it does and to what, so nothing is kept in memory."""
    desk: "Desk"  # set by setup()

    def __init__(self, act: str, ref, label="", style=discord.ButtonStyle.secondary):
        self.act, self.ref = act, str(ref)
        super().__init__(discord.ui.Button(label=(label or act)[:80], style=style, custom_id=f"gc:{act}:{ref}"))

    @classmethod
    async def from_custom_id(cls, inter, item, match):
        return cls(match["act"], match["ref"], item.label or "", item.style)

    async def callback(self, inter: discord.Interaction) -> None:
        await self.desk.pressed(inter, self.act, self.ref)


def buttons(*items) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for x in items:
        view.add_item(x)
    return view


def post_view(v: dict, guild_id: int) -> discord.ui.View | None:
    B = discord.ButtonStyle
    k = v["booking"]
    if k:
        if k["status"] not in ("confirmed", "pending"):
            return None
        items = [] if v["testing"] else [discord.ui.Button(label="Post box scores", url=f"https://discord.com/channels/{guild_id}/{v['results_channel_id']}")]
        if k["status"] == "confirmed":
            items.append(GameButton("password", k["booking_id"], "Game password", B.primary))
            items.append(GameButton("played", k["booking_id"], "Games played"))
            if not k["review_note"]:
                items.append(GameButton("release", k["booking_id"], "Release games"))
        return buttons(*items) if items else None
    if v["status"] != "open":
        return None
    waiting = [c for c in v["challenges"] if c["status"] == "open"]
    items = []
    for c in waiting:
        who = f" {c['team']}" if len(waiting) > 1 else ""
        items += [GameButton("accept", c["challenge_id"], f"Accept{who}{' ·' if who else ''} {plural(c['games'])}", B.success),
                  GameButton("decline", c["challenge_id"], f"Decline{who}", B.danger)]
    items += [GameButton("challenge", v["ready_id"], f"Challenge {v['team']}", B.primary), GameButton("cancel", v["ready_id"], "Cancel readiness")]
    return buttons(*items)


class ReleaseForm(discord.ui.Modal, title="Release unplayed games"):
    reason = discord.ui.TextInput(label="Why?", placeholder="Both captains will see this.", min_length=3, max_length=200)

    def __init__(self, desk: "Desk", booking_id):
        super().__init__(timeout=900)
        self.desk, self.booking_id = desk, booking_id

    async def on_submit(self, inter: discord.Interaction) -> None:
        await inter.response.defer(ephemeral=True, thinking=True)
        await self.desk.answer(inter, self.desk.gc.release(inter.user.id, self.booking_id, str(self.reason)))


class PasswordForm(discord.ui.Modal, title="Game password"):
    """Asked for when a team readies up (`minutes`), or later from the booked post (`booking_id`)."""
    def __init__(self, desk: "Desk", *, minutes: int | None = None, booking_id=None):
        super().__init__(timeout=900)
        self.desk, self.minutes, self.booking_id = desk, minutes, booking_id
        self.password = discord.ui.TextInput(label="Game password (optional)" if minutes else "Game password", required=not minutes, max_length=50,
                                             placeholder="Only the captain you book sees it. You can add it later." if minutes else "Only the two captains can see it.")
        self.add_item(self.password)

    async def on_submit(self, inter: discord.Interaction) -> None:
        # Both forms open from a private message, which the answer replaces.
        await inter.response.edit_message(content="One moment…", view=None)
        who, text = inter.user.id, str(self.password)
        await self.desk.answer(inter, self.desk._open(who, self.minutes, text) if self.minutes else self.desk.gc.set_password(who, self.booking_id, text))


def shown_password(text: str) -> str:
    return f"`` {text} ``"  # double ticks, so a password with a tick in it still shows as typed


# ---------------- the bot's side ----------------
class Desk:
    def __init__(self, client, guild_id: int, asker, league, site: str):
        self.client, self.guild_id, self.asker, self.league, self.site = client, guild_id, asker, league, site.rstrip("/") + "/" if site else ""
        self.gc = GameCenter(asker.agent.state, self.site)
        self.post_lock = asyncio.Lock()
        self.games_at: float | None = None
        self.unlinked: set | None = None  # posts with a result the published site doesn't have yet
        self.tasks: set = set()
        home = channel_id()
        self.night = GameNight(asker.agent.state, league, home) if home else None
        self.last_official = None  # the newest good reading of the approved games

    async def official(self):
        off = await read_official(self.asker.agent._gh)
        self.last_official = off or self.last_official
        return off

    def box_link(self, season: str):
        """Link to a game on the site, once the published site has it."""
        s = season.removeprefix("s")
        keys = {g.get("id"): g.get("key") for g in self.league.games(s)}
        return lambda gid: f"{self.site}#{season}-game-{keys[gid]}" if self.site and keys.get(gid) else None

    async def answer(self, inter, work, view=None) -> object | None:
        """Finish a deferred press with the result in private, then bring the posts up to date."""
        try:
            out = await work
        except Refused as e:
            out, text = None, str(e)
        except StateError:
            out, text = None, DOWN
        except Exception:
            log.exception("game center action failed")
            out, text = None, "Something went wrong and nothing changed. The error is in the bot logs."
        else:
            text = out if isinstance(out, str) else None
        if text:
            await inter.followup.send(text, ephemeral=True, allowed_mentions=QUIET)
        await self.refresh()
        return out

    async def pressed(self, inter: discord.Interaction, act: str, ref: str) -> None:
        if act == "release":
            await inter.response.send_modal(ReleaseForm(self, UUID(ref)))
            return
        if act in ("open", "setpw"):
            await inter.response.send_modal(PasswordForm(self, minutes=int(ref)) if act == "open" else PasswordForm(self, booking_id=UUID(ref)))
            return
        private = act in ("ask1", "ask2")  # these sit on a private message, which is replaced by the answer
        if private:
            await inter.response.edit_message(content="One moment…", view=None)
        else:
            await inter.response.defer(ephemeral=True, thinking=True)
        gc, who = self.gc, inter.user.id
        if act == "password":
            async def show():
                p = await gc.password(who, UUID(ref))
                shown = shown_password(p["password"])
                if not p["mine"]:
                    return f"{p['host']}'s game password: {shown}" if p["password"] else f"{p['host']} hasn't added the game password yet. You'll get a ping when they do."
                await inter.followup.send(f"Your game password: {shown}\n{p['guest']}'s captain can see it too." if p["password"] else f"There's no game password yet. Add it so {p['guest']} can join.",
                                          view=buttons(GameButton("setpw", ref, "Change it" if p["password"] else "Add it", discord.ButtonStyle.primary)), ephemeral=True, allowed_mentions=QUIET)
            await self.answer(inter, show())
        elif act == "challenge":
            async def offer():
                o = await gc.offer(who, UUID(ref), await self.official())
                items = ([GameButton("ask2", ref, "Yes, play both" if o["free"] == 2 else "Yes, play 2", discord.ButtonStyle.primary)] if o["free"] >= 2 else []) + [GameButton("ask1", ref, "Yes, play 1")]
                await inter.followup.send(f"You and {o['host']} have {plural(o['free'])} left. Do you have five ready now? Ignore this if you don't.",
                                          view=buttons(*items), ephemeral=True, allowed_mentions=QUIET)
            await self.answer(inter, offer())
        elif act in ("ask1", "ask2"):
            async def ask():
                c = await gc.challenge(who, UUID(ref), int(act[-1]), await self.official())
                return f"Sent. {c['host']} has until {when(c['expires_at'])} to accept {plural(c['games'])}. You're not booked until they do."
            await self.answer(inter, ask())
        elif act == "accept":
            async def accept():
                k = await gc.accept(who, UUID(ref), await self.official())
                return (f"Booked: {plural(k['games'])} with {k['guest']}. Post each box score as usual when you're done."
                        + ("" if k["password"] else f"\nPress **Game password** on the post to add it, so {k['guest']} can join."))
            await self.answer(inter, accept())
        else:
            await self.answer(inter, {"cancel": gc.cancel, "decline": gc.decline, "played": gc.played}[act](who, UUID(ref)))

    async def _open(self, who, minutes, password="") -> str:
        r = await self.gc.ready(who, minutes, await self.official(), password)
        await self.refresh()
        if not (await self.gc.view(r["ready_id"]))["message_id"]:
            return "Your team is ready, but I couldn't post it in the board channel. I'll keep trying. Tell a league admin to check my permissions there."
        return f"{r['team']} is {'still listed' if r['extended'] else 'listed'} as ready until {when(r['expires_at'])}."

    # ---------------- keeping Discord in step ----------------
    async def channel(self, channel_id):
        return self.client.get_channel(int(channel_id)) or await self.client.fetch_channel(int(channel_id))

    async def refresh(self) -> None:
        """Bring every post up to date and send waiting pings. Anything that fails is tried again by the loop."""
        async with self.post_lock:
            try:
                for ready_id in await self.gc.stale_posts():
                    try:
                        await self._draw(ready_id)
                    except discord.HTTPException as e:
                        log.warning("game center post not updated: %s", e)
                for n in await self.gc.claim_notices():
                    try:
                        ch = await self.channel(n["channel_id"])
                        ids = [int(i) for i in n["to_discord_ids"]]
                        sent = await ch.send(" ".join(f"<@{i}>" for i in ids) + " " + n["body"], allowed_mentions=discord.AllowedMentions(users=[discord.Object(i) for i in ids], everyone=False, roles=False),
                                             reference=discord.MessageReference(message_id=int(n["post_id"]), channel_id=int(n["channel_id"]), fail_if_not_exists=False), mention_author=False)
                        await self.gc.notice_sent(n["dedupe_key"], sent.id)
                    except discord.HTTPException as e:
                        log.warning("game center ping not sent: %s", e)
                for n in await self.gc.old_notices():
                    try:
                        await (await self.channel(n["channel_id"])).get_partial_message(int(n["message_id"])).delete()
                    except discord.HTTPException:
                        pass
            except StateError as e:
                log.warning("game center posts not updated: %s", e)
                return
            if self.night:
                await self.night.deliver(self.channel, self.last_official, self.box_link, getattr(self.client.user, "id", None))

    async def _draw(self, ready_id) -> None:
        v = await self.gc.view(ready_id)
        if not v:
            return  # a test that has just ended
        ch = await self.channel(v["channel_id"])
        look = {"embed": post_embed(v, self.box_link(v["season"])), "view": post_view(v, self.guild_id), "allowed_mentions": QUIET}
        mid = v["message_id"]
        if mid:
            try:
                await ch.get_partial_message(int(mid)).edit(**look)
            except discord.NotFound:
                log.warning("a game center post was deleted in Discord")  # don't repost it; the site still shows the booking
        else:
            if look["view"] is None:
                look.pop("view")
            # The nonce makes Discord drop a repeat of this same post if the bot restarts in between.
            mid = (await ch.send(**look, nonce=UUID(str(ready_id)).hex[:25])).id
        await self.gc.posted(ready_id, v["rev"], mid)
        links = self.box_link(v["season"])
        waiting = any(not links(g["game_id"]) for g in (v["booking"] or {}).get("results", []))
        if self.unlinked is not None:
            (self.unlinked.add if waiting else self.unlinked.discard)(ready_id)

    async def tick(self, force=False) -> None:
        """Close what has expired, and now and then read in approved games."""
        now = asyncio.get_running_loop().time()
        if force or self.games_at is None or now - self.games_at >= GAMES_SECONDS:
            self.games_at = now
            await self.gc.sync(await self.official())
        else:
            await self.gc.sweep()
        await self.refresh()
        await self._add_links()

    async def _add_links(self) -> None:
        """A box score's page exists only once the site has published it, a little after the approval."""
        if self.unlinked is None:
            self.unlinked = set(await self.gc.recent_results())
        if not self.unlinked:
            return
        self.league.maybe_refresh()
        for ready_id in list(self.unlinked):
            v = await self.gc.view(ready_id)
            if not v:
                self.unlinked.discard(ready_id)
                continue
            links = self.box_link(v["season"])
            if all(links(g["game_id"]) for g in v["booking"]["results"]):
                try:
                    await self._draw(ready_id)
                except discord.HTTPException as e:
                    log.warning("game center post not updated: %s", e)

    async def end_test(self) -> str:
        async with self.post_lock:  # so no post goes up while the test is being erased
            kept, extra = 0, []
            if self.night:
                try:
                    extra = await self.night.test_posts()
                except StateError as e:
                    log.warning("game night test posts not found: %s", e)
            for where, message_id in await self.gc.end_test() + extra:
                try:
                    await (await self.channel(where)).get_partial_message(int(message_id)).delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException as e:
                    log.warning("game center test post not deleted: %s", e)
                    kept += 1
        return "The test is over. Its posts and bookings are gone." + (f" I couldn't delete {kept} of my messages in the channel, so please delete those yourself." if kept else "")

    async def loop(self) -> None:
        await self.client.wait_until_ready()
        while not self.client.is_closed():
            try:
                await self.tick()
            except StateError as e:
                log.warning("game center check skipped: %s", e)
            except Exception:
                log.exception("game center check failed")
            await asyncio.sleep(LOOP_SECONDS)

    def approved(self, change: dict, done) -> None:
        """Called after an admin's approval published games. It never touches that approval."""
        if change.get("kind") in ("add_game", "add_games") and done.committed and done.games:
            task = asyncio.create_task(self._approved(change, done))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def _approved(self, change, done) -> None:
        try:
            ids = [g["id"] for g in done.games if not g.get("playoff")]
            posted = [discord.utils.snowflake_time(int(mid)) for _, mid in change.get("sources") or []]
            for wait in (0, 3, 10):  # GitHub can take a moment to show a file it just saved
                await asyncio.sleep(wait)
                off = await self.official()
                if off and set(ids) <= {g["id"] for g in off.games}:
                    break
            await self.gc.sync(off)
            if posted and ids and off:
                await self.gc.note_sources(off.season, ids, min(posted), max(posted))
            await self.refresh()
        except Exception:
            log.exception("game center couldn't read a new result; the next check will")


def setup(tree: app_commands.CommandTree, client: discord.Client, guild: discord.Object, asker, league, site: str) -> Desk | None:
    if not enabled():
        return None
    desk = Desk(client, guild.id, asker, league, site)
    GameButton.desk = desk
    client.add_dynamic_items(GameButton)
    asker.agent.game_center = desk

    @tree.command(name="ready", description="Captains: say your team has five online and can play now", guild=guild)
    @app_commands.describe(window="How long you can play for")
    @app_commands.choices(window=[app_commands.Choice(name=f"{m} minutes", value=m) for m in WINDOWS])
    async def ready(inter: discord.Interaction, window: int = 60):
        await inter.response.defer(ephemeral=True, thinking=True)

        async def ask():
            t = await desk.gc.check_captain(inter.user.id, await desk.official())
            await inter.followup.send(f"Does {t['team']} have five players online now? Posting tells every captain you can play for the next {window} minutes. Ignore this if you're not ready.",
                                      view=buttons(GameButton("open", window, "Yes, we have five", discord.ButtonStyle.success)), ephemeral=True, allowed_mentions=QUIET)
        await desk.answer(inter, ask())

    async def admin_only(inter) -> bool:
        if asker.ok(inter.user):
            await inter.response.defer(ephemeral=True, thinking=True)
            return True
        await inter.response.send_message("League admins only.", ephemeral=True)
        return False

    @tree.command(name="game-center-setup", description="Set the season, games per pair and channels for Game Center (admin)", guild=guild)
    @app_commands.describe(season="Season number", games_per_pair="Regular-season games each pair of teams plays", board="Where ready posts go",
                           box_scores="Where captains post box scores", on="Let captains use it now", deadline="Optional last day, like 2027-01-31")
    async def configure(inter: discord.Interaction, season: app_commands.Range[int, 1, 99], games_per_pair: app_commands.Range[int, 1, 6],
                        board: discord.TextChannel, box_scores: discord.TextChannel, on: bool, deadline: str | None = None):
        if not await admin_only(inter):
            return

        async def work():
            if deadline and not re.fullmatch(r"\d{4}-\d\d-\d\d", deadline):
                raise Refused("Write the deadline like 2027-01-31.")
            try:
                day = dt.date.fromisoformat(deadline) if deadline else None
            except ValueError:
                raise Refused("That deadline isn't a real date.") from None
            lacks = missing_permissions(board.permissions_for(inter.guild.me))
            if lacks:
                raise Refused(f"I can't post in {board.mention} yet. In that channel's permissions, give PactBot: {', '.join(lacks)}. Nothing changed.")
            await desk.gc.configure(inter.user.id, season=f"s{season}", games_per_pair=games_per_pair, board_channel_id=board.id, results_channel_id=box_scores.id,
                                    board_url=f"https://discord.com/channels/{guild.id}/{board.id}", enabled=on, deadline=day)
            problem = await desk.gc.sync(await desk.official()) if on else ""
            return (f"Saved: Season {season}, {plural(games_per_pair)} per pair, posts in {board.mention}, box scores in {box_scores.mention}. "
                    + (("It's on. " + problem) if on else "It's off.")).strip()
        await desk.answer(inter, work())

    async def team_choices(inter: discord.Interaction, current: str):
        if not asker.ok(inter.user):
            return []
        try:
            return [app_commands.Choice(name=t, value=t) for t in await desk.gc.teams() if current.lower() in t.lower()][:25]
        except StateError:
            return []

    @tree.command(name="game-center-test", description="Try Game Center with two people standing in as captains (admin)", guild=guild)
    @app_commands.describe(channel="Where the test posts go", team_1="First team", captain_1="Who plays that team's captain", team_2="Second team",
                           captain_2="Who plays that team's captain", games_per_pair="Games each pair plays (2 if you leave it out)")
    @app_commands.autocomplete(team_1=team_choices, team_2=team_choices)
    async def test(inter: discord.Interaction, channel: discord.TextChannel, team_1: str, captain_1: discord.Member, team_2: str, captain_2: discord.Member,
                   games_per_pair: app_commands.Range[int, 1, 6] = 2):
        if not await admin_only(inter):
            return

        async def work():
            lacks = missing_permissions(channel.permissions_for(inter.guild.me))
            if lacks:
                raise Refused(f"I can't post in {channel.mention} yet. In that channel's permissions, give PactBot: {', '.join(lacks)}. Nothing changed.")
            if team_1.strip().lower() == team_2.strip().lower() or captain_1.id == captain_2.id:
                raise Refused("A test needs two different teams and two different people.")
            off = await desk.official()
            if not off:
                raise Refused("I can't read the approved games right now. Try again in a minute.")
            a, b = await desk.gc.start_test(inter.user.id, season=off.season, games_per_pair=games_per_pair, channel_id=channel.id,
                                            board_url=f"https://discord.com/channels/{guild.id}/{channel.id}", captains={team_1: captain_1.id, team_2: captain_2.id})
            problem = await desk.gc.sync(off)
            return (f"The test is on in {channel.mention}. {captain_1.mention} is {a}'s captain and {captain_2.mention} is {b}'s, for the test only. "
                    f"Either of you can type /ready. Nobody else can use it. End it with /game-center-test-end. {problem}").strip()
        await desk.answer(inter, work())

    @tree.command(name="game-center-test-end", description="End the Game Center test and clear its posts and bookings (admin)", guild=guild)
    async def test_end(inter: discord.Interaction):
        if await admin_only(inter):
            await desk.answer(inter, desk.end_test())

    @tree.command(name="game-center-status", description="Open bookings and anything that needs a check (admin)", guild=guild)
    async def status(inter: discord.Interaction):
        if not await admin_only(inter):
            return

        async def work():
            st = await desk.gc.status()
            s = st["settings"]
            if not s:
                return "Game Center hasn't been set up. Use /game-center-setup."
            lines = [f"{s['season'].upper()} · {plural(s['games_per_pair'])} per pair · {'test' if s['testing'] else 'on' if s['enabled'] else 'off'}" + (f" · ⚠️ {s['problem']}" if s["problem"] else "")]
            for k in st["bookings"]:
                lines.append(f"**{k['a']} vs {k['b']}** · {k['done']} of {k['games'] - k['released']} recorded · {k['status']} · `{k['booking_id']}`"
                             + (f"\n⚠️ {k['review_note']}" if k["review_note"] else ""))
            lines += [] if st["bookings"] else ["No open bookings."]
            return "\n".join(lines + await night_status(inter))[:1990]
        await desk.answer(inter, work())

    async def night_status(inter) -> list[str]:
        if not desk.night:
            return ["Game Night: off"]
        try:
            ch = await desk.channel(desk.night.home)
            lacks = missing_permissions(ch.permissions_for(inter.guild.me))
            wrong = ([f"in {ch.mention} I need {', '.join(lacks)}"] if lacks else []) + await desk.night.problems()
            return [f"Game Night: previews and reviews go in {ch.mention}" + "".join(f"\n⚠️ {w}" for w in wrong)]
        except (discord.HTTPException, StateError) as e:
            return [f"Game Night: ⚠️ can't post. {type(e).__name__}: {e}"]

    async def booking_choices(inter: discord.Interaction, current: str):
        if not asker.ok(inter.user):
            return []
        try:
            rows = (await desk.gc.status())["bookings"]
        except StateError:
            return []
        out = [app_commands.Choice(name=f"{k['a']} vs {k['b']} · {k['done']} of {k['games'] - k['released']} recorded" + (" · needs a check" if k["review_note"] else ""), value=str(k["booking_id"])) for k in rows]
        return [c for c in out if current.lower() in (c.name + c.value).lower()][:25]

    @tree.command(name="game-center-resolve", description="Fix a stuck booking, with a reason that's kept (admin)", guild=guild)
    @app_commands.describe(booking="Which matchup", action="What to do", reason="Why. It's saved, and captains see it on a release", game="Game number, for attach or detach")
    @app_commands.choices(action=[app_commands.Choice(name=n, value=v) for n, v in (
        ("Attach an approved game", "attach"), ("Detach a game", "detach"), ("Dismiss the warning", "dismiss"), ("Release what's left", "release"))])
    @app_commands.autocomplete(booking=booking_choices)
    async def resolve(inter: discord.Interaction, booking: str, action: str, reason: str, game: int | None = None):
        if not await admin_only(inter):
            return

        async def work():
            try:
                bid = UUID(booking.strip())
            except ValueError:
                raise Refused("Pick a booking from the list.") from None
            return await desk.gc.resolve(inter.user.id, bid, action, reason, game)
        await desk.answer(inter, work())

    return desk
