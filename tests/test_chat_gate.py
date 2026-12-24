"""Conversational chat is admin-only; slash commands stay open to everyone."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord import app_commands

from pactbot import llm
from pactbot.ask import Asker
from pactbot.commands import setup
from pactbot.data import League


def run(coro):
    return asyncio.run(coro)


class StubAgent:
    def __init__(self, client, league):
        self.client = client
        self.league = league
        self.ai = llm.claude_config({"ANTHROPIC_API_KEY": "k"})
        self.answered = []
        self.ids = SimpleNamespace(
            load=AsyncMock(),
            label=lambda u: getattr(u, "name", ""),
            pings=lambda text, skip_ids=None: (text, []),
            flush=AsyncMock(),
        )
        self.topics = SimpleNamespace(keep=AsyncMock(), clear=AsyncMock())

    async def answer(self, msg, history, question, admin=True):
        self.answered.append({"question": question, "admin": admin, "author": msg.author.name})
        return "llm-reply"

    async def drop_pending(self, *args):
        return False


class Chan:
    name = "general"
    id = 1

    def history(self, limit=10, before=None):
        async def gen():
            if False:
                yield None
        return gen()

    async def typing(self):
        return None


class Msg:
    def __init__(self, author, content, mentions, *, guild=object(), reference=None):
        self.author = author
        self.content = content
        self.mentions = list(mentions)
        self.guild = guild
        self.reference = reference
        self.channel = Chan()
        self.created_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
        self.replies = []

    async def reply(self, text, mention_author=False, allowed_mentions=None):
        self.replies.append(text)


def user(name, uid):
    return SimpleNamespace(id=uid, name=name, display_name=name, bot=False)


def make_asker(monkeypatch, names="cassiusclayed,cutcarter", chat_open="1"):
    monkeypatch.setenv("ALLOWED_USERNAMES", names)
    monkeypatch.delenv("ALLOWED_USER_IDS", raising=False)
    monkeypatch.setenv("CHAT_OPEN", chat_open)
    monkeypatch.setattr("pactbot.agent.Agent", StubAgent)
    bot = SimpleNamespace(id=99, name="CLAUDE")
    client = SimpleNamespace(user=bot)
    asker = Asker(client, League())
    return asker, bot


def test_non_admin_mention_gets_no_llm_even_when_chat_open(monkeypatch):
    asker, bot = make_asker(monkeypatch, chat_open="1")
    slime = user("slimemal80", 80)
    msg = Msg(slime, "Can I used now.", [bot])
    run(asker.handle(msg))
    assert asker.agent.answered == []
    assert msg.replies == ["Chat is for league admins only. Use slash commands."]
    assert not any("nigga" in (r or "").lower() or "fuck" in (r or "").lower() for r in msg.replies)


def test_a_non_admin_cannot_touch_the_saved_subject(monkeypatch):
    asker, bot = make_asker(monkeypatch)
    run(asker.handle(Msg(user("slimemal80", 80), "new topic", [bot])))
    asker.agent.topics.clear.assert_not_awaited()
    asker.agent.topics.keep.assert_not_awaited()


def test_non_admin_dm_and_reply_are_refused_without_llm(monkeypatch):
    asker, bot = make_asker(monkeypatch, chat_open="1")
    slime = user("slimemal80", 80)
    dm = Msg(slime, "hey", [], guild=None)
    run(asker.handle(dm))
    assert asker.agent.answered == []
    assert dm.replies == ["Chat is for league admins only. Use slash commands."]

    bot_msg = Msg(bot, "yo", [])
    ref = SimpleNamespace(resolved=bot_msg)
    monkeypatch.setattr(discord, "Message", Msg)
    reply = Msg(slime, "and this", [], reference=ref)
    asker.last.clear()
    run(asker.handle(reply))
    assert asker.agent.answered == []
    assert reply.replies == ["Chat is for league admins only. Use slash commands."]


def test_admin_can_chat_when_asker_enabled(monkeypatch):
    asker, bot = make_asker(monkeypatch, chat_open="0")
    admin = user("cassiusclayed", 1)
    msg = Msg(admin, "who leads in steals?", [bot])
    run(asker.handle(msg))
    assert asker.agent.answered == [{"question": "who leads in steals?", "admin": True, "author": "cassiusclayed"}]
    assert msg.replies == ["llm-reply"]


def test_slash_commands_still_work_for_non_admins():
    lg = League()
    lg.load()
    lg.maybe_refresh = lambda: None
    client = discord.Client(intents=discord.Intents.none())
    tree = app_commands.CommandTree(client)
    guild = discord.Object(id=123)
    setup(tree, lg, guild, "")
    command = tree.get_command("standings", guild=guild)
    inter = SimpleNamespace(
        user=user("slimemal80", 80),
        response=SimpleNamespace(send_message=AsyncMock()),
    )
    run(command.callback(inter, None))
    inter.response.send_message.assert_awaited()
    embed = inter.response.send_message.call_args.kwargs["embed"]
    assert "standings" in embed.title.lower()
