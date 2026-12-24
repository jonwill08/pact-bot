"""Reactions added while the bot was offline, and closed approvals losing their reactions."""
import asyncio
import json
from types import SimpleNamespace

import discord
import pytest

import test_approvals as ta
from state_fakes import MemoryState
from test_approvals import MID, game, make, propose

BOT = 0
ADMIN, OTHER = 1, 2
ok = lambda user: user.id == ADMIN  # noqa: E731


def forbidden():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")


def not_found():
    return discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")


class Reaction:
    def __init__(self, emoji, users):
        self.emoji, self._users = emoji, users

    async def users(self):
        for u in self._users:
            yield SimpleNamespace(id=u, name=f"user{u}")


class Message:
    jump_url = "https://discord.test/m"

    def __init__(self, chan, reactions=None, manage=True):
        self.chan, self.map, self.manage = chan, {"✅": [BOT], "❌": [BOT]}, manage
        for emoji, users in (reactions or {}).items():
            self.map.setdefault(emoji, []).extend(users)

    @property
    def reactions(self):
        return [Reaction(e, list(u)) for e, u in self.map.items() if u]

    async def edit(self, content, **kw):
        self.chan.edits.append(content)

    async def clear_reactions(self):
        if not self.manage:
            raise forbidden()
        self.map.clear()

    async def remove_reaction(self, emoji, user):
        self.map[emoji].remove(user.id)


def setup(reactions=None, manage=True, games=None, existing=None, put_error=None, **extra):
    ag, chan = make(existing=existing, put_error=put_error)
    msg = Message(chan, reactions, manage)

    async def fetch_message(mid):
        if mid != MID:
            raise not_found()
        return msg
    chan.fetch_message = fetch_message
    ag.client.get_user = lambda i: SimpleNamespace(id=i, name=f"user{i}")
    propose(ag, games or [game()], channel=9, **extra)
    return ag, chan, msg


def catch_up(ag):
    return asyncio.run(ag.catch_up_reactions(ok))


def test_missed_approve_is_published_once():
    ag, chan, msg = setup({"✅": [ADMIN]})
    assert catch_up(ag) == 1
    assert len(ag.puts) == 1 and MID not in ag.pending and msg.map == {}
    assert catch_up(ag) == 0 and len(ag.puts) == 1


def test_missed_cancel_adds_nothing():
    ag, chan, msg = setup({"❌": [ADMIN]})
    assert catch_up(ag) == 1
    assert not ag.puts and MID not in ag.pending
    assert chan.edits == ["Cancelled by user1. Nothing added."] and msg.map == {}


@pytest.mark.parametrize("reactions", [{}, {"✅": [OTHER]}, {"❌": [OTHER]}, {"👀": [ADMIN]}])
def test_only_an_admins_answer_counts(reactions):
    ag, chan, msg = setup(reactions)
    assert catch_up(ag) == 0
    assert MID in ag.pending and not ag.puts and not chan.sent and not chan.edits and msg.map


def test_admin_is_found_behind_other_people():
    ag, chan, msg = setup({"✅": [OTHER, ADMIN]})
    assert catch_up(ag) == 1 and len(ag.puts) == 1


def test_missed_approve_still_skips_a_game_already_on_the_site():
    old = dict(game(), id=301, full=True)
    ag, chan, msg = setup({"✅": [ADMIN]}, existing=[old])
    assert catch_up(ag) == 1
    assert not ag.puts and MID not in ag.pending and "already on the site" in chan.edits[-1]


def test_missed_approve_still_skips_a_game_from_last_season():
    ag, chan, msg = setup({"✅": [ADMIN]})
    ag.league.raw = {"seasons": {"2": {"games": [dict(game(), id=201)]}}}
    assert catch_up(ag) == 1
    assert not ag.puts and "earlier season" in " ".join(chan.edits)


def test_missed_approve_waits_when_the_season_is_uncertain():
    ag, chan, msg = setup({"✅": [ADMIN]})
    ag._season_problem = lambda meta: "My league data is out of date"
    assert catch_up(ag) == 1
    assert not ag.puts and MID in ag.pending and ag.pending[MID]["catch_up"] == "hold"


def test_an_answered_approve_is_not_replayed_but_a_later_cancel_is():
    ag, chan, msg = setup({"✅": [ADMIN]}, put_error=ta.err409())
    assert catch_up(ag) == 1 and MID in ag.pending and not ag.puts  # failed; the bot asked for a new ✅
    assert catch_up(ag) == 0 and not ag.puts
    msg.map["❌"].append(ADMIN)
    assert catch_up(ag) == 1 and MID not in ag.pending and not ag.puts


