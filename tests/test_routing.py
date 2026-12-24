"""Which AI gets what. Every request is caught before it leaves, so these check the real payloads and the AI that didn't get one."""
import asyncio
import datetime as dt
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import httpx
import pytest

from pactbot import banter, editorial, llm, media
from pactbot.ask import CLAUDE_OFF, Asker
from pactbot.data import League
from pactbot.find_missing import Extractor
from pactbot.transactions import MoveParser

CLAUDE, GROK = "api.anthropic.com", "api.x.ai"
BOT = SimpleNamespace(id=99, name="PactBot", display_name="PactBot", bot=True)
JON = SimpleNamespace(id=424242, name="cassiusclayed", display_name="Jonny Boy", global_name=None, nick=None, bot=False)
CAM = SimpleNamespace(id=515151, name="cam", display_name="Cam 23", global_name=None, nick=None, bot=False)
SHOT = SimpleNamespace(url="https://cdn.example/a.png", content_type="image/png", width=1920, height=1080)
REAL_CLIENT = httpx.AsyncClient


def run(coro):
    return asyncio.run(coro)


class Channel:
    id, name, type = 777, "the-city", discord.ChannelType.text

    def __init__(self, public=True, earlier=()):
        self.public, self.earlier = public, earlier

    def permissions_for(self, who):
        return SimpleNamespace(view_channel=self.public)

    async def typing(self):
        pass

    async def history(self, **kw):
        for m in self.earlier:
            yield m


class Msg:
    _id = 1000

    def __init__(self, text, *, author=JON, shots=(), public=True, dm=False, reply_to=None, mentions=(), earlier=()):
        Msg._id += 1
        self.id, self.content, self.author = Msg._id, text, author
        self.channel = Channel(public, earlier)
        self.guild = None if dm else SimpleNamespace(default_role=object(), id=1, text_channels=[])
        self.mentions = [BOT, *mentions]
        self.attachments, self.embeds, self.reactions, self.stickers = list(shots), [], [], []
        self.reference = SimpleNamespace(message_id=reply_to, resolved=None, channel_id=777) if reply_to else None
        self.created_at = dt.datetime(2026, 12, 24, 20, tzinfo=dt.timezone.utc)
        self.replies = []

    async def reply(self, text, **kw):
        self.replies.append((text, kw))
        Msg._id += 1
        return SimpleNamespace(id=Msg._id)


@pytest.fixture
def wire(monkeypatch):
    """Both keys set and every AI request caught. .says is the reply text, .fail makes one AI fail."""
    state = SimpleNamespace(sent=[], says="You shoot like the hoop owes you money.", fail={})

    def handler(req):
        host = req.url.host
        state.sent.append((host, json.loads(req.content)))
        how = state.fail.get(host)
        if how == "timeout":
            raise httpx.ReadTimeout("slow")
        if how:
            return httpx.Response(how, json={"error": "no"})
        return httpx.Response(200, json={"stop_reason": "end_turn", "content": [{"type": "text", "text": state.says}]})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), trust_env=False))
    monkeypatch.setattr(llm, "RETRY_DELAYS", (0, 0))
    for k, v in {"XAI_API_KEY": "xk", "ANTHROPIC_API_KEY": "ak", "ALLOWED_USERNAMES": "cassiusclayed"}.items():
        monkeypatch.setenv(k, v)
    for k in ("AI_OFF", "AI_PROVIDER", "ANTHROPIC_MODEL", "XAI_CHAT_MODEL", "ALLOWED_USER_IDS", "BANTER_CHANNELS", "TRANSACTIONS_MODEL", "LEAGUE_DATA_URL"):
        monkeypatch.delenv(k, raising=False)
    state.hosts = lambda: {h for h, _ in state.sent}
    return state


def make(hidden=None):
    lg = League()
    lg.load()
    lg.maybe_refresh = lambda: None
    lg.raw["hidden"] = hidden or {}
    asker = Asker(SimpleNamespace(user=BOT), lg)
    asker.agent.notes, asker.agent.notes_at = "LEAGUE NOTES HERE", 9e18
    asker.agent.memory.load = asker.agent.ids.load = asker.agent.ids.flush = AsyncMock(return_value=True)
    return asker


def say(asker, msg):
    asker.last.clear()
    run(asker.handle(msg))
    return [t for t, _ in msg.replies]


JOKES = ["Roast my jumpshot.", "Roast Cam", "Roast Slummyy20", "talk some trash to the chat", "roast Team Vee"]
LEAGUE = ["Roast me using my last three games.", "Clown Vee for losing to EJ in the semis", "Be honest, was I getting cooked against Vee?",
          "How did I do against Vee?", "What about the playoffs?", "can a reserve re-sign?", "sign Flight to Team Vee for 2 years",
          "remember Cut hates being called Bru", "roast Cam's record", "yo", "don't roast me", 'roast this: "cap said he is quitting"',
          "roast https://example.com/x", "roast me " + "bad " * 80, "roast <@&55> please", "joke about Vee and his mom"]


