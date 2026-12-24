"""Follow-ups keep their subject. Claude is a script here, so what's checked is what the bot hands it and what the bot saves."""
import asyncio
import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import httpx
import pytest

from pactbot import topics
from pactbot.ask import Asker
from pactbot.data import League
from pactbot.memory import MAX_NOTES, add_note, forget_note, kind, relevant
from pactbot.topics import from_lookup, merge, settle
from state_fakes import MemoryState

BOT = SimpleNamespace(id=99, name="PactBot", display_name="PactBot", bot=True)
JON = SimpleNamespace(id=1, name="omgimsobricked", display_name="omgimsobricked", global_name=None, nick=None, bot=False)
EJ = SimpleNamespace(id=2, name="wristfroze5379", display_name="wristfroze5379", global_name=None, nick=None, bot=False)
REAL_CLIENT = httpx.AsyncClient
D = dt.date(2026, 12, 24)


def run(coro):
    return asyncio.run(coro)


class Channel:
    type = discord.ChannelType.text

    def __init__(self, cid=33, public=True):
        self.id, self.name, self.public, self.log = cid, f"chan-{cid}", public, []

    def permissions_for(self, who):
        return SimpleNamespace(view_channel=self.public)

    async def typing(self):
        pass

    async def history(self, limit=10, before=None, **kw):
        for m in [m for m in reversed(self.log) if before is None or m.id < before.id][:limit]:
            yield m

    async def fetch_message(self, mid):
        for m in self.log:
            if m.id == mid:
                return m
        raise discord.NotFound(SimpleNamespace(status=404, reason=""), "")


class Msg:
    _id = 1000

    def __init__(self, text, author, channel, reply_to=None, embeds=()):
        Msg._id += 1
        self.id, self.content, self.author, self.channel = Msg._id, text, author, channel
        self.guild = SimpleNamespace(default_role=object(), id=7, text_channels=[], get_channel=lambda cid: channel)
        self.mentions, self.attachments, self.embeds, self.reactions, self.stickers = [BOT], [], list(embeds), [], []
        self.reference = SimpleNamespace(message_id=reply_to, resolved=None, channel_id=channel.id) if reply_to else None
        self.created_at = dt.datetime(2026, 12, 24, 20, tzinfo=dt.timezone.utc)
        channel.log.append(self)

    async def reply(self, text, **kw):
        return Msg(text, BOT, self.channel)


def text(s):
    return {"stop_reason": "end_turn", "content": [{"type": "text", "text": s}]}


def use(tool, /, **args):
    return {"stop_reason": "tool_use", "content": [{"type": "tool_use", "id": "t1", "name": tool, "input": args}]}


class Chat:
    """The bot with its storage. ask() scripts Claude's turns and returns (what Claude was sent first, the bot's message)."""

    def __init__(self, monkeypatch, state=None):
        self.script, self.sent, self.state = [], [], state or MemoryState()
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(self.answer), trust_env=False))
        monkeypatch.setenv("ANTHROPIC_API_KEY", "ak")
        monkeypatch.setenv("ALLOWED_USERNAMES", "omgimsobricked,wristfroze5379")
        for k in ("AI_OFF", "XAI_API_KEY", "ALLOWED_USER_IDS", "BANTER_CHANNELS", "LEAGUE_DATA_URL", "PACT_DATABASE_URL"):
            monkeypatch.delenv(k, raising=False)
        self.raw = json.loads((Path(__file__).parent.parent / "data" / "league.json").read_text())
        self.city = Channel()
        self.restart()

    def restart(self):
        league = League()
        league.maybe_refresh = lambda: None
        league.raw = self.raw
        self.bot = Asker(SimpleNamespace(user=BOT), league)
        self.bot.agent.state = self.state
        self.bot.agent.notes, self.bot.agent.notes_at = "NOTES", 9e18
        self.bot.agent.ids.load = self.bot.agent.ids.flush = AsyncMock(return_value=True)

    def answer(self, req):
        self.sent.append(json.loads(req.content))
        return httpx.Response(200, json=self.script.pop(0))

    def ask(self, words, *turns, by=JON, channel=None, reply_to=None):
        channel = channel or self.city
        self.script[:], start = list(turns) or [text("ok")], len(self.sent)
        self.bot.last.clear()
        run(self.bot.handle(Msg(f"<@{BOT.id}> {words}", by, channel, reply_to)))
        first = self.sent[start]["messages"][-1] if len(self.sent) > start else None
        # Later rounds are appended to the same list, so find the question itself.
        asked = next((m for m in (self.sent[start]["messages"] if first else []) if isinstance(m["content"], list) and m["content"][0].get("type") == "text"), None)
        return (asked["content"][0]["text"] if asked else ""), channel.log[-1]

    def saved(self):
        return self.state.files["topics.json"][0]["topics"]

    def noise(self, n=20):
        for i in range(n):
            Msg(f"unrelated chatter {i}", EJ, self.city)


