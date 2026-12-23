"""Player media questions: a Pact Network journalist asks, the player answers, and a column quotes the answers.

An admin starts it with /media-questions or by tagging the bot. Code works out the stories worth asking about, the AI
writes questions from them, and a second pass acting as the editor keeps the best. An admin approves the set, and only then
does it go up in that channel with an Answer button only the named player can use. Answers are kept in private state (media.json), then a column that quotes them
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
from .storylines import stories

log = logging.getLogger("pactbot.media")

PATH = "media.json"
MAX_QUESTIONS = 5  # Discord allows five boxes in one form
MAX_ANSWER = 300
MAX_TOPIC = 200
KEEP = 100         # interviews kept in private state; a drafted column carries its own copy of the answers
DEFAULT_DESK = "reporter"
QUESTION_TIMEOUT = 180  # an admin is waiting in chat
SPARE = 5              # extra questions written so the editor has something to cut
ARTICLE_STYLE = 3      # bump it to have recent unpublished interview columns written again
RESUME_DAYS = 3        # unwritten columns this recent are picked up again when the bot starts
CONSENT = "Your answers may be quoted on the league site after an admin approves them."
STORAGE_DOWN = "Private bot storage is unavailable, so answers couldn't be saved. Nothing was posted. Try again later."
GONE = "Somebody else already handled these, or they changed. If the note is still up, press **Review** on it again."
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


CHAMPIONS_RULE = ("Champions didn't fail. If their last season ended with a title, every question treats them as the team everyone is chasing: "
                  "doing it again, who carried them, who is coming for them. Never ask about a game they lost on the way.")

# Everyone in it is made up. It shows what a question should sound like without favoring any real team.
EXAMPLES = """EXAMPLES (a made-up league: copy how they sound, never their words)
Story: Harbor lost the final by one game. Dovetail, their top scorer, is gone.
Good: "Who gets the ball now when Harbor needs a basket?" (short, sounds spoken, only the captain can answer it)
Good: "Marlowe scored more on the nights Quill sat, so how do you use them together?" (says what the reporter noticed, then asks)
Good: "What did you tell the group the morning after that last game?" (gets a real memory)
Bad: "What must you change after the 9-5 season?" (could be asked of anybody)
Bad: "How do you use Marlowe given 11.2 points in 12 games?" (reads a stat sheet out loud and never says why it matters)
Bad: "What changes for Marlowe when Quill plays?" (they'd have to guess why you're asking)
Bad: "Is it important to start fast?" (yes, and then what)"""


def question_prompt(desk: str, facts: dict, told: list[dict], count: int, topic: str = "", kept: list[str] = (), cut: list[str] = ()) -> tuple[str, str]:
    """told: the stories from storylines.py. kept and cut: earlier questions for the same press conference."""
    j = journalist(desk)
    if facts.get("about") == "team":
        focus = (f"- Ask {facts['player']} about {facts['team']}, not about themselves. Never ask about their own stats, awards or contract. "
                 + ("They are the captain, so ask what only the captain can answer.\n" if facts["role"] == "captain" else "They are a player on the team, not the captain.\n"))
    else:
        focus = "- Ask about this player: their game, their season, their teammates. Nothing you could ask anybody.\n"
    if desk == "hater":
        focus += "- Every jab has to be true, and one true jab beats three made-up ones. Leave them room to hit back.\n"
    system = (
        f"{j['voice']}\n\n"
        "THE JOB\n"
        f"You are at a press conference with {facts['player']}. Write {count} questions to ask them, in your own voice. An editor picks the best ones. "
        "Return JSON only: {\"questions\": [\"...\"]}.\n\n"
        "HOW TO ASK\n"
        "- STORIES says what matters most right now, biggest first. Every question comes out of one of them. Start with the biggest, use at least three if there are that many, "
        "and never write more than three questions on the same one.\n"
        "- The line after each story is what people wonder about it. Use it to think, then ask in your own words.\n"
        "- One question each, at most 18 words, ending in a question mark. Say it the way you'd say it out loud to their face.\n"
        f"{focus}"
        f"- {CHAMPIONS_RULE}\n"
        "- A fan who hasn't seen STORIES has to understand it. Use a number only when the question is about that number, and then give the whole comparison.\n"
        "- When a story says someone scored more or less with a teammate, say that in the question, then ask. Naming the two players isn't enough: they don't know what you noticed.\n"
        "- At most one is about contracts, tokens, signings or trades.\n"
        "- Ask things that can't be answered yes or no.\n\n"
        "RULES (a question that breaks one is thrown away)\n"
        "- Every number and every claim must come from STORIES or TOPIC. Don't invent events, quotes, beef, feelings or reasons.\n"
        "- Copy a number exactly, with what it counts. Don't add up, subtract or count streaks.\n"
        "- Nothing about leads, comebacks, single plays or what position anyone plays. No deadlines.\n"
        "- No quotation marks. Write gamertags exactly as given. Basketball and league business only, nothing about real lives. No profanity and no slurs.\n"
        f"- Never use these words: {', '.join(FORBIDDEN_HINTS + HATER_OFF_LIMITS)}.\n\n"
        f"{EXAMPLES}"
    )
    user = story_sheet(facts, told)
    if topic:
        user += "\n\nTOPIC (what the league admin wants asked about, so most questions are about this)\n" + topic
    if kept:
        user += "\n\nALREADY CHOSEN (don't ask these again)\n" + "\n".join(f"- {q}" for q in kept)
    if cut:
        user += "\n\nTURNED DOWN (don't repeat these or make the same mistake)\n" + "\n".join(f"- {q}" for q in cut)
    return system, user


def story_sheet(facts: dict, told: list[dict]) -> str:
    return (f"{facts['now']}\n\n" if facts.get("now") else "") + "STORIES\n" + "\n".join(f"{i}. {x['facts']}\n   People wonder: {x['asks']}." for i, x in enumerate(told, 1))


def editor_prompt(desk: str, facts: dict, told: list[dict], questions: list[str], count: int, topic: str = "", kept: list[str] = ()) -> tuple[str, str]:
    j = journalist(desk)
    system = (
        f"You are the editor of Pact Network, a fan site for a basketball video game league. {j['name']} ({j['title']}) wrote these questions for a press conference with {facts['player']}. "
        f"Keep the best {count} and cut the rest. You can't rewrite them.\n\n"
        "KEEP a question only when all of this is true\n"
        "- A good reporter would really ask it, out loud, given how this team's season went.\n"
        "- It gets the story right. " + CHAMPIONS_RULE + "\n"
        "- A fan who hasn't seen STORIES understands it, and any number in it means something without explanation.\n"
        "- The player hearing it knows why it's being asked. A question about two teammates says what happened when they played together.\n"
        "- Only this person could answer it, and the answer could be interesting.\n"
        "- It doesn't answer itself, can't be answered yes or no, and isn't two questions in one.\n"
        + ("- A jab is fine from this writer when it's true and leaves room to hit back.\n" if desk == "hater" else "")
        + "\nTHE SET\n"
        "- No two questions that would get the same answer, no more than two on one story, and at most one about contracts, tokens or moves.\n"
        "- Put an easy one first and the toughest last.\n"
        f"- If fewer than {count} are good, keep fewer. Never keep a weak one to fill the list.\n\n"
        "Return JSON only: {\"keep\": [question numbers in the order to ask them], \"cut\": {\"question number\": \"why, in a few words\"}}."
    )
    user = story_sheet(facts, told)
    if topic:
        user += "\n\nTOPIC (what the league admin asked for)\n" + topic
    if kept:
        user += "\n\nALREADY CHOSEN (the new ones have to be different)\n" + "\n".join(f"- {q}" for q in kept)
    return system, user + "\n\nQUESTIONS\n" + "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))


_PAPERWORK = re.compile(r"\b(contracts?|deals?|tokens?|cap space|sign(ed|ing|ings)?|re-?sign\w*|extensions?|extend\w*|options?|trad(e|ed|es|ing)|waived?|"
                        r"guaranteed?|spen[dt]\w*|budget|(one|two|three|four|\d)[ -]years?)\b", re.I)


def _too_much_paperwork(q: str, others: list[str], topic: str) -> bool:
    return bool(_PAPERWORK.search(q)) and not _PAPERWORK.search(topic) and any(_PAPERWORK.search(o) for o in others)


def parse_questions(text: str, facts: dict, topic: str, count: int, seen: list[str] = (), dropped: list[str] | None = None) -> list[str]:
    """The questions that pass the fact checks. dropped collects the others with the reason."""
    data = editorial.parse_model_json(text) or {}
    out: list[str] = []
    for q in data.get("questions") or []:
        q = re.sub(r"\s+", " ", q).strip() if isinstance(q, str) else ""
        if not q or q in out or q in seen:
            continue
        problem = question_problem(q, {**facts, "topic": topic})
        if problem:
            log.info("media question dropped: %s", problem)
            if dropped is not None:
                dropped.append(f"{q} ({problem})")
            continue
        out.append(q)
    return out[:count]


def parse_picks(text: str, questions: list[str], topic: str, count: int, kept: list[str] = ()) -> tuple[list[str], list[str]] | None:
    """(kept, cut with the reason), or None when the editor's reply can't be used."""
    data = editorial.parse_model_json(text)
    if not isinstance(data, dict) or not isinstance(data.get("keep"), list):
        return None
    picks: list[str] = []
    for n in data["keep"]:
        i = int(n) if str(n).strip().isdigit() else 0
        if 1 <= i <= len(questions) and questions[i - 1] not in picks and not _too_much_paperwork(questions[i - 1], [*kept, *picks], topic):
            picks.append(questions[i - 1])
    if data["keep"] and not picks:
        return None
    why = data.get("cut") if isinstance(data.get("cut"), dict) else {}
    picks = picks[:count]
    return picks, [f"{q} ({str(why.get(str(i)) or 'not as good as the others')[:120]})" for i, q in enumerate(questions, 1) if q not in picks]


async def _ask_ai(http, cfg: llm.AIConfig, model: str, prompt: tuple[str, str]) -> str:
    return await asyncio.wait_for(llm.complete_text(http, replace(cfg, model=model), *prompt, effort="low"), QUESTION_TIMEOUT)


async def write_questions(cfg: llm.AIConfig, desk: str, facts: dict, told: list[dict], count: int, topic: str = "", avoid: list[str] = ()) -> tuple[list[str], bool]:
    """(questions, whether the editor chose them). Empty when nothing usable came back.

    The main model writes spares, code drops the untrue ones, and the main model reads the rest again as the editor. If the editor
    turns down too many there's one more round. The quick chat model only writes when the main one gives nothing.
    avoid: questions an admin already turned down."""
    checks = {**facts, "stories": told}
    kept: list[str] = []
    cut = list(avoid)
    leftovers: list[str] = []
    edited = True
    async with httpx.AsyncClient(timeout=QUESTION_TIMEOUT) as http:
        for _ in range(2):
            need = count - len(kept)
            found: list[str] = []
            for model in dict.fromkeys(m for m in (cfg.model, cfg.chat_model) if m):
                try:
                    raw = await _ask_ai(http, cfg, model, question_prompt(desk, facts, told, need + SPARE, topic, kept, cut))
                    found = parse_questions(raw, checks, topic, need + SPARE, [*kept, *avoid], cut)
                except Exception:
                    log.exception("media questions failed (%s)", model)
                if found:
                    break
            if not found:
                break
            picked = None
            try:
                picked = parse_picks(await _ask_ai(http, cfg, cfg.model, editor_prompt(desk, facts, told, found, need, topic, kept)), found, topic, need, kept)
            except Exception:
                log.exception("the editor pass on media questions failed")
            if picked is None:
                leftovers = found
                break
            kept += picked[0]
            cut += picked[1]
            if len(kept) >= count:
                break
    if len(kept) < count and leftovers:   # nobody edited these, so the admin is told to read them closely
        edited = False
        for q in leftovers:
            if len(kept) < count and not _too_much_paperwork(q, kept, topic):
                kept.append(q)
    return kept, edited


def review_note(s: dict) -> str:
    """The post in the channel while a set waits. The player can see it, so it doesn't show the questions."""
    j, who = journalist(s["desk"]), discord.utils.escape_markdown(s["player"])
    asker = f"<@{s['by_id']}> " if s.get("by_id") else ""
    return f"📝 {asker}{j['name']}'s questions for **{who}** are ready. An admin has to press **Review** before {who} gets them."