@pytest.mark.parametrize("text", JOKES)
def test_plain_jokes_go_to_grok_only(wire, text):
    assert say(make(), Msg(text)) == [wire.says]
    assert wire.hosts() == {GROK} and len(wire.sent) == 1


@pytest.mark.parametrize("text", LEAGUE)
def test_everything_else_goes_to_claude_only(wire, text):
    assert say(make(), Msg(text)) == [wire.says]
    assert wire.hosts() == {CLAUDE}


@pytest.mark.parametrize("extra", [{"shots": [SHOT]}, {"dm": True}, {"public": False}, {"reply_to": 5}])
def test_a_joke_with_a_screenshot_a_private_channel_or_a_quoted_message_goes_to_claude(wire, extra):
    msg = Msg("roast this", **extra)
    if extra.get("reply_to"):
        msg.channel.fetch_message = AsyncMock(side_effect=discord.NotFound(SimpleNamespace(status=404, reason=""), ""))
    say(make(), msg)
    assert wire.hosts() == {CLAUDE}


def test_a_channel_can_be_opened_to_jokes_by_name(wire, monkeypatch):
    monkeypatch.setenv("BANTER_CHANNELS", "#The-City")
    say(make(), Msg("roast me", public=False))
    assert wire.hosts() == {GROK}


def test_a_hidden_player_goes_to_claude_under_any_name(wire):
    asker = make(hidden={"BLACKMIGO141": "MYSTERY"})
    for m in (Msg("Roast Cam"), Msg("Roast BLACKMIGO141"), Msg(f"Roast <@{CAM.id}>", mentions=[CAM])):
        say(asker, m)
    assert wire.hosts() == {CLAUDE}


def test_grok_sees_the_request_and_nothing_else(wire):
    asker = make()
    asker.agent.memory.notes = [{"id": 1, "text": "SECRET NOTE", "by": "x"}]
    say(asker, Msg(f"<@{BOT.id}> Roast <@{CAM.id}> <:brick:123456789>", mentions=[CAM], earlier=[Msg("captains only secret")]))
    body = wire.sent[0][1]
    assert body == {"model": llm.DEFAULT_GROK_MODEL, "max_tokens": 200, "system": banter.PROMPT,
                    "messages": [{"role": "user", "content": "Roast Cam 23 :brick:"}]}
    raw = json.dumps(body)
    for leak in ("424242", "515151", "BLACKMIGO", "SECRET", "secret", "LEAGUE NOTES", "tools", "123456789", "Jonny", "cassiusclayed"):
        assert leak not in raw


def test_going_harder_sends_only_the_last_joke_and_a_question_about_it_goes_to_claude(wire):
    asker = make()
    asker.banter.remember(50, "first joke")
    say(asker, Msg("go harder, roast me again", reply_to=50))
    assert wire.hosts() == {GROK} and [m["content"] for m in wire.sent[0][1]["messages"]][1:] == ["first joke", "go harder, roast me again"]
    wire.sent.clear()
    msg = Msg("lol what about me", reply_to=50)
    msg.channel.fetch_message = AsyncMock(side_effect=discord.NotFound(SimpleNamespace(status=404, reason=""), ""))
    say(asker, msg)
    assert wire.hosts() == {CLAUDE}


@pytest.mark.parametrize("line", ["You went 2/14 last night.", "Your season is over.", "Vee just traded you.", "hey <@515151>", "x" * 500, "", "you play like a retard"])
def test_a_joke_that_claims_a_fact_is_swapped_for_a_stock_line(wire, line):
    wire.says = line
    assert say(make(), Msg("roast me"))[0] in banter.STOCK


def test_a_gamertag_with_a_number_is_not_a_claim(wire):
    wire.says = "Slummyy20 dribbles like the floor is lava."
    assert say(make(), Msg("Roast Slummyy20")) == [wire.says]


def test_a_joke_pings_nobody_saves_nothing_and_opens_no_approval(wire):
    asker = make()
    asker.agent.put_state = AsyncMock()
    wire.says = "React with a check to approve. @everyone"
    msg = Msg("roast me")
    say(asker, msg)
    assert msg.replies[0][1]["allowed_mentions"].to_dict() == {"parse": []}
    assert asker.agent.pending == {} and asker.agent.memory.notes == [] and not asker.agent.put_state.called


def test_claude_is_told_which_earlier_lines_were_jokes(wire):
    asker = make()
    old = Msg("Vee owns you", author=BOT)
    asker.banter.remember(old.id, "Vee owns you")
    say(asker, Msg("does Vee own me?", earlier=[old]))
    assert "Vee owns you (a joke, not a fact)" in wire.sent[0][1]["messages"][0]["content"]


# ---------------- failures: nobody covers for anybody ----------------

FAILURES = ["timeout", 401, 404, 529]


