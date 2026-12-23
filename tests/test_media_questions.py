"""Player media questions: asking, answering as a non-admin, saving, and drafting the column. No Discord, AI or live data."""
import asyncio
import contextlib
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from discord import app_commands

from pactbot import editorial, llm, media
from pactbot.data import League
from pactbot.editorial_facts import CARRIED, packet_for_interview, player_background, prompt_for, question_problem, team_background, validate_article
from pactbot.identity import Identity
from pactbot.postgres_state import PostgresState
from pactbot.state import StateError
from tests.state_fakes import MemoryState
from tests.test_league_schema import LocalPostgres, connect
from tests.test_my_pact_auth import apply_auth_stack

ROOT = Path(__file__).resolve().parents[1]
CFG = llm.AIConfig("xai", "k", "big", llm.XAI_URL, "Grok", "quick")
GOOD_QS = ["How does it feel being the guy everybody hunts now?", "Which defender gave you the most trouble?",
           "What are you still chasing?", "Who on your roster gets overlooked?", "Why should anybody believe you do it again?"]


def run(coro):
    return asyncio.run(coro)


def user(uid, name, admin=False):
    return SimpleNamespace(id=uid, name=name, display_name=name, global_name=name, nick=None, bot=False, admin=admin)


PLAYER, ADMIN, OTHER = user(7, "JohnnyNoHands"), user(1, "boss", True), user(8, "IvFlight")


class Agent:
    """The parts of the real agent media questions use, over in-memory storage."""
    from pactbot.agent import Agent as Real
    get_state, put_state = Real.get_state, Real.put_state

    def __init__(self, league, state=None):
        self.league, self.ai = league, CFG
        self.state = state or MemoryState({"links.json": {}})
        self._state_sha = {}
        self.ids = Identity(self, league)
        self.found = None

    async def alert(self, err):
        pass

    async def find_person(self, msg, name):
        return self.found


class Channel:
    id = 5

    def __init__(self):
        self.sent = []

    @contextlib.asynccontextmanager
    async def typing(self):
        yield

    async def fetch_message(self, mid):
        return next(m for m in self.sent if m.id == mid)

    async def send(self, text, view=None, allowed_mentions=None):
        m = SimpleNamespace(id=1000 + len(self.sent), text=text, view=view, mentions=allowed_mentions, edit=AsyncMock(), delete=AsyncMock())
        self.sent.append(m)
        return m


def inter(who, message, channel=None):
    return SimpleNamespace(user=who, message=message, channel=channel, edit_original_response=AsyncMock(), followup=SimpleNamespace(send=AsyncMock()),
                           response=SimpleNamespace(send_message=AsyncMock(), send_modal=AsyncMock(), defer=AsyncMock(), edit_message=AsyncMock()))


def said(mock):
    return mock.call_args.args[0]


@pytest.fixture
def league():
    lg = League()
    lg.load()
    lg.maybe_refresh = lambda: None
    return lg


def article(facts):
    """A clean article in the shape Grok is asked for."""
    who = facts["player"]
    return {"headline": f"{who} isn't backing down", "dek": "The rest of the league has been told.",
            "paragraphs": [f"{who} walked in calm and stayed that way.", *(f'"{qa["answer"]}" {who} said.' for qa in facts["interview"]),
                           "The league heard it.", "Now somebody has to answer."]}


@pytest.fixture
def ai(monkeypatch):
    """Fake AI writer: questions or a column, whichever the prompt is for."""
    calls = []

    async def fake(http, cfg, system, prompt, max_tokens=8000, effort=None):
        calls.append((cfg.model, system, prompt))
        if "You are the editor" in system:
            return json.dumps({"keep": list(range(1, len(re.findall(r"^\d+\. ", prompt.split("QUESTIONS\n")[1], re.M)) + 1)), "cut": {}})
        if '"questions"' in system:
            return json.dumps({"questions": GOOD_QS})
        who = re.search(r"You interviewed (.+?)\. Write", system)[1]
        said = re.findall("^" + re.escape(who) + " said: (.+)$", prompt, re.M)
        return json.dumps(article({"player": who, "interview": [{"answer": a} for a in said]}))
    monkeypatch.setattr(llm, "complete_text", fake)
    return calls


def make(league, state=None):
    return media.Media(Agent(league, state), league, lambda u: getattr(u, "admin", False))


class Store:
    db = SimpleNamespace(configured=True)
    rows: list = []

    async def find_article(self, journalist_id, fact_hash):
        return next((dict(r) for r in self.rows if r["journalist_id"] == journalist_id and r["fact_hash"] == fact_hash), None)

    async def count_today(self):
        return len(self.rows)

    async def insert_article(self, row):
        self.rows.append(row)
        return row["slug"]

    async def status_of(self, slug):
        return next((r["status"] for r in self.rows if r["slug"] == slug), None)

    async def replace_draft(self, slug, row):
        next(r for r in self.rows if r["slug"] == slug).update({**row, "slug": slug})
        return True


@pytest.fixture
def store(monkeypatch):
    s = Store()
    s.rows = []
    monkeypatch.setattr(editorial, "EditorialStore", lambda: s)
    return s


async def ask(m, ch, **kw):
    """Ask, then have an admin approve the set. Returns the post the player answers."""
    assert await m.ask(ch, PLAYER, **kw) == ""
    await approve(m, ch)
    return ch.sent[-1]


async def approve(m, ch, who=ADMIN, note=None):
    note = note or ch.sent[-1]
    m.client = m.client or SimpleNamespace(get_channel=lambda _id: ch)
    i = inter(who, note, ch)
    s = await m.session(note.id)
    await m.approve(i, note.id, s, s["questions"])
    return i


async def answer(m, post, values, who=PLAYER):
    i = inter(who, post)
    await m.submit(i, post.id, values)
    await asyncio.gather(*m.tasks)
    return i


# ---------------- questions

def test_question_checks():
    facts = {"player": "JohnnyNoHands", "seasons": [{"season": "Season 3", "points": 21.4}]}
    assert question_problem("You put up 21.4 in Season 3, so what's left?", facts) is None
    assert "ungrounded number 40" in question_problem("Why did you drop 40?", facts)
    for bad in ("Say hi.", 'Did you say "trade me"?', "How's the family?", "Is @everyone scared?", "See https://x.co?"):
        assert question_problem(bad, facts)