def review_text(s: dict, left_out: set[int] = frozenset()) -> str:
    """What the admin sees, privately, after pressing Review."""
    j, who = journalist(s["desk"]), discord.utils.escape_markdown(s["player"])
    lines = [f"**{j['name']}'s questions for {who}**" + (" (about the team)" if s.get("about") == "team" else ""), ""]
    lines += [f"~~{i}. {discord.utils.escape_markdown(q)}~~" if i - 1 in left_out else f"{i}. {discord.utils.escape_markdown(q)}" for i, q in enumerate(s["questions"], 1)]
    lines.append("")
    if len(s["questions"]) < s.get("count", 0):
        lines.append(f"Only {len(s['questions'])} were good enough to show you.")
    if not s.get("edited", True):
        lines.append("⚠️ The editor pass didn't work this time, so read these closely.")
    lines.append(f"Only you can see this. **Post them** tags {who} in this channel.")
    return "\n".join(lines)


def post_text(s: dict) -> str:
    j = journalist(s["desk"])
    lines = [f"🎙️ **{j['name']}** of {j['column']} has questions for <@{s['player_id']}>", ""]
    lines += [f"{i}. {discord.utils.escape_markdown(q)}" for i, q in enumerate(s["questions"], 1)]
    lines.append("")
    if s["status"] == "pending":
        return review_note(s)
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