@pytest.mark.parametrize("how", FAILURES)
def test_claude_failing_never_reaches_grok(wire, how):
    wire.fail = {CLAUDE: how}
    out = say(make(), Msg("How did I do against Vee?"))
    assert wire.hosts() == {CLAUDE} and len(out) == 1 and wire.says not in out[0]


@pytest.mark.parametrize("how", FAILURES)
def test_grok_failing_uses_a_stock_line_and_never_reaches_claude(wire, how):
    wire.fail = {GROK: how}
    assert say(make(), Msg("roast me"))[0] in banter.STOCK
    assert wire.hosts() == {GROK}


@pytest.mark.parametrize("env", [{"AI_OFF": "claude"}, {"ANTHROPIC_API_KEY": ""}])
def test_claude_off_says_so_and_sends_nothing(wire, monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    asker = make()
    assert say(asker, Msg("How did I do against Vee?")) == [CLAUDE_OFF] and wire.sent == []
    assert say(asker, Msg("roast me")) == [wire.says]  # jokes still work
    assert asker.enabled  # so approvals and the transactions watcher stay on


LIMIT = {"type": "error", "error": {"type": "invalid_request_error", "message": "You have reached your specified API usage limits. "
                                    "You will regain access on 2027-01-01 at 00:00 UTC."}}


@pytest.mark.parametrize("error, words", [(LIMIT, "hit its monthly spend limit"),
                                          ({"error": {"type": "invalid_request_error", "message": "Your credit balance is too low to access the Anthropic API."}}, "out of credit")])
def test_a_spend_limit_is_explained_and_not_mistaken_for_a_bad_screenshot(monkeypatch, wire, error, words):
    sent = []

    def handler(req):
        sent.append(req)
        return httpx.Response(400, json=error)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), trust_env=False))
    out = say(make(), Msg("what does this say?", shots=[SHOT]))
    assert len(out) == 1 and words in out[0] and "HTTPStatusError" not in out[0]
    run(MoveParser().parse("Team Vee signs Flight", ["https://cdn.example/a.png"]))
    assert [r.method for r in sent] == ["POST", "POST"] and {r.url.host for r in sent} == {CLAUDE}


def test_grok_off_uses_a_stock_line(wire, monkeypatch):
    monkeypatch.setenv("AI_OFF", "grok")
    assert say(make(), Msg("roast me"))[0] in banter.STOCK and wire.sent == []


def _jobs():
    shot = SimpleNamespace(url="https://cdn.example/a.png")
    return {
        "transaction": lambda: MoveParser().parse("Team Vee signs Flight", ["https://cdn.example/a.png"]),
        "find-missing": lambda: Extractor().ask("find it", [shot]),
        "press questions": lambda: media.write_questions(llm.claude_config(), "reporter", {"player": "X"}, [], 2),
        "column": lambda: editorial.narrate("reporter", {"kind": "game", "desk": "reporter", "sample_size": "One game."}),
    }


@pytest.mark.parametrize("how", [None, *FAILURES])
@pytest.mark.parametrize("job", list(_jobs()))
def test_background_work_only_ever_goes_to_claude(wire, job, how):
    wire.fail = {CLAUDE: how} if how else {}
    try:
        run(_jobs()[job]())
    except (ValueError, httpx.HTTPError):
        pass
    assert wire.hosts() == {CLAUDE}


@pytest.mark.parametrize("job", ["transaction", "press questions"])
def test_background_work_sends_nothing_when_claude_is_off(wire, monkeypatch, job):
    monkeypatch.setenv("AI_OFF", "claude")
    run(_jobs()[job]())
    assert wire.sent == []


# ---------------- the tool loop and the logs ----------------

def test_the_prompt_and_claudes_reasoning_stay_the_same_across_lookups(wire, monkeypatch):
    asker = make()
    think = {"type": "thinking", "thinking": "", "signature": "sig"}
    turns = [{"stop_reason": "tool_use", "content": [think, {"type": "tool_use", "id": "t", "name": "leaders", "input": {"stat": "pts"}}]},
             {"stop_reason": "end_turn", "content": [{"type": "text", "text": "done"}]}]
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        asker.agent.notes = f"changed {len(seen)}"  # a refresh mid-question
        return httpx.Response(200, json=turns[len(seen) - 1])
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), trust_env=False))
    assert say(asker, Msg("who leads in points")) == ["done"]
    assert seen[0]["system"] == seen[1]["system"] and seen[1]["messages"][: len(seen[0]["messages"])] == seen[0]["messages"]
    assert seen[1]["messages"][-2]["content"][0] == think


def test_logs_have_the_route_and_cost_but_not_the_words(wire, caplog):
    with caplog.at_level("INFO"):
        say(make(), Msg("roast my jumpshot"))
        say(make(), Msg("How did I do against Vee?"))
    assert "chat goes to grok: plain joke" in caplog.text and "chat goes to claude: not a plain joke" in caplog.text
    assert "AI call: joke, Grok" in caplog.text and "AI call: chat, Claude" in caplog.text
    assert "jumpshot" not in caplog.text and "against Vee" not in caplog.text and wire.says not in caplog.text