def test_a_live_approve_still_works_after_a_failed_one():
    ag, chan, msg = setup({"✅": [ADMIN]}, put_error=ta.err409())
    catch_up(ag)
    asyncio.run(ta.react(ag, "✅"))
    assert len(ag.puts) == 1 and MID not in ag.pending


def test_approve_from_before_a_dropped_game_is_not_replayed():
    ag, chan, msg = setup({"✅": [ADMIN]}, games=[game(), game("Team Cut", "Team Tre", 60, 50, "z")])
    asyncio.run(ag.drop_pending(MID, 2, chan))
    assert catch_up(ag) == 0 and not ag.puts and MID in ag.pending


@pytest.mark.parametrize("reactions", [{"✅": [ADMIN], "❌": [ADMIN]}, {"✅": [ADMIN], "1️⃣": [ADMIN]}])
def test_reactions_that_disagree_leave_it_open_and_say_so_once(reactions):
    ag, chan, msg = setup(reactions, games=[game(), game("Team Cut", "Team Tre", 60, 50, "z")])
    assert catch_up(ag) == 0 and catch_up(ag) == 0
    assert MID in ag.pending and not ag.puts
    assert len(chan.sent) == 1 and "left it open" in chan.sent[0]


def test_one_unreadable_approval_does_not_stop_the_rest():
    ag, chan, msg = setup({"❌": [ADMIN]})
    good = ag.pending.pop(MID)
    ag.pending[111] = dict(good)
    ag.pending[MID] = good
    assert catch_up(ag) == 1
    assert 111 in ag.pending and MID not in ag.pending


def test_older_entries_use_the_channel_of_their_sources():
    ag, chan, msg = setup({"❌": [ADMIN]}, sources=[(9, 5)])
    del ag.pending[MID]["channel"]
    assert catch_up(ag) == 1 and MID not in ag.pending


def test_nothing_happens_when_storage_is_down():
    ag, chan, msg = setup({"✅": [ADMIN]})

    async def load():
        return False
    ag.load_pending = load
    assert catch_up(ag) == 0 and MID in ag.pending and not ag.puts


def test_without_manage_messages_only_the_bots_reactions_go():
    ag, chan, msg = setup({"❌": [ADMIN]}, manage=False)
    catch_up(ag)
    assert msg.map == {"✅": [], "❌": [ADMIN]}


def test_live_approve_clears_the_reactions():
    ag, chan, msg = setup({"✅": [ADMIN]})
    asyncio.run(ta.react(ag, "✅"))
    assert len(ag.puts) == 1 and msg.map == {}


def test_failing_to_clear_never_changes_the_outcome():
    ag, chan, msg = setup()

    async def boom():
        raise discord.HTTPException(SimpleNamespace(status=500, reason="x"), "x")
    msg.clear_reactions = boom
    asyncio.run(ta.react(ag, "✅"))
    assert len(ag.puts) == 1 and MID not in ag.pending


def test_a_restart_finds_the_saved_approval_and_its_channel():
    first, chan, msg = setup()
    first.pending.clear()
    store = MemoryState()
    for ag in (first,):
        ag.state = store
        del ag.save_pending, ag.load_pending
        posted = SimpleNamespace(id=MID, channel=SimpleNamespace(id=9))
        assert asyncio.run(ag.register_pending(posted, {"kind": "add_games", "args": {"games": [game()]}, "by": "u", "sources": []}))
    assert json.loads(json.dumps(asyncio.run(store.read("pending.json")).data))[str(MID)]["channel"] == 9
    second, chan, msg = setup({"❌": [ADMIN]})
    second.pending.clear()
    second.state = store
    del second.save_pending, second.load_pending
    assert catch_up(second) == 1
    assert asyncio.run(store.read("pending.json")).data == {}


def test_missed_number_drops_that_game_once():
    ag, chan, msg = setup({"1️⃣": [ADMIN]}, games=[game(), game("Team Cut", "Team Tre", 60, 50, "z")])
    assert catch_up(ag) == 1 and catch_up(ag) == 0
    left = ag.pending[MID]["args"]["games"]
    assert [g["sides"][0]["team"] for g in left] == ["Team Cut"] and not ag.puts