VS_VEE = use("versus", player="omgimsobricked", opponent="Vee", season="3", stage="regular")


@pytest.fixture
def chat(monkeypatch):
    c = Chat(monkeypatch)
    c.first = c.ask("How did we do against Vee when I was on Ahmad in Season 3?", VS_VEE, text("Split it."))[1]
    return c


# ---------------- the conversation in the brief ----------------

def test_the_record_holds_names_filters_and_game_ids_and_no_scores(chat):
    (rec,) = chat.saved()
    assert rec["subject"] == {"player": "omgimsobricked", "team": "Team Ahmad", "opponent": "Team Vee"}
    assert rec["filter"] == {"season": "3", "stage": "regular"} and rec["games"] == [322, 337] and rec["asked"] == "versus"
    assert rec["where"] == "7/33/1" and rec["reply_to"] == [str(chat.first.id)] and rec["waiting_on"] == []
    for leak in ("45", "58", "Split it", "How did we do"):
        assert leak not in json.dumps({k: v for k, v in rec.items() if k not in ("checked_at", "reply_to")})


@pytest.mark.parametrize("restart", [False, True])
def test_the_follow_up_still_has_both_games_after_20_messages_and_a_restart(chat, restart):
    chat.noise()
    if restart:
        chat.restart()
    sent, _ = chat.ask("What did I average against them?", text("17.5"))
    history = json.dumps(chat.sent[-1]["messages"][0])
    assert "Vee" not in history and "unrelated chatter" in history  # the chat history alone has lost it
    assert "omgimsobricked for Team Ahmad against Team Vee. Season 3, regular season" in sent
    assert "17.5 pts" in sent and "(id 322" in sent and "(id 337" in sent
    assert chat.saved()[-1]["games"] == [322, 337] and len(chat.saved()) == 2


def test_a_two_way_question_is_remembered_until_it_is_answered(chat):
    chat.ask("What about EJ?", text("Your games against EJ, or how EJ did against Vee?"))
    assert chat.saved()[-1]["waiting_on"] == ["Team EJ"] and chat.saved()[-1]["subject"]["opponent"] == "Team Vee"
    chat.noise()
    chat.restart()
    sent, _ = chat.ask("EJ against Vee.", use("versus", team="EJ", opponent="Vee", season="3"), text("Two each."))
    assert "You had just asked them what they meant by Team EJ" in sent
    got = json.dumps(chat.sent[-1]["messages"])
    assert "Team EJ against Team Vee, Season 3" in got and "4 games, 2-2" in got and "Regular season: 2 games, 2-0" in got
    rec = chat.saved()[-1]
    assert rec["subject"] == {"player": None, "team": "Team EJ", "opponent": "Team Vee"} and len(rec["games"]) == 4 and rec["waiting_on"] == []


def test_a_corrected_box_score_fixes_the_next_answer(chat):
    game = next(g for g in chat.raw["seasons"]["3"]["games"] if g["id"] == 322)
    line = next(p for sd in game["sides"] for p in sd["players"] if p["p"] == "omgimsobricked")
    line["pts"] = int(line["pts"]) + 2
    assert "18.5 pts" in chat.ask("What did I average against them?")[0]