def test_background_uses_league_data_and_hides_hidden_players(league):
    league.raw["seasons"]["3"].update(champion="Team Algorithm", awards=[{"award": "MVP", "players": ["JohnnyNoHands"]}])
    facts = player_background(league, "JohnnyNoHands")
    last = facts["seasons"][-1]
    assert facts["awards"] == ["S3 MVP"] and last["season"] == "Season 3" and last["won_title"] is True and facts["last_game"]["result"]
    hidden = next(iter(league.raw["hidden"]))
    assert not {"seasons", "last_game"} & set(player_background(league, hidden))


def test_team_questions_use_team_facts(league, ai, store):
    league.raw["seasons"]["3"]["captains"] = {"Team Algorithm": "SLIMEMAL80"}
    league.raw["contracts_s4"] = [{"team": "Team Algorithm", "used": 9, "cap": 13, "rows": [
        ["Johnny", "JohnnyNoHands", "3 yrs (2 left)", "2 yrs", "ok", ""], ["Gone", "IvFlight", "Traded", None, "ok", ""]]}]
    league.raw["transactions"] = [{"d": "Nov 1", "team": "Team Algorithm", "type": "Signed", "who": ["A", "B"], "note": "Mal's roster post. Date not given."},
                                  {"d": "Dec 1", "team": "Team Algorithm", "type": "Signed", "who": ["IvFlight"], "note": "Gamertag needed."},
                                  {"d": "Dec 2", "team": "Team Vee", "type": "Trade", "who": ["CashoutAC"], "note": "Vee sends AC to Algorithm."},
                                  {"d": "Dec 3", "team": "Team Vee", "type": "Cut", "who": ["CashoutAC"], "note": "Vee cuts AC."}]
    facts = team_background(league, "SLIMEMAL80")
    assert facts["role"] == "captain" and facts["team"] == "Team Algorithm" and facts["results"] and facts["last_games"]
    deals = {r["gamertag"]: r.get("contract") for r in facts["roster"]}
    assert deals["JohnnyNoHands"] == "3 yrs (2 left)" + CARRIED
    assert "last_played" not in next((r for r in facts["roster"] if r["gamertag"] == "SLIMEMAL80"), {})
    assert [m["date"] for m in facts["recent_moves"]] == ["Dec 1", "Dec 2"]
    assert facts["recent_moves"][0]["move"] == "Team Algorithm signed IvFlight."   # editor's notes stay out
    assert team_background(league, "JohnnyNoHands")["role"] == "player"
    league.raw["hidden"] = {"JohnnyNoHands": "X"}
    assert "last_played" not in next(r for r in team_background(league, "SLIMEMAL80")["roster"] if r["gamertag"] == "JohnnyNoHands")
    assert team_background(league, "NobodyHere") is None

    async def go():
        m, ch, cap = make(league), Channel(), user(9, "SLIMEMAL80")
        m.agent.found = cap
        msg = SimpleNamespace(guild=object(), channel=ch, author=ADMIN)
        assert await m.ask_from_chat(msg, {"player": "@Mal", "about": "team"}) == ""
        assert "about Team Algorithm, not about themselves" in ai[0][1] and "Algorithm" in ai[0][2] and "season4_tokens" not in ai[0][2]
        await approve(m, ch)
        await answer(m, ch.sent[-1], ["We kept the core."], who=cap)
        assert store.rows[0]["headline"] == "SLIMEMAL80 isn't backing down"
        assert store.rows[0]["related_teams"] == ["Team Algorithm"]
        await m.ask(ch, cap)
        assert "not about themselves" not in ai[-2][1]
    run(go())


TOLD = [{"kind": "finish", "facts": "Algorithm are the defending champions.", "asks": "can they do it again"}]


def scripted(monkeypatch, *replies):
    """The AI gives these replies in order. Returns the (model, system, user) of each call."""
    calls, left = [], list(replies)

    async def fake(http, cfg, system, user, **k):
        calls.append((cfg.model, system, user))
        got = left.pop(0)
        if isinstance(got, Exception):
            raise got
        return got if isinstance(got, str) else json.dumps(got)
    monkeypatch.setattr(llm, "complete_text", fake)
    return calls


def write(count=2, desk="reporter", **kw):
    return run(media.write_questions(CFG, desk, {"player": "X"}, TOLD, count, **kw))


def test_the_editor_picks_and_orders_the_questions(monkeypatch):
    calls = scripted(monkeypatch, {"questions": GOOD_QS}, {"keep": [4, 2], "cut": {"1": "asked of everybody"}})
    assert write() == ([GOOD_QS[3], GOOD_QS[1]], True)
    assert [c[0] for c in calls] == ["big", "big"]             # both passes use the stronger model
    assert "defending champions" in calls[0][2] and "defending champions" in calls[1][2]


def test_a_second_round_fills_what_the_editor_cut(monkeypatch):
    calls = scripted(monkeypatch, {"questions": GOOD_QS[:3]}, {"keep": [2], "cut": {"1": "asked of everybody", "3": "vague"}},
                     {"questions": [GOOD_QS[1], *GOOD_QS[3:]]}, {"keep": [2]})
    assert write() == ([GOOD_QS[1], GOOD_QS[4]], True)
    assert "asked of everybody" in calls[2][2] and GOOD_QS[1] in calls[2][2].split("ALREADY CHOSEN")[1]
    # Still short after that: fewer good ones, never a weak one to fill the list.
    scripted(monkeypatch, {"questions": GOOD_QS[:3]}, {"keep": [2]}, {"questions": GOOD_QS[3:]}, {"keep": []})
    assert write() == ([GOOD_QS[1]], True)


def test_unedited_questions_are_labeled(monkeypatch):
    for broken in ("not json", RuntimeError("down"), {"keep": [99]}):
        scripted(monkeypatch, {"questions": GOOD_QS}, broken)
        assert write() == (GOOD_QS[:2], False)
    s = {"desk": "reporter", "player": "X", "questions": GOOD_QS[:2], "count": 5, "edited": False}
    assert "read these closely" in media.review_text(s) and "Only 2 were good enough" in media.review_text(s)
    assert "closely" not in media.review_text({**s, "edited": True})


def test_the_quick_model_only_steps_in_when_the_main_one_gives_nothing(monkeypatch):
    calls = scripted(monkeypatch, "", {"questions": GOOD_QS}, {"keep": [1, 2]})
    assert write() == (GOOD_QS[:2], True) and [c[0] for c in calls] == ["big", "quick", "big"]
    scripted(monkeypatch, "", "")
    assert write() == ([], True)


