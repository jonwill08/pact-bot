"""Concurrent answer() calls must not share per-turn state (queued games, flags, screenshot sources)."""
import asyncio
import datetime as dt
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pactbot.agent import Agent, ApplyResult, Turn  # noqa: E402
from state_fakes import MemoryState  # noqa: E402

NOW = dt.datetime(2026, 12, 9, 20, 0, tzinfo=dt.timezone.utc)


class FakeChannel:
    id = 1
    name = "general"  # not a box-score channel: no history sweep, only the message itself

    def __init__(self):
        self.sent = []

    async def send(self, text, **kw):
        self.sent.append(text)

    async def history(self, **kw):
        return
        yield


class FakePosted:
    _next = 5000

    def __init__(self):
        FakePosted._next += 1
        self.id = FakePosted._next

    async def add_reaction(self, e):
        pass


class FakeMsg:
    def __init__(self, mid, author, channel):
        self.id, self.channel, self.reference = mid, channel, None
        self.author = SimpleNamespace(name=author, id=mid)
        self.created_at = NOW
        self.reactions, self.mentions, self.guild = [], [], None
        self.attachments = [SimpleNamespace(url=f"https://x/{mid}.png", content_type="image/png", width=1920, height=1080)]
        self.replies = []

    async def reply(self, text, **kw):
        self.replies.append(text)
        return FakePosted()


def make_agent():
    ag = Agent(SimpleNamespace(user=SimpleNamespace(id=0)), SimpleNamespace(
        raw={}, current="3", maybe_refresh=lambda: None, games=lambda *a: [], standings=lambda *a: [], all_players=lambda: [], known_teams=lambda *a: set(), seasons=lambda: ["3"]))
    ag.gh_token = "x"
    ag.notes = "n"
    ag.notes_at = 1e18

    async def noop(*a, **k):
        pass
    ag.memory.load = noop
    ag.ids.load = noop
    ag.ids.label = lambda u: u.name
    ag.state = MemoryState()

    async def ok(*a, **k):
        return True
    ag.save_pending = ok
    ag.load_pending = ok
    ag.system = lambda: "sys"
    ag.facts = lambda question, speaker=None: ""
    return ag


def game_for(tag):
    row = lambda n: dict(p=n, g="A", pts=10, reb=1, ast=1, stl=0, blk=0, to=1, fg="5/10", tp="0/0", ft="0/0")
    return {"date": "Dec 8", "sides": [{"team": f"Alpha{tag}", "pts": 50, "players": [row(f"a{tag}")]},
                                       {"team": f"Beta{tag}", "pts": 40, "players": [row(f"b{tag}")]}]}


def test_concurrent_turns_keep_their_own_games_and_sources(monkeypatch):
    ag = make_agent()
    barrier = asyncio.Barrier(2)

    async def fake_call(http, tools, messages, max_tokens=8000, system=None):
        first = messages[-1]["role"] == "user" and isinstance(messages[-1]["content"][0], dict) and messages[-1]["content"][0].get("type") == "text"
        if first:
            tag = messages[-1]["content"][0]["text"].split(": ")[1].split(" ")[0]
            body = {"stop_reason": "tool_use", "content": [{"type": "tool_use", "id": "t" + tag, "name": "add_game", "input": game_for(tag)}]}
        else:
            await barrier.wait()  # both turns have queued before either flushes
            body = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]}
        return SimpleNamespace(json=lambda: body)

    monkeypatch.setattr(ag, "_call", fake_call)
    ch = FakeChannel()
    m1, m2 = FakeMsg(101, "one", ch), FakeMsg(202, "two", ch)

    async def run():
        return await asyncio.gather(ag.answer(m1, [], "AAA add this"), ag.answer(m2, [], "BBB add this"))

    r1, r2 = asyncio.run(run())
    assert r1 == "" and r2 == ""
    assert len(m1.replies) == 1 and len(m2.replies) == 1
    assert "AlphaAAA" in m1.replies[0] and "BetaAAA" in m1.replies[0] and "BBB" not in m1.replies[0]
    assert "AlphaBBB" in m2.replies[0] and "AAA" not in m2.replies[0]
    assert len(ag.pending) == 2
    by = {p["by"]: p for p in ag.pending.values()}
    assert [g["sides"][0]["team"] for g in by["one"]["args"]["games"]] == ["Team AlphaAAA"]
    assert [g["sides"][0]["team"] for g in by["two"]["args"]["games"]] == ["Team AlphaBBB"]
    assert by["one"]["sources"] == [(1, 101)]
    assert by["two"]["sources"] == [(1, 202)]


def test_collect_images_keeps_sources_on_each_turn():
    ag = make_agent()
    ch = FakeChannel()
    m1, m2 = FakeMsg(1, "one", ch), FakeMsg(2, "two", ch)
    t1, t2 = Turn(), Turn()

    async def run():
        return await asyncio.gather(ag.collect_images(m1, t1, "hi"), ag.collect_images(m2, t2, "hi"))

    i1, i2 = asyncio.run(run())
    assert i1 == ["https://x/1.png"] and i2 == ["https://x/2.png"]
    assert t1.sources == [m1] and t2.sources == [m2]


def test_apply_returns_result_instead_of_shared_state(monkeypatch):
    ag = make_agent()
    import base64
    import json

    async def fake_gh(method, path, **kw):
        body = base64.b64encode(json.dumps({} if path == "season_meta.json" else []).encode()).decode()
        return {"content": body, "sha": "s"}

    monkeypatch.setattr(ag, "_gh", fake_gh)
    res = asyncio.run(ag.apply({"kind": "add_game", "args": game_for("Z")}, "cut"))
    assert isinstance(res, ApplyResult) and res.game and res.games == [res.game]
    assert res.message.startswith("Add game 301")  # first game of an empty Season 3 file is 301
    assert not hasattr(ag, "last_game") and not hasattr(ag, "queued")
