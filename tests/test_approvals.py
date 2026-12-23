"""The ✅ publish path: keep the approval until the commit succeeds, one handler per approval, dedupe + hard checks."""
import asyncio
import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pactbot.agent import Agent  # noqa: E402
from state_fakes import MemoryState  # noqa: E402

MID = 777


def pl(name, **kw):
    d = {"p": name, "g": "A", "pts": 10, "reb": 1, "ast": 1, "stl": 0, "blk": 0, "to": 1, "fg": "4/8", "tp": "1/3", "ft": "1/2"}
    d.update(kw)
    return d


def game(a="Team Vee", b="Team Mace", pa=50, pb=40, tag=""):
    mk = lambda t, pts, pre: {"team": t, "pts": pts, "players": [pl(f"{pre}{i}{tag}") for i in range(5)]}
    return {"date": "Dec 8", "sides": [mk(a, pa, "x"), mk(b, pb, "y")]}


class Chan:
    id = 9

    def __init__(self):
        self.sent, self.edits = [], []

    async def send(self, text, **kw):
        self.sent.append(text)

    async def fetch_message(self, mid):
        chan = self

        class M:
            async def edit(self, content, **kw):
                chan.edits.append(content)
        return M()


class Client:
    user = SimpleNamespace(id=0)

    def __init__(self, chan):
        self.chan = chan

    def get_user(self, i):
        return SimpleNamespace(name="admin")

    def get_channel(self, i):
        return self.chan


def make(existing=None, put_error=None):
    chan = Chan()
    ag = Agent(Client(chan), SimpleNamespace(raw={}, current="3", games=lambda *a: [], standings=lambda *a: [], all_players=lambda: []))
    ag.gh_token = "x"
    ag.state = MemoryState()
    files = {"games": existing if existing is not None else []}
    ag.puts, ag.saves, ag.fail = [], [0], ([put_error] if put_error else [])

    async def _gh(method, path, **kw):
        await asyncio.sleep(0)
        if method == "GET":
            body = {} if path == "season_meta.json" else files["games"]
            return {"sha": "s", "content": base64.b64encode(json.dumps(body).encode()).decode()}
        if ag.fail:
            raise ag.fail.pop(0)
        files["games"] = json.loads(base64.b64decode(kw["json"]["content"]))
        ag.puts.append(files["games"])
        return {}

    async def save():
        ag.saves[0] += 1
        return True

    async def load():
        return True
    ag._gh, ag.save_pending, ag.load_pending = _gh, save, load
    ag.files = files
    return ag, chan


def propose(ag, games, **extra):
    ag.pending[MID] = {"kind": "add_games", "args": {"games": games}, "by": "u", "sources": [], **extra}


def react(ag, emoji):
    return ag.on_reaction(SimpleNamespace(user_id=1, message_id=MID, channel_id=9, emoji=emoji), lambda u: True)


def err409():
    req = httpx.Request("PUT", "https://api.github.com/x")
    return httpx.HTTPStatusError("conflict", request=req, response=httpx.Response(409, request=req))


def test_failed_commit_keeps_approval_and_retry_works():
    ag, chan = make(put_error=err409())
    propose(ag, [game()])
    asyncio.run(react(ag, "✅"))
    assert MID in ag.pending and not ag.puts
    assert "failed" in chan.sent[-1] and "HTTPStatusError" in chan.sent[-1] and "409" in chan.sent[-1] and "again" in chan.sent[-1]
    assert "Nothing changed" not in chan.sent[-1]
    asyncio.run(react(ag, "✅"))
    assert MID not in ag.pending and len(ag.puts) == 1 and len(ag.puts[0]) == 1


def test_double_check_commits_once():
    ag, chan = make()
    propose(ag, [game()])

    async def go():
        await asyncio.gather(react(ag, "✅"), react(ag, "✅"))
    asyncio.run(go())
    assert len(ag.puts) == 1 and len(ag.puts[0]) == 1 and MID not in ag.pending


def test_check_and_cross_one_wins():
    ag, chan = make()
    propose(ag, [game()])

    async def go():
        await asyncio.gather(react(ag, "✅"), react(ag, "❌"))
    asyncio.run(go())
    assert MID not in ag.pending
    assert len(ag.puts) + sum("Cancelled" in e for e in chan.edits) == 1


def test_already_on_site_is_not_committed():
    ag, chan = make(existing=[{"id": 1, **game()}])
    propose(ag, [game()])
    asyncio.run(react(ag, "✅"))
    assert not ag.puts and len(ag.files["games"]) == 1 and MID not in ag.pending
    assert "already on the site" in chan.edits[-1]


def test_mixed_batch_appends_only_new():
    ag, chan = make(existing=[{"id": 1, **game()}])
    propose(ag, [game(), game("Team Cut", "Team Ace", 30, 20, tag="n")])
    asyncio.run(react(ag, "✅"))
    assert len(ag.puts) == 1 and len(ag.puts[0]) == 2 and ag.puts[0][1]["sides"][0]["team"] == "Team Cut"
    assert MID not in ag.pending and "already on the site" in chan.edits[-1]


def test_hard_invalid_blocks_and_keeps_approval():
    ag, chan = make()
    bad = game(tag="n")
    bad["sides"][0]["players"][0]["fg"] = "6/5"
    propose(ag, [game("Team Cut", "Team Ace", 30, 20), bad])
    asyncio.run(react(ag, "✅"))
    assert not ag.puts and MID in ag.pending
    assert chan.sent[-1].startswith("Not published:") and "Nothing changed" in chan.sent[-1] and len(chan.sent[-1]) < 2000


def test_drop_ignored_while_claimed():
    ag, chan = make()
    propose(ag, [game(), game("Team Cut", "Team Ace", 30, 20, tag="n")])
    ag._claimed.add(MID)
    assert asyncio.run(ag.drop_pending(MID, 1, chan)) is False
    assert len(ag.pending[MID]["args"]["games"]) == 2