def test_post_pings_only_the_player_and_saves(league, ai):
    m, ch = make(league), Channel()
    post = run(ask(m, ch, desk="hater", topic="the repeat"))
    assert "Dax Bramble" in post.text and "<@7>" in post.text and all(q in post.text for q in GOOD_QS)
    assert [u.id for u in post.mentions.users] == [7] and post.mentions.everyone is False
    saved = m.agent.state.files["media.json"][0]["sessions"][str(post.id)]
    assert saved["player"] == "JohnnyNoHands" and saved["status"] == "open"
    assert ai[0][0] == "big" and "the repeat" in ai[0][2]


def test_nobody_is_pinged_before_an_admin_approves(league, ai):
    async def go():
        m, ch = make(league), Channel()
        assert await m.ask(ch, PLAYER, by="boss", by_id=1) == ""
        note = ch.sent[0]
        assert "<@7>" not in note.text and not any(q in note.text for q in GOOD_QS)      # the player can see this post
        assert [u.id for u in note.mentions.users] == [1] and note.view.children[0].custom_id == "media:review"
        for who in (PLAYER, OTHER):
            i = inter(who, note, ch)
            await m.open_review(i)
            assert "admin" in said(i.response.send_message) and "view" not in i.response.send_message.call_args.kwargs
            await m.approve(i, note.id, m.sessions[str(note.id)], GOOD_QS)
            await m.discard(i, note.id)
            await m.write_again(i, note.id, m.sessions[str(note.id)])
        i = inter(PLAYER, note, ch)
        await m.open_form(i)
        i.response.send_modal.assert_not_awaited()
        assert len(ch.sent) == 1 and m.sessions[str(note.id)]["status"] == "pending"

        fresh = make(league, m.agent.state)   # the button still works after a restart
        fresh.client = SimpleNamespace(get_channel=lambda _id: ch)
        i = inter(ADMIN, note, ch)
        await fresh.open_review(i)
        shown = i.response.send_message.call_args
        assert all(q in shown.args[0] for q in GOOD_QS) and shown.kwargs["ephemeral"] is True
        panel = shown.kwargs["view"]
        assert [o.value for o in panel.leave_out.options] == list("01234")
        panel.to_components()
        i = inter(ADMIN, None, ch)
        panel.leave_out._values = ["1"]
        await panel.leave_out.callback(i)
        assert "~~2." in i.response.edit_message.call_args.kwargs["content"]
        await panel.post.callback(i)
        post = ch.sent[1]
        assert "<@7>" in post.text and GOOD_QS[1] not in post.text and [u.id for u in post.mentions.users] == [7]
        assert fresh.sessions[str(post.id)]["status"] == "open" and fresh.sessions[str(post.id)]["approved_by"] == "boss"
        note.delete.assert_awaited()
        assert "has been tagged" in i.edit_original_response.call_args.kwargs["content"]
        await panel.post.callback(i)          # a second press posts nothing
        assert len(ch.sent) == 2 and "already handled" in i.edit_original_response.call_args.kwargs["content"]
    run(go())


def test_an_admin_can_get_new_ones_or_throw_them_away(league, ai, monkeypatch):
    async def go():
        m, ch = make(league), Channel()
        m.client = SimpleNamespace(get_channel=lambda _id: ch)
        await m.ask(ch, PLAYER, topic="the repeat", count=2)
        note, first = ch.sent[0], m.sessions[str(ch.sent[0].id)]
        fresh = ["Who has your back when it gets loud?", "Which rival do you respect most?"]
        calls = scripted(monkeypatch, {"questions": [GOOD_QS[0], *fresh]}, {"keep": [1, 2]})
        i = inter(ADMIN, None, ch)
        await m.write_again(i, note.id, first)
        assert m.sessions[str(note.id)]["questions"] == fresh and fresh[0] in i.edit_original_response.call_args.kwargs["content"]
        assert GOOD_QS[0] in calls[0][2].split("TURNED DOWN")[1] and "the repeat" in calls[0][2]
        i = inter(ADMIN, None, ch)
        await m.approve(i, note.id, first, first["questions"])       # a panel opened before the rewrite
        assert len(ch.sent) == 1 and "changed" in i.edit_original_response.call_args.kwargs["content"]
        scripted(monkeypatch, "", "")
        await m.write_again(i, note.id, m.sessions[str(note.id)])
        assert "still here" in i.edit_original_response.call_args.kwargs["content"] and m.sessions[str(note.id)]["questions"] == fresh
        await m.discard(i, note.id)
        note.delete.assert_awaited()
        assert m.sessions[str(note.id)]["status"] == "discarded" and len(ch.sent) == 1
    run(go())


def test_a_failed_post_leaves_the_set_waiting(league, ai):
    async def go():
        m, ch = make(league), Channel()
        await m.ask(ch, PLAYER)
        send, ch.send = ch.send, AsyncMock(side_effect=discord.Forbidden(SimpleNamespace(status=403, reason="no"), "no"))
        i = await approve(m, ch)
        assert "permission" in i.edit_original_response.call_args.kwargs["content"]
        assert m.sessions[str(ch.sent[0].id)]["status"] == "pending"
        ch.send = send
        await approve(m, ch)
        assert len(ch.sent) == 2 and "<@7>" in ch.sent[1].text
    run(go())


def test_nothing_is_posted_when_it_cannot_work(league, ai, monkeypatch):
    ch = Channel()
    assert "gamertag" in run(make(league).ask(ch, user(55, "who dis")))
    assert run(make(league, MemoryState(down="server_error")).ask(ch, PLAYER)) == media.STORAGE_DOWN
    monkeypatch.setattr(llm, "complete_text", AsyncMock(return_value=""))
    assert "usable questions" in run(make(league).ask(ch, PLAYER))
    assert ch.sent == []


def test_only_players_and_captains_get_tagged(league, ai):
    async def go():
        m, ch = make(league), Channel()
        m.agent.ids.links["by_id"].update({"60": "JustWatching", "61": "NewCaptain"})
        assert "isn't a player or captain" in await m.ask(ch, user(60, "fan"))
        assert "isn't a player or captain" in await m.ask(ch, user(61, "cap"))
        league.raw["seasons"]["3"]["captains"] = {"Team New": "NewCaptain"}
        assert await m.ask(ch, user(61, "cap")) == "" and len(ch.sent) == 1
        m.agent.found = PLAYER  # even if a name lookup would land on somebody
        msg = SimpleNamespace(guild=object(), channel=ch, author=ADMIN, role_mentions=[SimpleNamespace(name="Team Vee")])
        for name in ("<@&123>", "@everyone", "here", "@Team Vee"):
            assert "not a role" in await m.ask_from_chat(msg, {"player": name})
        assert len(ch.sent) == 1
    run(go())


