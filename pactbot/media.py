"""Player media questions: a Pact Network journalist asks, the player answers, and a column quotes the answers.

An admin starts it with /media-questions or by tagging the bot. The questions go up in that channel with an Answer
button only the named player can use. Answers are kept in private state (media.json), then a column that quotes them
is drafted into the editorial review queue. Nothing reaches the site until an admin publishes that draft.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import replace
from datetime import timedelta

import discord
import httpx
from discord import app_commands

from . import editorial, journalists, llm
from .editorial_facts import FORBIDDEN_HINTS, HATER_OFF_LIMITS, packet_for_interview, player_background, question_problem, team_background
from .identity import norm
from .journalists import journalist
from .state import StateError

log = logging.getLogger("pactbot.media")

PATH = "media.json"
MAX_QUESTIONS = 5  # Discord allows five boxes in one form
MAX_ANSWER = 300
MAX_TOPIC = 200
KEEP = 100         # interviews kept in private state; a drafted column carries its own copy of the answers
DEFAULT_DESK = "reporter"
QUESTION_TIMEOUT = 90  # an admin is waiting in chat
ARTICLE_STYLE = 3      # bump it to have recent unpublished interview columns written again
RESUME_DAYS = 3        # unwritten columns this recent are picked up again when the bot starts
CONSENT = "Your answers may be quoted on the league site after an admin approves them."
STORAGE_DOWN = "Private bot storage is unavailable, so answers couldn't be saved. Nothing was posted. Try again later."
QUIET = discord.AllowedMentions.none()


def clean_answer(text: str) -> str:
    """One line, no control characters, and no double quotes, since the column puts its own around the answer."""
    text = re.sub(r'["“”]', "'", text or "")
    text = "".join(" " if ord(c) < 32 or 127 <= ord(c) < 160 else c for c in text)
    return re.sub(r"\s+", " ", text).strip()[:MAX_ANSWER]


def is_player(league, tag: str) -> bool:
    """A player or captain in the league data: box scores, rosters, captains, contract sheets or free agents."""
    known = set(league.all_players())
    for s in league.seasons():
        known |= set((league.season(s).get("captains") or {}).values())
    known |= {r[1] for sheet in league.raw.get("contracts_s4") or [] for r in sheet.get("rows") or [] if len(r) > 1}
    known |= {f[1] for f in league.raw.get("free_agents") or [] if isinstance(f, (list, tuple)) and len(f) > 1}
    return tag in known


def names_a_role(msg, name: str) -> bool:
    """True when the request points at a role, @everyone or @here instead of one person."""
    key = norm(name)
    return "<@&" in name or key in ("everyone", "here") or bool(key) and key in {norm(r.name) for r in getattr(msg, "role_mentions", None) or []}


def shorten(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def question_prompt(desk: str, facts: dict, count: int, topic: str = "") -> tuple[str, str]:
    j = journalist(desk)
    if facts.get("about") == "team":
        focus = (f"- Ask {facts['player']} about {facts['team']}, not about themselves: how this group will play, who fits with whom, last season's results and what comes next. "
                 "Never ask about their own stats, awards or contract. "
                 + ("They are the captain, so hold them to account for how the team plays.\n" if facts["role"] == "captain" else "They are a player on the team, not the captain.\n"))
    else:
        focus = "- Make each one about this player: how they play, their numbers, awards, teammates or last game. Nothing you could ask anybody.\n"
    if desk == "hater":
        focus += ("- Every jab has to be true, and one true jab beats three made-up ones. Find the real weak spot in FACTS and go at it.\n"
                  "- Check how their last season finished first. Champions didn't fail: needle them about doing it twice, who carried them, or who is coming for them.\n")
    system = (
        f"{j['voice']}\n\n"
        "THE JOB\n"
        f"You are at a press conference with {facts['player']}. Write {count} questions to ask them, in your own voice. "
        "Return JSON only: {\"questions\": [\"...\"]}.\n\n"
        "HOW TO ASK\n"
        "- One question each, at most 15 words, ending in a question mark. Talk to the player as you.\n"
        f"{focus}"
        "- Most of them are about playing basketball: who shares the floor, who takes the shots, what has to change from last season, how to beat a rival. "
        "how_they_play in FACTS shows who shoots and who scored more or less with a teammate in the game. Use it when it has something.\n"
        "- At most one is about contracts, tokens, signings or trades.\n"
        "- Ask things that can't be answered yes or no. Cover different ground each time and save the toughest for last.\n\n"
        "RULES (a question that breaks one is thrown away)\n"
        "- Every number and every claim must come from FACTS or TOPIC. Don't invent events, quotes, beef or feelings.\n"
        "- Copy a number together with what it counts. Tokens are contract budget, never games. Don't add up, subtract or count streaks.\n"
        "- FACTS has final scores only. Nothing about leads, comebacks, single plays or what position anyone plays. No deadlines.\n"
        "- An older season was a different roster. Say contract terms and moves in plain words a player would use.\n"
        "- No quotation marks. Basketball and league business only, nothing about real lives. No profanity and no slurs.\n"
        f"- Never use these words: {', '.join(FORBIDDEN_HINTS + HATER_OFF_LIMITS)}."
    )
    user = "FACTS\n" + json.dumps(facts, indent=2, ensure_ascii=True)
    if topic:
        user += "\n\nTOPIC (what the league admin wants asked about)\n" + topic
    return system, user


_PAPERWORK = re.compile(r"\b(contracts?|deals?|tokens?|cap space|sign(ed|ing|ings)?|re-?sign\w*|extensions?|extend\w*|options?|trad(e|ed|es|ing)|waived?|"
                        r"guaranteed?|spen[dt]\w*|budget|(one|two|three|four|\d)[ -]years?)\b", re.I)


def parse_questions(text: str, facts: dict, topic: str, count: int) -> list[str]:
    data = editorial.parse_model_json(text) or {}
    out: list[str] = []
    for q in data.get("questions") or []:
        q = re.sub(r"\s+", " ", q).strip() if isinstance(q, str) else ""
        if not q or q in out:
            continue
        problem = question_problem(q, {**facts, "topic": topic})
        if problem:
            log.info("media question dropped: %s", problem)
            continue
        if _PAPERWORK.search(q) and not _PAPERWORK.search(topic) and any(_PAPERWORK.search(o) for o in out):
            log.info("media question dropped: one about contracts is enough")
            continue
        out.append(q)
    return out[:count]


async def write_questions(cfg: llm.AIConfig, desk: str, facts: dict, count: int, topic: str = "") -> list[str]:
    """The quick chat model writes them and the main model steps in if it can't. Empty when neither gave usable ones.

    The hater goes to the main model first: trash talk is where the quick one bent the facts to fit the joke."""
    system, user = question_prompt(desk, facts, count, topic)
    order = (cfg.model, cfg.chat_model) if desk == "hater" else (cfg.chat_model, cfg.model)
    best: list[str] = []
    async with httpx.AsyncClient(timeout=QUESTION_TIMEOUT) as http:
        for model in dict.fromkeys(m for m in order if m):
            try:
                raw = await asyncio.wait_for(llm.complete_text(http, replace(cfg, model=model), system, user, effort="low"), QUESTION_TIMEOUT)
                got = parse_questions(raw, facts, topic, count)
            except Exception:
                log.exception("media questions failed (%s)", model)
                continue
            best = max(best, got, key=len)
            if len(best) == count:
                break
    return best


def post_text(s: dict) -> str:
    j = journalist(s["desk"])
    lines = [f"🎙️ **{j['name']}** of {j['column']} has questions for <@{s['player_id']}>", ""]
    lines += [f"{i}. {discord.utils.escape_markdown(q)}" for i, q in enumerate(s["questions"], 1)]
    lines.append("")
    if s["status"] == "replaced":
        return f"🎙️ {j['name']}'s questions for **{discord.utils.escape_markdown(s['player'])}** were replaced by a newer set."
    if s["status"] == "open":
        lines.append(f"Press **Answer** to reply. Skip any you don't like. {CONSENT}")
    else:
        lines.append(f"✅ **{discord.utils.escape_markdown(s['player'])}** answered {len(s['answers'])} of {len(s['questions'])}. " + {
            "answered": f"{j['name']} is writing the column. If it doesn't show up in a few minutes, an admin can press **Write the column**.",
            "drafted": "The column is waiting for an admin to approve it.",
        }[s["status"]])
    return "\n".join(lines)


class AnswerForm(discord.ui.Modal):
    def __init__(self, media: "Media", mid: int, session: dict, post):
        super().__init__(title=shorten(f"{journalist(session['desk'])['name']} wants to know", 45), timeout=3600)
        self.media, self.mid = media, mid
        self.post = post  # Discord doesn't always say which message a form came from
        self.boxes = []
        for i, q in enumerate(session["questions"], 1):
            # Discord caps the label at 45 characters, so the box itself carries more of the question.
            box = discord.ui.TextInput(label=shorten(f"{i}. {q}", 45), placeholder=shorten(q, 100), required=False,
                                       style=discord.TextStyle.paragraph, max_length=MAX_ANSWER)
            self.boxes.append(box)
            self.add_item(box)

    async def on_submit(self, inter: discord.Interaction) -> None:
        await self.media.submit(inter, self.mid, [b.value for b in self.boxes], self.post)


class AnswerView(discord.ui.View):
    """Fixed ids and no timeout, so the button keeps working after the bot restarts."""

    def __init__(self, media: "Media"):
        super().__init__(timeout=None)
        self.media = media

    @discord.ui.button(label="Answer", emoji="🎤", style=discord.ButtonStyle.primary, custom_id="media:answer")
    async def answer(self, inter: discord.Interaction, _button) -> None:
        await self.media.open_form(inter)


class WriteView(discord.ui.View):
    def __init__(self, media: "Media"):
        super().__init__(timeout=None)
        self.media = media

    @discord.ui.button(label="Write the column", style=discord.ButtonStyle.secondary, custom_id="media:write")
    async def write(self, inter: discord.Interaction, _button) -> None:
        await self.media.write_pressed(inter)


class Media:
    def __init__(self, agent, league, is_admin, client=None):
        self.agent, self.league, self.is_admin = agent, league, is_admin
        self.sessions: dict[str, dict] = {}
        self.lock = asyncio.Lock()
        self.tasks: set = set()
        self.writing: set[int] = set()
        self.client = client
        self.resumed = False

    # ---------------- storage ----------------
    async def load(self) -> None:
        """Raises StateError when private storage can't be read."""
        data = await self.agent.get_state(PATH)
        self.sessions = dict(data.get("sessions") or {})

    async def _update(self, mid: int, change, retire=()) -> dict | None:
        """retire: ids of unanswered sets to mark as replaced in the same save.
        Apply change(current session or None) -> new session or None (leave it alone), on freshly read state."""
        async with self.lock:
            for _ in range(2):  # once more if another copy of the bot saved in between
                await self.load()
                new = change(self.sessions.get(str(mid)))
                if new is None:
                    return None
                rows = {**self.sessions, str(mid): new}
                for old in retire:
                    if rows.get(old, {}).get("status") == "open":
                        rows[old] = {**rows[old], "status": "replaced"}
                for old in sorted(rows, key=int)[:-KEEP]:
                    rows.pop(old)
                if await self.agent.put_state(PATH, {"sessions": rows}, "PactBot media questions"):
                    self.sessions = rows
                    return new
            raise StateError("conflict", PATH, op="write")

    async def session(self, mid: int) -> dict | None:
        if str(mid) not in self.sessions:
            async with self.lock:
                await self.load()
        return self.sessions.get(str(mid))

    # ---------------- asking ----------------
    async def ask(self, channel, user, desk: str | None = None, topic: str = "", count: int = MAX_QUESTIONS,
                  by: str = "", about: str = "player") -> str:
        """Write the questions and post them for `user`. Returns "" when they're up, else what went wrong."""
        desk = desk or DEFAULT_DESK
        if desk not in journalists.DESKS:
            return "Unknown journalist. Pick " + ", ".join(journalists.DESKS) + "."
        if getattr(user, "bot", False):
            return "Bots don't do interviews. Pick a player."
        if not self.agent.ai.enabled:
            return "The AI writer isn't set up, so there's nobody to write the questions."
        self.league.maybe_refresh()
        await self.agent.ids.load()
        tag = self.agent.ids.gamertag(user)
        if not tag:
            return (f"I don't know {user.display_name}'s gamertag yet. An admin can tag me with who they are, "
                    "then ask again.")
        if not is_player(self.league, tag):
            return f"{tag} isn't a player or captain in the league data, so I didn't tag them."
        try:
            async with self.lock:
                await self.load()
        except StateError:
            return STORAGE_DOWN
        topic = clean_answer(topic)[:MAX_TOPIC]
        facts = team_background(self.league, tag) if about == "team" else player_background(self.league, tag)
        if facts is None:
            return f"{tag} isn't on a team right now, so there's no team to ask about."
        questions = await write_questions(self.agent.ai, desk, facts, max(1, min(int(count or MAX_QUESTIONS), MAX_QUESTIONS)), topic)
        if not questions:
            return "The AI writer didn't come back with usable questions. Nothing was posted, so you can try again."
        s = {"player": tag, "player_id": user.id, "desk": desk, "questions": questions, "answers": [], "facts": facts,
             "status": "open", "about": about, "channel_id": getattr(channel, "id", None), "by": by, "asked": discord.utils.utcnow().isoformat()}
        try:
            posted = await channel.send(post_text(s), view=AnswerView(self),
                                        allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=user.id)], everyone=False, roles=False))
        except discord.Forbidden:
            return "I don't have permission to post in that channel."
        try:
            older = [k for k, o in self.sessions.items() if o["status"] == "open" and o["player_id"] == user.id
                     and o.get("about", o["facts"].get("about", "player")) == about]
            await self._update(posted.id, lambda _old: s, retire=older)
        except StateError:
            try:
                await posted.delete()
            except discord.HTTPException:
                log.warning("couldn't take down media questions that weren't saved")
            return STORAGE_DOWN
        for k in older:
            # Sets saved before channels were kept were most likely asked right here.
            old = {**self.sessions[k], "channel_id": self.sessions[k].get("channel_id") or getattr(channel, "id", None)}
            if old["status"] == "replaced":
                await self._refresh_post(await self._find_post(int(k), old), old)
        return ""

    async def ask_from_chat(self, msg: discord.Message, a: dict) -> str:
        """The media_questions chat tool."""
        if getattr(msg, "guild", None) is None:
            return "Media questions have to be posted in a server channel the player can see, not in a DM."
        name = str(a.get("player") or "")
        if names_a_role(msg, name):
            return "Media questions go to one player or captain, not a role or everyone. Ask the admin to name one person."
        user = await self.agent.find_person(msg, name)
        if user is None:
            await self.agent.ids.load()
            q = name.strip().lstrip("@").casefold()
            tag = next((t for t in self.league.all_players() if t.casefold() == q), None) or \
                next((t for n, t in self.league.raw.get("aliases", {}).items() if n.casefold() == q), None)
            known = self.agent.ids.people().get(tag)
            if known:
                try:
                    user = await msg.guild.fetch_member(int(known[0]))
                except discord.HTTPException:
                    user = None
        if user is None:
            return f"Couldn't find {name or 'that player'}'s Discord account. Ask the admin to @ them in the request."
        return await self.ask(msg.channel, user, a.get("desk"), str(a.get("topic") or ""), a.get("count") or MAX_QUESTIONS, msg.author.name,
                              "team" if a.get("about") == "team" else "player")

    async def nudge(self, msg: discord.Message) -> bool:
        """Someone typed a reply under the questions instead of pressing Answer. Point them at the button."""
        ref = getattr(msg, "reference", None)
        s = self.sessions.get(str(getattr(ref, "message_id", None)))
        if not s or s["status"] != "open" or msg.author.id != s["player_id"]:
            return False
        await msg.reply("Press the **Answer** button under the questions so I can save your answers.", mention_author=False)
        return True

    # ---------------- answering ----------------
    async def open_form(self, inter: discord.Interaction) -> None:
        try:
            s = await self.session(inter.message.id)
        except StateError:
            await inter.response.send_message("I can't reach my notes right now. Try again in a minute.", ephemeral=True)
            return
        if s is None:
            await inter.response.send_message("I don't have these questions on file anymore. Ask an admin for new ones.", ephemeral=True)
        elif inter.user.id != s["player_id"]:
            await inter.response.send_message(f"These questions are for <@{s['player_id']}>.", ephemeral=True, allowed_mentions=QUIET)
        elif s["status"] == "replaced":
            await inter.response.send_message("These were replaced by a newer set. Answer that one instead.", ephemeral=True)
        elif s["status"] != "open":
            await inter.response.send_message("You already answered these.", ephemeral=True)
        else:
            await inter.response.send_modal(AnswerForm(self, inter.message.id, s, inter.message))

    async def submit(self, inter: discord.Interaction, mid: int, values: list[str], post=None) -> None:
        await inter.response.defer(ephemeral=True, thinking=True)

        def save(s: dict | None) -> dict | None:
            if s is None or s["status"] != "open" or inter.user.id != s["player_id"]:
                return None
            pairs = [{"question": q, "answer": clean_answer(v)} for q, v in zip(s["questions"], values)]
            answers = [p for p in pairs if p["answer"]]
            return {**s, "answers": answers, "status": "answered", "answered": discord.utils.utcnow().isoformat()} if answers else None

        if not any(clean_answer(v) for v in values):
            await inter.followup.send("You left every box empty, so nothing was saved. Press **Answer** again when you're ready.", ephemeral=True)
            return
        try:
            s = await self._update(mid, save)
        except StateError:
            typed = "\n".join(f"{i}. {discord.utils.escape_markdown(v)}" for i, v in enumerate(values, 1) if v.strip())
            await inter.followup.send(shorten("Couldn't save your answers. Copy them and press **Answer** again in a minute.\n\n" + typed, 1990),
                                      ephemeral=True, allowed_mentions=QUIET)
            return
        if s is None:
            await inter.followup.send("These were already answered or replaced, so nothing was saved.", ephemeral=True)
            return
        await inter.followup.send("Saved. An admin reads the column before it goes on the site.", ephemeral=True)
        await self._refresh_post(post or inter.message, s)
        self._start_column(post or inter.message, mid)

    def _start_column(self, post, mid: int) -> None:
        task = asyncio.create_task(self.write_column(post, mid))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _find_post(self, mid: int, s: dict):
        """The Discord post for a saved set, or None when it's gone or was saved before channels were kept."""
        if not s.get("channel_id") or self.client is None:
            return None
        try:
            ch = self.client.get_channel(s["channel_id"]) or await self.client.fetch_channel(s["channel_id"])
            return await ch.fetch_message(mid)
        except discord.HTTPException:
            return None

    async def resume(self) -> None:
        """Pick up columns a restart or a failed draft left unwritten, and drafts in an older style nobody has published."""
        if self.resumed:
            return
        self.resumed = True
        since = (discord.utils.utcnow() - timedelta(days=RESUME_DAYS)).isoformat()
        for mid, s in list(self.sessions.items()):
            old_style = s["status"] == "drafted" and s.get("style", 1) < ARTICLE_STYLE
            if (s["status"] == "answered" or old_style) and s.get("answered", "") > since:
                self._start_column(await self._find_post(int(mid), s), int(mid))

    async def _refresh_post(self, message, s: dict) -> None:
        if message is None:
            return
        view = {"open": AnswerView, "answered": WriteView}.get(s["status"])
        try:
            await message.edit(content=post_text(s), view=view(self) if view else None, allowed_mentions=QUIET)
        except discord.HTTPException:
            log.warning("couldn't update the media questions post")

    # ---------------- the column ----------------
    async def write_column(self, message, mid: int) -> str:
        """Draft the column for review. Returns what to tell an admin. Never raises: the answers stay saved either way."""
        if mid in self.writing:
            return "That column is already being written. Give it a few minutes."
        self.writing.add(mid)
        try:
            s = await self.session(mid)
            if s is None or s["status"] == "open":
                return "There are no saved answers for that post."
            rewrite = s["status"] == "drafted" and s.get("style", 1) < ARTICLE_STYLE and s.get("slug")
            if s["status"] == "drafted" and not rewrite:
                await self._refresh_post(message, s)
                return "That column is already written and waiting for approval."
            self.league.maybe_refresh()
            build = team_background if s["facts"].get("about") == "team" else player_background
            s = {**s, "facts": build(self.league, s["player"]) or s["facts"]}
            facts = packet_for_interview(s, mid, self.league.recording, self.league)
            store = editorial.EditorialStore()
            if rewrite:
                row = await editorial.rewrite_draft(s["slug"], s["desk"], facts, store, cfg=self.agent.ai)
                if row is None:
                    await self._update(mid, lambda cur: {**(cur or s), "style": ARTICLE_STYLE})
                    return "An admin already published or retracted that column, so it was left alone."
            else:
                row = await editorial.generate_for_facts(s["desk"], facts, store=store, cfg=self.agent.ai, require_ai=True)
            done = await self._update(mid, lambda cur: {**(cur or s), "status": "drafted", "slug": row["slug"], "style": ARTICLE_STYLE})
            await self._refresh_post(message, done)
            return f"Drafted for review: **{row['headline']}** · `{row['slug']}`"
        except ValueError as e:
            log.warning("media column not written: %s", e)
            return str(e)[:300]
        except Exception:
            log.exception("media column failed")
            return "The column couldn't be written. The answers are still saved, so you can try again."
        finally:
            self.writing.discard(mid)

    async def write_pressed(self, inter: discord.Interaction) -> None:
        if not self.is_admin(inter.user):
            await inter.response.send_message("League admins only.", ephemeral=True)
            return
        await inter.response.defer(ephemeral=True, thinking=True)
        await inter.followup.send(await self.write_column(inter.message, inter.message.id), ephemeral=True, allowed_mentions=QUIET)