class ReviewView(discord.ui.View):
    """On the post in the channel. Works after a restart."""

    def __init__(self, media: "Media"):
        super().__init__(timeout=None)
        self.media = media

    @discord.ui.button(label="Review", emoji="📝", style=discord.ButtonStyle.primary, custom_id="media:review")
    async def review(self, inter: discord.Interaction, _button) -> None:
        await self.media.open_review(inter)


class ReviewPanel(discord.ui.View):
    """Under the questions, seen only by the admin who pressed Review. If it times out, they press Review again."""

    def __init__(self, media: "Media", mid: int, session: dict):
        super().__init__(timeout=840)  # Discord stops accepting edits to a private reply after 15 minutes
        self.media, self.mid, self.s = media, mid, session
        self.left_out: set[int] = set()
        if len(session["questions"]) > 1:
            self.leave_out.options = [discord.SelectOption(label=shorten(f"{i}. {q}", 100), value=str(i - 1)) for i, q in enumerate(session["questions"], 1)]
            self.leave_out.max_values = len(session["questions"]) - 1
        else:
            self.remove_item(self.leave_out)

    @discord.ui.select(placeholder="Leave any out?", min_values=0, options=[discord.SelectOption(label="-")])
    async def leave_out(self, inter: discord.Interaction, select) -> None:
        self.left_out = {int(v) for v in select.values}
        for o in select.options:
            o.default = o.value in select.values
        await inter.response.edit_message(content=review_text(self.s, self.left_out), view=self, allowed_mentions=QUIET)

    @discord.ui.button(label="Post them", emoji="✅", style=discord.ButtonStyle.success)
    async def post(self, inter: discord.Interaction, _button) -> None:
        await self.media.approve(inter, self.mid, self.s, [q for i, q in enumerate(self.s["questions"]) if i not in self.left_out])

    @discord.ui.button(label="Write new ones", emoji="🔄", style=discord.ButtonStyle.secondary)
    async def again(self, inter: discord.Interaction, _button) -> None:
        await self.media.write_again(inter, self.mid, self.s)

    @discord.ui.button(label="Throw away", style=discord.ButtonStyle.danger)
    async def discard(self, inter: discord.Interaction, _button) -> None:
        await self.media.discard(inter, self.mid)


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
        """retire: ids of unanswered or unapproved sets to mark as replaced in the same save.
        Apply change(current session or None) -> new session or None (leave it alone), on freshly read state."""
        async with self.lock:
            for _ in range(2):  # once more if another copy of the bot saved in between
                await self.load()
                new = change(self.sessions.get(str(mid)))
                if new is None:
                    return None
                rows = {**self.sessions, str(mid): new}
                for old in retire:
                    if rows.get(old, {}).get("status") in ("open", "pending"):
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
    def background(self, tag: str, about: str) -> dict | None:
        return team_background(self.league, tag) if about == "team" else player_background(self.league, tag)

    async def ask(self, channel, user, desk: str | None = None, topic: str = "", count: int = MAX_QUESTIONS,
                  by: str = "", about: str = "player", by_id: int | None = None) -> str:
        """Write questions for `user` and put them up for an admin to review. Returns "" when they're waiting, else what went wrong."""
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
        count = max(1, min(int(count or MAX_QUESTIONS), MAX_QUESTIONS))
        facts = self.background(tag, about)
        if facts is None:
            return f"{tag} isn't on a team right now, so there's no team to ask about."
        questions, edited = await write_questions(self.agent.ai, desk, facts, stories(self.league, facts), count, topic)
        if not questions:
            return "The AI writer didn't come back with usable questions. Nothing was posted, so you can try again."
        s = {"player": tag, "player_id": user.id, "desk": desk, "questions": questions, "answers": [], "facts": facts, "topic": topic, "count": count,
             "edited": edited, "status": "pending", "about": about, "channel_id": getattr(channel, "id", None), "by": by, "by_id": by_id,
             "asked": discord.utils.utcnow().isoformat()}
        return await self._put_up(channel, s, ReviewView(self), by_id, "pending")

    async def _put_up(self, channel, s: dict, view, ping: int | None, replaces: str) -> str:
        """Post a set and save it. Older sets for the same person that are still `replaces` are marked as replaced."""
        try:
            posted = await channel.send(post_text(s), view=view, allowed_mentions=discord.AllowedMentions(
                users=[discord.Object(id=ping)] if ping else False, everyone=False, roles=False))
        except discord.Forbidden:
            return "I don't have permission to post in that channel."
        try:
            older = [k for k, o in self.sessions.items() if o["status"] == replaces and o["player_id"] == s["player_id"]
                     and o.get("about", o["facts"].get("about", "player")) == s["about"]]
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

    # ---------------- an admin approves ----------------
    async def open_review(self, inter: discord.Interaction) -> None:
        if not self.is_admin(inter.user):
            await inter.response.send_message("An admin has to read these first.", ephemeral=True)
            return
        try:
            s = await self.session(inter.message.id)
        except StateError:
            await inter.response.send_message("I can't reach my notes right now. Try again in a minute.", ephemeral=True)
            return
        if s is None or s["status"] != "pending":
            await inter.response.send_message("These were already handled.", ephemeral=True)
            return
        await inter.response.send_message(review_text(s), view=ReviewPanel(self, inter.message.id, s), ephemeral=True, allowed_mentions=QUIET)

    async def _settle(self, mid: int, seen: dict, **changes) -> dict | None:
        """Change a set that's still waiting and still has the questions this admin read. None when somebody else got there first."""
        return await self._update(mid, lambda cur: {**cur, **changes} if cur and cur["status"] == "pending" and cur["questions"] == seen["questions"] else None)

    async def _take_down(self, mid: int, s: dict) -> None:
        note = await self._find_post(mid, s)
        try:
            if note is not None:
                await note.delete()
        except discord.HTTPException:
            log.warning("couldn't take down the review note")

    async def approve(self, inter: discord.Interaction, mid: int, seen: dict, questions: list[str]) -> None:
        async def say(text: str) -> None:
            await inter.edit_original_response(content=text, view=None, allowed_mentions=QUIET)
        if not self.is_admin(inter.user):
            await inter.response.send_message("League admins only.", ephemeral=True)
            return
        await inter.response.defer()
        try:
            s = await self._settle(mid, seen, status="approved")   # first, so two admins can't both post it
        except StateError:
            await say(STORAGE_DOWN)
            return
        if s is None:
            await say(GONE)
            return
        problem = "Something went wrong and nothing was posted."
        try:
            problem = await self._put_up(inter.channel, {**s, "questions": questions, "status": "open", "approved_by": inter.user.name}, AnswerView(self), s["player_id"], "open")
        except Exception:
            log.exception("couldn't post approved media questions")
        if problem:
            try:
                await self._update(mid, lambda cur: {**(cur or s), "status": "pending"})
                problem += " They're still waiting, so press **Review** to try again."
            except StateError:
                log.warning("approved media questions weren't posted and couldn't be put back")
            await say(problem)
            return
        await self._take_down(mid, s)
        await say(f"Posted. {discord.utils.escape_markdown(s['player'])} has been tagged.")

    async def write_again(self, inter: discord.Interaction, mid: int, seen: dict) -> None:
        if not self.is_admin(inter.user):
            await inter.response.send_message("League admins only.", ephemeral=True)
            return
        await inter.response.edit_message(content="Writing new ones. This can take a few minutes.", view=None)
        text, view = "The AI writer didn't come back with new ones. These are still here.\n\n" + review_text(seen), ReviewPanel(self, mid, seen)
        try:
            self.league.maybe_refresh()
            about = seen.get("about") or "player"
            facts = self.background(seen["player"], about) or seen["facts"]
            turned_down = [*seen.get("turned_down", []), *seen["questions"]][-20:]
            questions, edited = await write_questions(self.agent.ai, seen["desk"], facts, stories(self.league, facts), seen.get("count") or MAX_QUESTIONS, seen.get("topic") or "", turned_down)
            if questions:
                s = await self._settle(mid, seen, questions=questions, edited=edited, facts=facts, turned_down=turned_down)
                text, view = (review_text(s), ReviewPanel(self, mid, s)) if s else (GONE, None)
        except StateError:
            text = "I couldn't save the new ones, so these are still the ones waiting.\n\n" + review_text(seen)
        except Exception:
            log.exception("writing media questions again failed")
        try:
            await inter.edit_original_response(content=text, view=view, allowed_mentions=QUIET)
        except discord.HTTPException:
            log.warning("the review ran past Discord's time limit; pressing Review again shows the new questions")

    async def discard(self, inter: discord.Interaction, mid: int) -> None:
        if not self.is_admin(inter.user):
            await inter.response.send_message("League admins only.", ephemeral=True)
            return
        await inter.response.defer()
        try:
            s = await self._update(mid, lambda cur: {**cur, "status": "discarded"} if cur and cur["status"] == "pending" else None)
        except StateError:
            await inter.edit_original_response(content="I can't reach my notes right now. Try again in a minute.", view=None)
            return
        if s:
            await self._take_down(mid, s)
        await inter.edit_original_response(content="Thrown away. Nobody was tagged." if s else GONE, view=None)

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
        async with msg.channel.typing():   # writing and editing takes a few minutes
            return await self.ask(msg.channel, user, a.get("desk"), str(a.get("topic") or ""), a.get("count") or MAX_QUESTIONS, msg.author.name,
                                  "team" if a.get("about") == "team" else "player", msg.author.id)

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
        elif s["status"] in ("pending", "approved", "discarded"):
            await inter.response.send_message("These aren't open for answers.", ephemeral=True)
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
        view = {"open": AnswerView, "pending": ReviewView, "answered": WriteView}.get(s["status"])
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
            if s is None or not s["answers"]:
                return "There are no saved answers for that post."
            rewrite = s["status"] == "drafted" and s.get("style", 1) < ARTICLE_STYLE and s.get("slug")
            if s["status"] == "drafted" and not rewrite:
                await self._refresh_post(message, s)
                return "That column is already written and waiting for approval."
            self.league.maybe_refresh()
            s = {**s, "facts": self.background(s["player"], s["facts"].get("about") or "player") or s["facts"]}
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
    client.add_view(ReviewView(media))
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
            problem = await media.ask(inter.channel, player, desk, topic or "", count, inter.user.name, about, inter.user.id)
        except Exception:
            log.exception("/media-questions failed")
            problem = "Something went wrong. The error is in the bot logs."
        await inter.followup.send(problem or "The questions are ready. Press **Review** to read them before the player does.", ephemeral=True, allowed_mentions=QUIET)

    return media