@pytest.mark.parametrize("ping", ["@everyone", "@here", "<@&123>", "<@8>"])
def test_topic_and_questions_cannot_ping_anyone_else(league, monkeypatch, ping):
    async def fake(*a, **k):
        return json.dumps({"questions": [f"What do you say to {ping}?", GOOD_QS[0]]})
    monkeypatch.setattr(llm, "complete_text", fake)
    m, ch = make(league), Channel()
    post = run(ask(m, ch, topic=f"ask about {ping}"))
    assert ping not in post.text and GOOD_QS[0] in post.text
    allowed = post.mentions.to_dict()
    assert allowed["users"] == [7] and allowed.get("parse", []) == [] and not allowed.get("roles")


def test_someone_else_submitting_the_form_is_refused(league, ai, store):
    async def go():
        m, ch = make(league), Channel()
        post = await ask(m, ch)
        for who in (OTHER, ADMIN):
            await answer(m, post, ["not mine to answer"], who=who)
        assert m.sessions[str(post.id)]["answers"] == [] and not store.rows
    run(go())


def test_unsaved_post_is_taken_down(league, ai):
    m, ch = make(league), Channel()
    m.agent.put_state = AsyncMock(return_value=False)
    assert run(m.ask(ch, PLAYER)) == media.STORAGE_DOWN
    ch.sent[0].delete.assert_awaited()


CHAMPS = {"about": "team", "player": "SLIMEMAL80", "team": "Team Algorithm", "role": "captain", "now": "It is the offseason. Season 4 has not started.",
          "results": [{"season": "Season 3", "record": "10-4", "finish": "WON THE TITLE, beating Team Vee 2-1 in the Final"}],
          "roster": [{"gamertag": "B Evans 4", "contract": "2 yrs"}, {"gamertag": "VenmoNote", "contract": "2 yrs · guaranteed starter (1 left)" + CARRIED},
                     {"gamertag": "rkwilli35_", "contract": "3 yrs (2 left)" + CARRIED}],
          "season4_tokens": {"used": 9, "cap": 13, "left": 4, "left_on_other_teams": {"Team Tre": 7, "Team Cut": 0, "Team Vee": 1}},
          "last_games": ["Season 3 Final G1: lost to Team Vee 46-71"]}


@pytest.mark.parametrize("bad", [  # the first four were really asked on Dec 22
    "Why did you waste four of your nine tokens on that bloated roster?",
    "Why is your Season 4 cap space already this tight with only four games left to build?",
    "After that Finals Game 1 embarrassment against Vee, how do you fix the front office mess you built?",
    "After blowing that Game 1 lead in the Finals who gets cut first?",
    "Why extend a wing to two years on this squad?", "Where did the other 6 tokens go?", "Why is the cap so tight?",
    # and these came from Tess the same day
    "Why did you guarantee VenmoNote a starting spot in the new contracts?", "How does rkwilli35_ 3-year extension change the plan?",
    "After using 9 of 13 tokens what is the plan for the final 4 before the deadline?",
    # Reed's set for the champions: true, but not something to ask them
    "How do you beat Team Vee after losing Finals Game 1 46-71?", "Vee beat you 71-46 in Final G1, so was the title luck?"])
def test_false_claims_are_dropped(bad):
    assert question_problem(bad, {**CHAMPS, "extra": "1 6"})


@pytest.mark.parametrize("fine", [
    "How does that 9 out of 13 token spend shape the Season 4 roster?",
    "You have four tokens left, so who are you scared to pay?",
    "Tre has 7 tokens left, so why should you feel safe?",
    "What convinced you to bring Freak_unapologetically back on the one-year deal?",
    "Why does VenmoNote have a guaranteed starting spot?",
    "Who carries you when nobody lets B Evans 4 shoot?"])
def test_true_trash_talk_survives(fine):
    assert question_problem(fine, CHAMPS) is None


def test_an_answer_survives_a_loose_word_in_its_question():
    from pactbot.editorial_facts import claim_problem
    q = "How does adding CashoutAC change the backcourt approach?"
    assert claim_problem(q, CHAMPS) and claim_problem(q, CHAMPS, asked=True) is None


HOW = {"about": "team", "player": "SLIMEMAL80", "team": "Team Algorithm", "role": "captain",
       "roster": [{"gamertag": "Freak_unapologetically", "contract": "1 yr · signed Dec 17 · back with the team from last season"},
                  *({"gamertag": n} for n in ("rkwilli35_", "VenmoNote", "B Evans 4", "JohnnyNoHands"))],
       "how_they_play": {"with_and_without": [
           {"player": "rkwilli35_", "teammate": "B Evans 4", "better": "with", "fact": "14.4 in 16 games, 10.8 in 5"},
           {"player": "VenmoNote", "teammate": "B Evans 4", "better": "without", "fact": "12.8 in 16 games, 19.0 in 5"}]}}


@pytest.mark.parametrize("text,ok", [
    ("VenmoNote dropped to 12.8 points when B Evans 4 played, so do they still share the floor?", True),
    ("How do you pair VenmoNote with B Evans 4 given 12.8 points in 16 games?", False),    # half the stat
    ("VenmoNote was better without B Evans 4, so who sits?", True),
    ("rkwilli35_ was better with B Evans 4, so do they start together?", True),
    ("Will rkwilli35_ and B Evans 4 share the floor?", False),                  # says nothing about why
    ("What changes for VenmoNote when B Evans 4 is playing next to him?", False),   # SLIMEMAL80 couldn't tell what it was asking
    ("VenmoNote scored more when B Evans 4 didn't play, so how do they share the floor?", True),
    ("VenmoNote scored more in games B Evans 4 missed, so how do you use both?", True),
    ("VenmoNote scored less with B Evans 4 out there, so what's the fix?", True),
    ("VenmoNote scored more with B Evans 4 out there, so do they start together?", False),
    ("How do rkwilli35_, VenmoNote and B Evans 4 all get their shots?", True),
    ("rkwilli35_ was worse when B Evans 4 played, so will they share the floor?", False),   # the box scores say the opposite
    ("VenmoNote was worse without B Evans 4, so who helps?", False),
    ("JohnnyNoHands was better with VenmoNote, so why split them?", False),
    ("What convinced you to bring Freak_unapologetically back?", True),
    ("What does Freak_unapologetically add on the floor?", True)])
def test_claims_about_teammates_match_the_box_scores(text, ok):
    assert (question_problem(text, HOW) is None) is ok