def setup(tree: app_commands.CommandTree, client: discord.Client, guild: discord.Object, asker, league) -> Media:
    media = Media(asker.agent, league, asker.ok, client)
    asker.agent.media = media
    client.add_view(AnswerView(media))
    client.add_view(WriteView(media))

    @tree.command(name="media-questions", description="Ask a player press conference questions they can answer here (admin)", guild=guild)
    @app_commands.describe(player="Who has to answer", topic="Optional: what to ask about",
                           about="Ask about the player (default) or their team",
                           desk="Who asks (default Tess Harlan)", count="How many questions, 1 to 5 (default 5)")
    @app_commands.choices(about=[app_commands.Choice(name="The player", value="player"), app_commands.Choice(name="Their team", value="team")],
                          desk=[app_commands.Choice(name=f"{j['name']} ({j['title']})", value=j["desk"]) for j in journalists.JOURNALISTS])
    async def media_questions(inter: discord.Interaction, player: discord.Member, topic: app_commands.Range[str, 1, MAX_TOPIC] | None = None,
                              desk: str | None = None, count: app_commands.Range[int, 1, MAX_QUESTIONS] = MAX_QUESTIONS, about: str = "player"):
        if not asker.ok(inter.user):
            await inter.response.send_message("League admins only.", ephemeral=True)
            return
        await inter.response.defer(ephemeral=True, thinking=True)
        try:
            problem = await media.ask(inter.channel, player, desk, topic or "", count, inter.user.name, about)
        except Exception:
            log.exception("/media-questions failed")
            problem = "Something went wrong. The error is in the bot logs."
        await inter.followup.send(problem or "The questions are up.", ephemeral=True, allowed_mentions=QUIET)

    return media