def test_a_new_game_between_them_is_pointed_out(chat):
    game = next(g for g in chat.raw["seasons"]["3"]["games"] if g["id"] == 322)
    chat.raw["seasons"]["3"]["games"].append({**game, "id": 399, "label": "Game 99"})
    assert "New since they last asked: game id 399" in chat.ask("What did I average against them?")[0]


# ---------------- whose conversation it is ----------------

def test_two_admins_in_one_channel_each_keep_their_own(chat):
    chat.ask("How did I do against Ahmad in Season 3?", use("versus", player="wristfroze5379", opponent="Ahmad", season="3"), text("Fine."), by=EJ)
    jon, _ = chat.ask("what did I average?")
    ej, _ = chat.ask("what did I average?", by=EJ)
    assert "omgimsobricked for Team Ahmad against Team Vee" in jon and "against Team Ahmad" not in jon
    assert "wristfroze5379" in ej and "against Team Ahmad" in ej and "against Team Vee" not in ej


def test_replying_to_an_older_answer_brings_that_one_back(chat):
    chat.ask("How is LILVEEJR doing?", use("player", name="LILVEEJR", season="3"), text("Fine."))
    assert "LILVEEJR. Season 3" in chat.ask("and rebounds?")[0]
    back, _ = chat.ask("what about the averages here?", reply_to=chat.first.id)
    assert "against Team Vee. Season 3, regular season" in back and "Someone else" not in back


def test_someone_else_replying_gets_the_games_but_is_told_who_i_means(chat):
    sent, _ = chat.ask("what did I average in those?", by=EJ, reply_to=chat.first.id)
    assert "against Team Vee" in sent and '"I" and "me" now mean wristfroze5379' in sent


def test_a_reply_to_any_other_message_does_not_drag_in_the_last_subject(chat):
    other = Msg("Tone is washed", EJ, chat.city)
    assert "What this conversation was about" not in chat.ask("is that true?", reply_to=other.id)[0]


def test_a_private_channel_and_a_public_one_never_share(chat):
    captains = Channel(44, public=False)
    assert "What this conversation was about" not in chat.ask("what did I average against them?", channel=captains)[0]
    said = chat.ask("How is LILVEEJR doing?", use("player", name="LILVEEJR"), text("Fine."), channel=captains)[1]
    assert "LILVEEJR" not in chat.ask("what did I average against them?")[0]
    assert "LILVEEJR" not in chat.ask("and him?", reply_to=said.id)[0]


# ---------------- ending a subject ----------------

@pytest.mark.parametrize("words", ["new topic", "New topic.", "change the subject"])
def test_new_topic_clears_it_without_calling_an_ai(chat, words):
    calls = len(chat.sent)
    assert chat.ask(words)[1].content == "New topic. What do you need?" and len(chat.sent) == calls
    sent, _ = chat.ask("what did I average against them?")
    assert "They asked for a new topic" in sent and "Team Vee" not in sent
    assert "against Team Vee" in chat.ask("what did I average here?", reply_to=chat.first.id)[0]


def test_new_topic_with_a_question_answers_the_question(chat):
    sent, _ = chat.ask("new topic: how is LILVEEJR doing?")
    assert ": how is LILVEEJR doing?" in sent and "new topic: " not in sent and "They asked for a new topic" in sent


def test_a_subject_lasts_a_day(chat, monkeypatch):
    later = topics.now() + topics.LASTS + 60
    monkeypatch.setattr(topics, "now", lambda: later)
    assert "What this conversation was about" not in chat.ask("what did I average against them?")[0]