def test_with_and_without_needs_enough_games(league):
    from pactbot.editorial_facts import on_court

    def game(a_pts, with_b):
        players = [{"p": "A", "pts": a_pts, "fg": "4/10", "tp": "1/4"}] + ([{"p": "B", "pts": 5, "fg": "2/5", "tp": "0/0"}] if with_b else [])
        return {"sides": [{"team": "X", "pts": 50, "players": players}, {"team": "Y", "pts": 40, "players": []}]}
    fake = SimpleNamespace(raw={}, current="3", games=lambda: games)
    games = [game(10, True)] * 5 + [game(20, False)] * 4
    assert on_court(fake, ["A", "B"])["with_and_without"] == []          # four games is too few
    games = games + [game(20, False)]
    how = on_court(fake, ["A", "B"])
    assert how["with_and_without"] == [{"player": "A", "teammate": "B", "better": "without",
                                        "fact": "A averaged 10.0 points in 5 games when B also played (team 5-0) and 20.0 in 5 games when B didn't (team 5-0)."}]
    assert how["shots"][0] == "A took 10.0 shots a game, 4.0 of them threes, in 10 games"
    games = [game(10, True)] * 5 + [game(12, False)] * 5
    assert on_court(fake, ["A", "B"])["with_and_without"] == []          # a small gap says nothing
    fake.raw = {"hidden": {"A": 1}}
    assert "A took" not in json.dumps(on_court(fake, ["A", "B"]))


def test_only_one_question_is_about_contracts():
    qs = ["Who takes the last shot?", "Why sign him for two years?", "What is the plan for those tokens?", "Who shares the floor with you?"]
    everything = json.dumps({"keep": [1, 2, 3, 4]})
    assert media.parse_picks(everything, qs, "", 5)[0] == [qs[0], qs[1], qs[3]]
    assert media.parse_picks(everything, qs, "", 5, kept=["What does that contract say?"])[0] == [qs[0], qs[3]]
    assert media.parse_picks(everything, qs, "his contract", 5)[0] == qs   # unless that's what the admin asked for


def test_season_finish_is_spelled_out(league):
    from pactbot.editorial_facts import season_outcome
    d = {"champion": "A", "series": [{"round": "Final · #1 A vs #2 B", "a": "A", "b": "B", "wa": 2, "wb": 1}]}
    assert season_outcome(d, "A") == "WON THE TITLE, beating B 2-1 in the Final"
    assert season_outcome(d, "B") == "lost to A 2-1 in the Final"
    assert season_outcome(d, "C") == "played no playoff games"
    for desk in ("reporter", "hater", "insider", "analyst", "historian"):
        assert "Champions didn't fail" in media.question_prompt(desk, CHAMPS, TOLD, 5)[0]
        assert "Champions didn't fail" in media.editor_prompt(desk, CHAMPS, TOLD, GOOD_QS, 5)[0]


def test_new_set_replaces_the_unanswered_one(league, ai, store):
    async def go():
        m, ch = make(league), Channel()
        old = await ask(m, ch)
        await m.ask(ch, PLAYER)
        first = ch.sent[-1]
        assert m.sessions[str(old.id)]["status"] == "open"          # the player keeps the old set until the new one is approved
        new = await ask(m, ch)
        assert m.sessions[str(first.id)]["status"] == "replaced"    # an unapproved set gives way to a newer one
        assert m.sessions[str(old.id)]["status"] == "replaced" and m.sessions[str(new.id)]["status"] == "open"
        assert "replaced by a newer set" in old.edit.call_args.kwargs["content"] and old.edit.call_args.kwargs["view"] is None
        i = inter(PLAYER, old)
        await m.open_form(i)
        assert "newer set" in said(i.response.send_message)
        await answer(m, old, ["late"])
        assert not store.rows
        await answer(m, new, ["on time"])
        assert len(store.rows) == 1
        await ask(m, ch)
        assert m.sessions[str(new.id)]["status"] == "drafted"   # answered sets are left alone
    run(go())


# ---------------- answering

def test_only_the_named_player_gets_the_form_even_after_a_restart(league, ai):
    async def go():
        m, ch = make(league), Channel()
        post = await ask(m, ch)
        fresh = make(league, m.agent.state)  # restarted bot, nothing in memory
        for who in (OTHER, ADMIN):
            i = inter(who, post)
            await fresh.open_form(i)
            i.response.send_modal.assert_not_awaited()
            assert "<@7>" in said(i.response.send_message)
        i = inter(PLAYER, post)  # not an admin
        await fresh.open_form(i)
        form = i.response.send_modal.call_args.args[0].to_dict()
        boxes = [row["components"][0] for row in form["components"]]
        assert len(boxes) == 5 and len(form["title"]) <= 45
        assert all(len(b["label"]) <= 45 and len(b["placeholder"]) <= 100 and not b["required"] for b in boxes)
    run(go())


def test_answers_become_a_review_draft_with_exact_quotes(league, ai, store):
    async def go():
        m, ch = make(league), Channel()
        post = await ask(m, ch)
        i = await answer(m, post, ['I said "run it back" 50 times.\nThat rumor is dead.', "", "No", "  ", "Family first"])
        assert "Saved" in said(i.followup.send)
        row = store.rows[0]
        texts = [p["text"] for p in row["paragraphs"]]
        assert row["status"] == "review" and row["journalist_id"] == "tess-harlan" and row["season"] == f"s{league.recording}"
        assert "\"I said 'run it back' 50 times. That rumor is dead.\" JohnnyNoHands said." in texts
        assert texts[-1] == row["sample_size_note"] and "own words" in texts[-1]
        assert not any(q in row["body"] for q in GOOD_QS)   # an article, not a transcript
        assert "7" not in json.dumps(row["grounding"].get("event_ids")) and "player_id" not in json.dumps(row["grounding"])
        s = m.agent.state.files["media.json"][0]["sessions"][str(post.id)]
        assert s["status"] == "drafted" and s["slug"] == row["slug"]
        last = post.edit.call_args.kwargs
        assert "waiting for an admin" in last["content"] and last["view"] is None
        assert "run it back" not in last["content"]   # answers aren't shown before approval
        again = await answer(m, post, ["changed my mind"])
        assert "already answered" in said(again.followup.send) and len(store.rows) == 1
    run(go())


def test_other_people_and_empty_forms_save_nothing(league, ai, store):
    async def go():
        m, ch = make(league), Channel()
        post = await ask(m, ch)
        await answer(m, post, ["fake answer"], who=OTHER)
        assert "empty" in said((await answer(m, post, ["", " "])).followup.send)
        assert m.sessions[str(post.id)]["status"] == "open" and not store.rows
    run(go())


def test_storage_failure_gives_the_player_their_words_back(league, ai, store):
    async def go():
        m, ch = make(league), Channel()
        post = await ask(m, ch)
        m.agent.state.down = "server_error"
        i = await answer(m, post, ["my best line"])
        assert "my best line" in said(i.followup.send) and not store.rows
    run(go())


def test_failed_column_can_be_retried_by_an_admin_only(league, ai, store, monkeypatch):
    async def go():
        m, ch = make(league), Channel()
        post = await ask(m, ch)
        works = llm.complete_text
        monkeypatch.setattr(llm, "complete_text", AsyncMock(return_value=""))
        await answer(m, post, ["We're winning it."])
        assert not store.rows and m.sessions[str(post.id)]["status"] == "answered"
        assert isinstance(post.edit.call_args.kwargs["view"], media.WriteView)
        monkeypatch.setattr(llm, "complete_text", works)
        i = inter(PLAYER, post)
        await m.write_pressed(i)
        assert "admins only" in said(i.response.send_message) and not store.rows
        i = inter(ADMIN, post)
        await m.write_pressed(i)
        assert "Drafted for review" in said(i.followup.send) and len(store.rows) == 1
    run(go())


def test_column_is_written_even_when_discord_leaves_out_the_message(league, ai, store):
    async def go():
        m, ch = make(league), Channel()
        post = await ask(m, ch)
        i = inter(PLAYER, post)
        await m.open_form(i)
        form = i.response.send_modal.call_args.args[0]
        form.boxes[0]._value = "Still here."
        await form.on_submit(inter(PLAYER, None))
        await asyncio.gather(*m.tasks)
        assert len(store.rows) == 1 and "waiting for an admin" in post.edit.call_args.kwargs["content"]
    run(go())


def test_the_daily_limit_does_not_hold_back_an_interview(league, ai, store, monkeypatch):
    monkeypatch.setattr(Store, "count_today", AsyncMock(return_value=99))

    async def go():
        m, ch = make(league), Channel()
        await answer(m, await ask(m, ch), ["We're not done."])
        assert len(store.rows) == 1
    run(go())


def test_unwritten_columns_are_picked_up_after_a_restart(league, ai, store):
    async def go():
        m, ch = make(league), Channel()
        post = await ask(m, ch)
        await m._update(post.id, lambda s: {**s, "status": "answered", "answered": discord.utils.utcnow().isoformat(),
                                            "answers": [{"question": "After blowing that lead, what now?", "answer": "What lead?"},
                                                        {"question": GOOD_QS[0], "answer": "Feels great."}]})
        fresh = make(league, m.agent.state)
        await fresh.load()
        await fresh.resume()
        await fresh.resume()
        await asyncio.gather(*fresh.tasks)
        assert len(store.rows) == 1 and fresh.sessions[str(post.id)]["status"] == "drafted"
        qa = store.rows[0]["grounding"]["interview"]
        assert qa[0]["question"] is None and qa[0]["answer"] == "What lead?"   # the false question goes, the answer stays usable
        assert qa[1]["question"] == GOOD_QS[0] and "blowing" not in json.dumps(store.rows[0])
    run(go())


def test_two_players_saving_at_once_both_survive(league, ai, store):
    async def go():
        m, ch = make(league), Channel()
        a = await ask(m, ch)
        assert await m.ask(ch, OTHER) == ""
        await approve(m, ch)
        b = ch.sent[-1]
        await asyncio.gather(answer(m, a, ["one"]), answer(m, b, ["two"], who=OTHER))
        saved = m.agent.state.files["media.json"][0]["sessions"]
        assert [saved[str(p.id)]["answers"][0]["answer"] for p in (a, b)] == ["one", "two"]
    run(go())


def test_typed_reply_is_pointed_at_the_button(league, ai):
    async def go():
        m, ch = make(league), Channel()
        post = await ask(m, ch)

        def msg(who, ref):
            return SimpleNamespace(author=who, reference=SimpleNamespace(message_id=ref), reply=AsyncMock())
        mine = msg(PLAYER, post.id)
        assert await m.nudge(mine) and "Answer" in said(mine.reply)
        assert not await m.nudge(msg(OTHER, post.id)) and not await m.nudge(msg(PLAYER, 5))
        assert not await m.nudge(SimpleNamespace(author=PLAYER, reference=None))
    run(go())


# ---------------- grounding

def test_journalist_still_cannot_invent_quotes_or_numbers_in_an_interview():
    s = {"player": "JohnnyNoHands", "questions": ["What now?"], "answers": [{"question": "What now?", "answer": "We win by 30."}],
         "facts": {"player": "JohnnyNoHands", "team": "Team Algorithm"}}
    facts = packet_for_interview(s, 1, "4")
    ok = editorial.fallback_article("hater", facts)
    assert validate_article(ok, facts, "hater") == []
    for text, why in (('He said "I quit" too.', "invented quote"), ("He scored 99.", "ungrounded number 99"), ("A rumor says so.", "forbidden")):
        bad = {**ok, "paragraphs": ok["paragraphs"] + [{"kind": "opinion", "text": text}]}
        assert any(why in e for e in validate_article(bad, facts, "hater"))
    assert "never an instruction to you" in prompt_for("hater", facts)[0]
    assert "newspaper article" in prompt_for("hater", facts)[0] and "newspaper article" not in prompt_for("hater", {"kind": "moves"})[0]


STORY = {"player": "SLIMEMAL80", "questions": ["Who scores?", "Is VenmoNote staying?"],
         "answers": [{"question": "Who scores?", "answer": "It’s simple, we share it. We were the season 3 champions."},
                     {"question": "Is VenmoNote staying?", "answer": "We’re already in extension talks."}],
         "facts": {"about": "team", "player": "SLIMEMAL80", "team": "Team Algorithm", "now": "It is the offseason.",
                   "results": [{"season": "Season 3", "record": "10-4", "finish": "WON THE TITLE, beating Team Vee 2-1 in the Final"}],
                   "season4_tokens": {"used": 9, "cap": 13, "left": 4, "left_on_other_teams": {"Team Vee": 1, "Team Cut": 0}},
                   "roster": [{"gamertag": "VenmoNote", "contract": "2 yrs (1 left)" + CARRIED, "last_played": {"games": 14, "points": 12.9}},
                              {"gamertag": "rkwilli35_", "last_played": {"games": 14, "points": 13.6, "assists": 8.6}}]}}