def test_old_records_are_dropped_past_the_limits():
    rec = lambda who, at: {"where": f"7/33/{who}", "checked_at": at, "reply_to": [str(at)], "subject": {}}
    kept = merge([rec(1, i) for i in range(30)], [rec(2, 5)], ["junk", {"where": 5}], at=40)
    assert [r["checked_at"] for r in kept if r["where"] == "7/33/1"] == list(range(30 - topics.PER_PERSON, 30))
    assert len([r for r in kept if r["where"] == "7/33/2"]) == 1
    assert len(merge([rec(i, i) for i in range(500)], at=600)) == topics.KEEP


# ---------------- storage ----------------

def test_storage_going_down_still_answers_and_remembers_until_a_restart(monkeypatch):
    c = Chat(monkeypatch, MemoryState(down="server_error"))
    assert c.ask("vee?", VS_VEE, text("Split it."))[1].content == "Split it."
    assert "against Team Vee" in c.ask("what did I average against them?")[0]


def test_two_copies_of_the_bot_saving_at_once_both_keep_their_record(chat):
    other = Chat.__new__(Chat)
    other.__dict__.update(chat.__dict__)
    other.restart()
    run(other.bot.agent.topics.load())
    chat.ask("How is LILVEEJR doing?", use("player", name="LILVEEJR"), text("Fine."))
    other.ask("How did I do against Ahmad?", use("versus", player="wristfroze5379", opponent="Ahmad"), text("Fine."), by=EJ)
    assert [r["subject"]["player"] for r in other.saved()] == ["omgimsobricked", "LILVEEJR", "wristfroze5379"]


# ---------------- what counts as a subject ----------------

def test_lookups_that_find_nothing_are_not_a_subject(chat):
    agent = chat.bot.agent
    for name, args in (("versus", {"player": "omgimsobricked", "opponent": "Vee", "season": "7"}), ("versus", {"player": "zzzzqqqq", "opponent": "Vee"}),
                       ("game", {"label": "Game 900"}), ("team", {"team": "zzzz"}), ("leaders", {"stat": "pts"}), ("versus", {})):
        assert from_lookup(agent, name, args) is None, name


def test_the_most_telling_lookup_wins_and_the_rest_are_kept_as_also(chat):
    agent = chat.bot.agent
    a, b = (from_lookup(agent, "player", {"name": n}) for n in ("omgimsobricked", "LILVEEJR"))
    both = settle(None, [a, b], [], "3", "")
    assert both["subject"]["player"] == "omgimsobricked" and both["also"] == ["LILVEEJR"]
    vs = from_lookup(agent, "versus", {"player": "LILVEEJR", "opponent": "EJ"})
    assert settle(None, [a, vs], [], "3", "")["asked"] == "versus"


def test_an_answer_from_the_attached_facts_sets_the_subject_too():
    rec = settle(None, [], [("Team Vee", True)], "3", "They stink.")
    assert rec["subject"]["team"] == "Team Vee" and rec["filter"]["season"] == "3"
    assert settle(None, [], [], "3", "yo") is None


def test_one_game_is_looked_up_by_its_id(chat):
    chat.ask("show me game 22", use("game", label="Game 22", season="3"), text("Here."))
    assert chat.saved()[-1]["games"] == [322]
    assert "Season 3. Game 22" in chat.ask("who led it?")[0]


def test_a_player_hidden_since_then_stays_hidden(chat):
    chat.raw["hidden"] = {"omgimsobricked": "MYSTERY"}
    sent, _ = chat.ask("what did I average against them?")
    assert "MYSTERY" in sent and "pts" not in sent


# ---------------- Game Night posts ----------------

def test_replying_to_a_game_night_post_points_at_that_matchup(chat):
    night = SimpleNamespace(about=AsyncMock(return_value={"season": "s4", "a": "Team EJ", "b": "Team Vee", "game_id": 0}))
    chat.bot.agent.game_center = SimpleNamespace(night=night)
    post = Msg("", BOT, chat.city, embeds=[SimpleNamespace(type="rich", title="EJ vs Vee", description="Preview words")])
    sent, _ = chat.ask("who won last time?", reply_to=post.id)
    assert "Team EJ against Team Vee. every season" in sent and "Game Night post" in sent and "EJ vs Vee Preview words" in sent
    night.about.assert_awaited_once_with(post.id, 33)
    night.about.return_value = {"season": "s3", "a": "Team EJ", "b": "Team Vee", "game_id": 330}
    assert "Season 3. Game" in chat.ask("who led it?", reply_to=post.id)[0]
    night.about.side_effect = RuntimeError("db")
    assert "What this conversation was about" not in chat.ask("who led it?", reply_to=post.id)[0]