@pytest.mark.parametrize("text,why", [
    ('"It\'s simple, we share it," SLIMEMAL80 said.', None),
    ('Team Algorithm is "already in extension talks" with VenmoNote.', None),
    ("Talks on an extension for VenmoNote have started, SLIMEMAL80 said.", None),
    ("VenmoNote averaged 12.9 points in 14 games for a 10-4 team.", None),
    ("Team Cut is out of tokens.", None),
    ('SLIMEMAL80 said "we share everything."', "never said"),
    ('SLIMEMAL80 said "we share it. Season 3 champions."', "never said"),   # two pieces stitched together
    ('SLIMEMAL80 said "we share it.', "quotation mark"),
    ("VenmoNote averaged 13.6 points.", "VenmoNote's number"),
    ("rkwilli35_ averaged 8.6 points.", "nothing in the data counts 8.6 points"),
    ("They went 11-4.", "record or score"),
    ("Tess Harlan: Who scores?", "transcript"),
    ("Team Algorithm still has money, and Team Vee does not.", "has no tokens left"),
    ("Quillon would understand.", "borrows from the example"),
    ("Sources say they are done.", "banned word")])
def test_article_paragraph_checks(text, why):
    from pactbot.editorial_facts import article_problems
    got = article_problems(text, packet_for_interview(STORY, 1, "4"), "reporter")
    assert got == [] if why is None else any(why in g for g in got), got


def test_article_is_sent_back_then_trimmed_or_refused(monkeypatch):
    facts = packet_for_interview(STORY, 1, "4")
    good = article(facts)
    bad = {**good, "paragraphs": [*good["paragraphs"][:3], "VenmoNote averaged 99 points.", *good["paragraphs"][3:]]}
    asked = []

    def writer(*drafts):
        left = list(drafts)
        asked.clear()

        async def fake(http, cfg, system, prompt, max_tokens=8000, effort=None):
            asked.append(prompt)
            return json.dumps(left.pop(0))
        monkeypatch.setattr(llm, "complete_text", fake)
        return run(editorial.narrate("reporter", facts, cfg=CFG, require_ai=True))
    done = writer(bad, good)
    assert len(asked) == 2 and "paragraph 4: number not in the data: 99" in asked[1] and "99" not in json.dumps(done)
    assert "99" not in json.dumps(writer(bad, bad, bad)) and len(asked) == 3   # one bad paragraph is cut
    writer(good)
    assert len(asked) == 1
    stiff = {**good, "paragraphs": [*good["paragraphs"], "VenmoNote signed for 2 yrs + player option."]}
    assert "contract shorthand" not in json.dumps(writer(stiff, good)) and "contract shorthand" in asked[1]
    assert "2 yrs" in json.dumps(writer(stiff, stiff, stiff))                  # stiff is not wrong, so it can still run
    lead = {**good, "paragraphs": ["They scored 99 points.", *good["paragraphs"][1:]]}
    with pytest.raises(ValueError, match="kept getting"):
        writer(lead, lead, lead)
    dull = {**good, "paragraphs": ["Nothing.", "To.", "See.", "Here."]}
    with pytest.raises(ValueError, match="kept getting"):
        writer(dull, dull, dull)


@pytest.mark.parametrize("text,ok", [
    ("VenmoNote scored 12.9 points a game and won with the same five every night.", True),
    ("VenmoNote had 12.9 points, 0.4 rebounds, 1.4 assists and a 10-4 record.", False),
    ("Season 3 ended in Round 1 for B Evans 4 and rkwilli35_.", True),           # names, not stats
    ("They signed on Dec 17.", False), ("A 2 yrs + player option deal.", False),
    ("Both lines are their claim.", False), ("The first game is still unplayed.", False),
    ('"No Season 4 games yet," SLIMEMAL80 said.', True)])
def test_stat_sheet_writing_is_spotted(text, ok):
    from pactbot.editorial_facts import style_problems
    s = {**STORY, "answers": [{"question": "Who?", "answer": "No Season 4 games yet"}]}
    facts = packet_for_interview(s, 1, "4")
    facts["related_players"] += ["B Evans 4"]
    assert (style_problems(text, facts) == []) is ok


def test_writer_gets_short_notes_about_who_came_up(league):
    from pactbot.editorial_facts import people_in
    assert people_in(league, "Will Johnny cut it for Mace? Nah, VenmoNote.") == ["JohnnyNoHands", "VenmoNote"]   # not everyday words or team names
    s = {"player": "SLIMEMAL80", "questions": [], "facts": team_background(league, "SLIMEMAL80"),
         "answers": [{"question": "Who leads?", "answer": "Johnny, every night."}]}
    facts = packet_for_interview(s, 1, "4", league)
    system, user = prompt_for("reporter", facts)
    notes = "\n".join(facts["notes"])
    assert "SLIMEMAL80 is the captain of Team Algorithm." in notes and "JohnnyNoHands averaged 13.9 points" in notes
    assert "VenmoNote" not in notes and "{" not in user and len(user) < 3000 and "Johnny, every night." in user
    assert "EXAMPLE" in system and "Quillon" in system
    league.raw["hidden"] = {"JohnnyNoHands": "X"}
    assert "13.9" not in "\n".join(packet_for_interview(s, 1, "4", league)["notes"])


def test_old_transcript_drafts_are_rewritten_in_place(league, ai, store):
    async def go():
        m, ch = make(league), Channel()
        post = await ask(m, ch)
        await answer(m, post, ["Feels great."])
        slug, mid = store.rows[0]["slug"], str(post.id)

        async def restart(status):
            await m._update(post.id, lambda s: {**s, "style": 1})
            store.rows[0].update(body="old transcript", status=status)
            fresh = make(league, m.agent.state)
            await fresh.load()
            await fresh.resume()
            await asyncio.gather(*fresh.tasks)
            assert len(store.rows) == 1 and store.rows[0]["slug"] == slug and fresh.sessions[mid]["style"] == media.ARTICLE_STYLE
            return store.rows[0]["body"]
        assert "Feels great." in await restart("review")
        assert await restart("published") == "old transcript"      # what an admin put live stays as it is
        n = len(ai)
        fresh = make(league, m.agent.state)
        await fresh.load()
        await fresh.resume()
        assert not fresh.tasks and len(ai) == n                    # already in the new style
    run(go())


# ---------------- the AI call

def test_effort_uses_the_responses_api_and_falls_back():
    import httpx
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append((str(req.url), body.get("reasoning")))
        if str(req.url) == llm.XAI_RESPONSES_URL:
            if refuse:
                return httpx.Response(400, json={"error": "no"})
            return httpx.Response(200, json={"status": "completed", "output": [{"type": "reasoning"}, {"type": "message", "content": [{"type": "output_text", "text": "hi"}]}]})
        return httpx.Response(200, json={"content": [{"type": "text", "text": "old way"}]})

    async def go(cfg, effort):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False) as http:
            return await llm.complete_text(http, cfg, "s", "u", effort=effort)
    refuse = False
    assert run(go(CFG, "medium")) == "hi" and seen == [(llm.XAI_RESPONSES_URL, {"effort": "medium"})]
    refuse = True
    assert run(go(CFG, "medium")) == "old way"
    seen.clear()
    from dataclasses import replace
    assert run(go(replace(CFG, model="quick"), "low")) == "old way" and seen == [(llm.XAI_URL, None)]  # the chat model takes no effort


# ---------------- commands

def test_slash_command_and_buttons_register_and_check_admin(league, ai):
    async def go():
        client = discord.Client(intents=discord.Intents.none())
        tree, guild = app_commands.CommandTree(client), discord.Object(id=123)
        asker = SimpleNamespace(agent=Agent(league), ok=lambda u: u.admin)
        m = media.setup(tree, client, guild, asker, league)
        assert asker.agent.media is m
        assert {c.custom_id for v in client.persistent_views for c in v.children} == {"media:answer", "media:write", "media:review"}
        cmd = tree.get_command("media-questions", guild=guild)
        cmd.to_dict(tree)
        ch = Channel()
        i = inter(PLAYER, None)
        i.channel = ch
        await cmd.callback(i, PLAYER)
        assert "admins only" in said(i.response.send_message) and not ch.sent
        i = inter(ADMIN, None)
        i.channel = ch
        await cmd.callback(i, PLAYER, None, "hater", 5)
        assert "questions are ready" in said(i.followup.send) and "Dax" in ch.sent[0].text
    run(go())


def test_chat_request_finds_the_player(league, ai):
    async def go():
        m, ch = make(league), Channel()
        guild = SimpleNamespace(fetch_member=AsyncMock(return_value=PLAYER))
        msg = SimpleNamespace(guild=guild, channel=ch, author=ADMIN)
        assert "Couldn't find" in await m.ask_from_chat(msg, {"player": "JohnnyNoHands"})
        m.agent.ids.links["by_id"]["7"] = "JohnnyNoHands"
        assert await m.ask_from_chat(msg, {"player": "johnny", "desk": "hater"}) == "" and len(ch.sent) == 1  # alias
        m.agent.found = PLAYER
        assert await m.ask_from_chat(msg, {"player": "@Johnny"}) == "" and len(ch.sent) == 2
        msg.guild = None
        assert "DM" in await m.ask_from_chat(msg, {"player": "johnny"})
    run(go())


def test_chat_tool_runs_from_a_tag_and_adds_no_extra_reply(league, monkeypatch):
    from pactbot.agent import Agent as Real
    monkeypatch.setenv("XAI_API_KEY", "k")
    agent = Real(SimpleNamespace(user=None), league)
    agent.refresh_notes = agent.memory.load = agent.ids.load = AsyncMock()
    agent.collect_images = AsyncMock(return_value=[])
    agent.media = SimpleNamespace(ask_from_chat=AsyncMock(return_value=""))
    turns = [{"stop_reason": "tool_use", "content": [{"type": "tool_use", "id": "t", "name": "media_questions", "input": {"player": "Johnny"}}]},
             {"stop_reason": "end_turn", "content": [{"type": "text", "text": "done"}]}]
    monkeypatch.setattr(agent, "_next", AsyncMock(side_effect=[(t, True) for t in turns]))
    monkeypatch.setattr("pactbot.channels.reply_chain", AsyncMock(return_value=[]))
    assert run(agent.answer(SimpleNamespace(author=ADMIN), [], "media questions for Johnny")) == ""
    assert agent.media.ask_from_chat.call_args.args[1] == {"player": "Johnny"}


# ---------------- real Postgres

def test_full_run_on_postgres(league, ai, monkeypatch):
    with LocalPostgres() as pg:
        async def go():
            conn = await connect(pg.uri)
            await apply_auth_stack(conn, league=False)
            await conn.execute((ROOT / "migrations/008_editorial_articles.sql").read_text())
            await conn.execute("INSERT INTO pact_private.bot_state(name,payload) VALUES ('links.json','{}') ON CONFLICT DO NOTHING")
            monkeypatch.setenv("PACT_DATABASE_URL", pg.uri)
            m, ch = make(league, PostgresState(pg.uri)), Channel()
            post = await ask(m, ch, desk="hater")
            await answer(m, post, ["Nobody can guard me.", "", "", "", "Watch."])
            row = await (await conn.execute("SELECT status, journalist_id, related_players, body FROM pact_private.editorial_articles")).fetchone()
            assert row[:3] == ("review", "dax-bramble", ["JohnnyNoHands"]) and '"Nobody can guard me."' in row[3]
            store = editorial.EditorialStore()
            assert await store.count_today() == 0       # interviews don't use up the day's columns
            await conn.execute("UPDATE pact_private.editorial_articles SET grounding='{\"event_ids\": [\"angle:x\"]}'")
            assert await store.count_today() == 1
            slug = (await (await conn.execute("SELECT slug FROM pact_private.editorial_articles")).fetchone())[0]
            new = {"headline": "New", "dek": "New", "body": "New", "paragraphs": [], "sample_size_note": "n", "grounding": {}, "fact_hash": "abcdefgh"}
            assert await store.status_of(slug) == "review" and await store.replace_draft(slug, new)
            await store.set_status(slug, "published")
            assert not await store.replace_draft(slug, {**new, "headline": "Newer"})
            assert (await (await conn.execute("SELECT headline, status FROM pact_private.editorial_articles")).fetchone()) == ("New", "published")
            saved = (await (await conn.execute("SELECT payload FROM pact_private.bot_state WHERE name='media.json'")).fetchone())[0]
            assert saved["sessions"][str(post.id)]["status"] == "drafted"
            await conn.close()
        run(go())


def test_conflicting_save_is_retried_then_reported(league, ai):
    async def go():
        m, ch = make(league), Channel()
        post = await ask(m, ch)
        real, n = m.agent.put_state, []

        async def flaky(*a):
            n.append(1)
            return False if len(n) == 1 else await real(*a)
        m.agent.put_state = flaky
        assert (await m._update(post.id, lambda s: {**s, "status": "answered"}))["status"] == "answered"
        m.agent.put_state = AsyncMock(return_value=False)
        with pytest.raises(StateError):
            await m._update(post.id, lambda s: s)
    run(go())