# ---------------- saved notes ----------------

def test_jokes_make_room_before_league_lore_and_rulings():
    notes = [{"id": 1, "text": "Reserves can be cut any time, ruling from Cut", "by": "cut", "at": "2026-12-01"},
             {"id": 2, "text": "Jolo is called Big Jo", "by": "cut", "at": "2026-12-01"}]
    for i in range(MAX_NOTES + 5):
        notes, said = add_note(notes, f"joke number {i}", "x", D, type="joke")
    assert [n["id"] for n in notes[:2]] == [1, 2] and len(notes) == MAX_NOTES and "dropped note #" in said
    assert [kind(n) for n in notes[:2]] == ["ruling", "lore"]
    full = [{"id": i, "text": f"ruling {i}", "type": "ruling"} for i in range(1, MAX_NOTES + 1)]
    kept, said = add_note(full, "a joke", "x", D, type="joke")
    assert kept == full and "wasn't saved" in said


def test_only_notes_that_fit_are_sent_and_rulings_always_are(chat):
    m = chat.bot.agent.memory
    m.notes = [{"id": 1, "text": "Slummyy20 hates being called Slim", "type": "lore"}, {"id": 2, "text": "Cut ruled reserves can be cut any time", "type": "ruling"},
               {"id": 3, "text": "omgimsobricked bricks free throws", "type": "joke"}]
    m.loaded_at = 9e18
    sent, _ = chat.ask("what did I average against them?")
    assert "#2 (ruling" in sent and "#3 (joke" in sent and "Slummyy20" not in sent and "1 more saved" in sent
    assert "hates being called" not in chat.sent[-1]["system"]
    chat.ask("what do you remember?", use("notes"), text("Plenty."))
    assert "Slummyy20 hates" in json.dumps(chat.sent[-1]["messages"][-1])


@pytest.mark.parametrize("said, hit", [("how is EJ doing", True), ("cut said what?", True), ("is this the one", False), ("who won last game", False)])
def test_short_names_match_and_filler_words_do_not(said, hit):
    assert bool(relevant([{"id": 1, "text": "Cut thinks EJ won the last one", "type": "lore"}], said)) is hit


def test_the_newest_rulings_win_when_there_are_too_many():
    notes = [{"id": i, "text": f"ruling {i}", "type": "ruling"} for i in range(1, 40)] + [{"id": 40, "text": "Jolo joke", "type": "joke"}]
    picked = relevant(notes, "what about jolo?", limit=5)
    assert [n["id"] for n in picked] == [36, 37, 38, 39, 40]


def test_a_note_from_a_private_channel_stays_there(chat):
    captains = Channel(44, public=False)
    chat.ask("remember this", use("remember", note="Secret: Tone is trading Cam", type="lore"), text("Got it."), channel=captains)
    (note,) = chat.state.files["memory.json"][0]["notes"]
    assert note["only_in"] == "7/44" and note["type"] == "lore" and note["by"] == "omgimsobricked"
    assert "Secret" in chat.ask("is tone trading anyone?", channel=captains)[0]
    assert "Secret" not in chat.ask("is tone trading anyone?")[0]
    chat.ask("what do you remember?", use("notes"), text("Nothing."))
    assert "Secret" not in json.dumps(chat.sent[-1]["messages"][-1])
    assert forget_note([note], "secret", "cutcarter", True)[0] == [note]
    assert add_note([note], "public words", "cutcarter", D, replaces=1)[0][0]["text"] == note["text"]
