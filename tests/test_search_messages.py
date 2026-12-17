"""search_messages: keyword search over Discord history with the same channel rules as read_channel."""
import asyncio
import datetime as dt
import sys
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pactbot import channels  # noqa: E402
from pactbot.agent import Agent  # noqa: E402

ET = ZoneInfo("America/New_York")
NOW = dt.datetime(2026, 12, 16, 20, 0, tzinfo=dt.timezone.utc)


def user(name, uid, display=None):
    return SimpleNamespace(name=name, id=uid, display_name=display or name, mention=f"<@{uid}>")


class Chan:
    def __init__(self, cid, name, msgs=(), visible=True):
        self.id, self.name = cid, name
        self.msgs = sorted(msgs, key=lambda m: m.id, reverse=True)  # newest first
        self.visible = visible
        self.fetched = 0
        self.calls = 0

    def permissions_for(self, member):
        return SimpleNamespace(read_messages=self.visible)

    def history(self, limit=100, before=None, after=None, oldest_first=None, around=None):
        self.calls += 1
        rows = list(self.msgs)
        if before is not None:
            rows = [m for m in rows if m.id < before.id]
        if after is not None:
            rows = sorted([m for m in rows if m.id > after.id], key=lambda m: m.id)
            if oldest_first is False:
                rows.reverse()
        if limit is not None:
            rows = rows[:limit]
        chan = self

        async def gen():
            for m in rows:
                chan.fetched += 1
                yield m
        return gen()


def message(mid, ch, author, text, days_ago=1, mentions=(), attachments=()):
    return SimpleNamespace(id=mid, channel=ch, author=author, content=text, mentions=list(mentions),
                           attachments=list(attachments), embeds=[], reference=None, reactions=[],
                           created_at=NOW - dt.timedelta(days=days_ago))


ASKER = user("asker", 50, "Asker")


def build():
    """general (current), pebl-transactions, pebl-box-scores, mod-chat (not allowed), secret-trades (asker can't see)."""
    general = Chan(1, "general")
    trans = Chan(2, "pebl-transactions")
    box = Chan(3, "pebl-box-scores")
    mod = Chan(4, "mod-chat")
    secret = Chan(5, "secret-trades", visible=False)
    tre = user("tre", 10, "Tre")
    gg = user("gg", 11, "GG")
    trans.msgs = sorted([
        message(2001, trans, tre, "Signed GGucci187 to Team Mace, 2 year contract", days_ago=14),
        message(2002, trans, gg, "AmetuerGoonah released", days_ago=10),
        message(2003, trans, tre, "Team Algorithm roster: Ju1ce, Baron Davis", days_ago=5,
                attachments=[SimpleNamespace(filename="roster.png", content_type="image/png", width=1200, height=900)]),
        message(2004, trans, tre, "old signing GGucci187 contract", days_ago=200),
    ], key=lambda m: m.id, reverse=True)
    general.msgs = [message(1001, general, gg, "what's ggucci187 contract lol", days_ago=2)]
    box.msgs = [message(3001, box, tre, "box score posted", days_ago=3)]
    mod.msgs = [message(4001, mod, tre, "GGucci187 contract secret mod talk", days_ago=1)]
    secret.msgs = [message(5001, secret, tre, "GGucci187 contract hidden trade", days_ago=1)]
    guild = SimpleNamespace(text_channels=[general, trans, box, mod, secret], threads=[], get_member=lambda i: ASKER)
    q = message(9999, general, ASKER, "@bot what's GGucci187's contract", days_ago=0)
    q.guild = guild
    return q, dict(general=general, trans=trans, box=box, mod=mod, secret=secret)


LAB = lambda u: {"Tre": "Tre [tre_tag]", "GG": "GG [GGucci187]"}.get(u.display_name, u.display_name)


def run(q, **args):
    return asyncio.run(channels.search_messages(q, None, args, channels.search_cap(), ET, LAB))


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    channels.clear_cache()
    monkeypatch.delenv("READ_CHANNELS", raising=False)
    monkeypatch.delenv("SEARCH_SCAN_CAP", raising=False)
    monkeypatch.delenv("SEARCH_MAX_DAYS", raising=False)


def test_finds_keywords_across_allowed_channels_newest_first():
    q, c = build()
    out, used = run(q, query="ggucci187 contract")
    assert "2 matches, newest first" in out
    ids = [l.split("]")[0] for l in out.splitlines() if l.startswith("[#")]
    assert ids == ["[#general 1001", "[#pebl-transactions 2001"]
    assert "Dec 14 2026" in out and " ET " in out
    assert "Tre [tre_tag]" in out  # author label like read_channel
    assert "old signing" not in out  # 200 days ago, outside the 180-day window
    assert "secret mod talk" not in out and "hidden trade" not in out
    assert c["mod"].fetched == 0 and c["secret"].fetched == 0
    assert used > 0


def test_or_terms_author_channel_days_and_attachments():
    q, c = build()
    out, _ = run(q, query="released | roster")
    assert "AmetuerGoonah released" in out and "Team Algorithm roster" in out
    assert "[1 image]" in out and "view_images" in out
    out, _ = run(q, query="", author="tre_tag", channel="transactions")
    assert "2 matches" in out and "general" not in out.splitlines()[0]
    out, _ = run(q, channel="transactions", query="ggucci187", days=7)
    assert "no matches" in out
    out, _ = run(q, query='"team algorithm" roster')
    assert "1 match" in out


def test_gamertag_matches_author_label():
    q, c = build()
    out, _ = run(q, query="GGucci187 released")  # GG wrote it, label carries the gamertag
    assert "AmetuerGoonah released" in out


def test_disallowed_channel_refused_and_not_read():
    q, c = build()
    out, used = run(q, query="contract", channel="mod-chat")
    assert "isn't on my reading list" in out and used == 0 and c["mod"].fetched == 0
    out, used = run(q, query="contract", channel="secret-trades")
    assert "can't see" in out and c["secret"].fetched == 0
    out, _ = run(q, query="contract", channel="transactions")
    assert "contract" in out  # loose match finds pebl-transactions


def test_read_channels_setting_limits_search(monkeypatch):
    q, c = build()
    monkeypatch.setenv("READ_CHANNELS", "mod-chat")
    out, _ = run(q, query="contract")
    assert "secret mod talk" in out and "[#pebl-transactions" not in out
    assert c["trans"].fetched == 0


def test_max_15_hits():
    q, c = build()
    c["box"].msgs = sorted([message(3100 + i, c["box"], ASKER, f"trade rumor {i}", days_ago=1) for i in range(20)],
                           key=lambda m: m.id, reverse=True)
    out, _ = run(q, query="trade rumor", channel="box")
    assert "20 matches" in out and "showing the 15 newest" in out
    assert sum(1 for l in out.splitlines() if l.startswith("[#")) == 15
    assert "[#pebl-box-scores 3119]" in out and "[#pebl-box-scores 3105]" in out and "[#pebl-box-scores 3104]" not in out


def test_scan_cap_reported_and_cache_continues(monkeypatch):
    q, c = build()
    trans = c["trans"]
    trans.msgs = sorted([message(6000 + i, trans, ASKER, "needle here" if i == 0 else "filler", days_ago=30 - i * 0.05)
                         for i in range(400)], key=lambda m: m.id, reverse=True)
    monkeypatch.setenv("SEARCH_SCAN_CAP", "150")
    out, used = run(q, query="needle", channel="transactions")
    assert used == 150 and "no matches" in out and "Scan cap" in out
    out, used = run(q, query="needle", channel="transactions")
    assert used == 150  # continues further back from the cache
    out, used = run(q, query="needle", channel="transactions")
    assert "1 match" in out and "Scan cap" not in out and used == 100


def test_repeat_search_uses_cache_and_picks_up_new_messages():
    q, c = build()
    run(q, query="ggucci187")
    fetched = c["trans"].fetched
    out, used = run(q, query="ggucci187")
    assert c["trans"].fetched == fetched and used == 0
    c["trans"].msgs.insert(0, message(2005, c["trans"], ASKER, "GGucci187 extended", days_ago=0.5))
    out, used = run(q, query="ggucci187")
    assert "GGucci187 extended" in out and used >= 1


def test_nothing_to_search_for():
    q, c = build()
    out, used = run(q, query="")
    assert "something to search for" in out and used == 0


def test_tool_is_offered_to_everyone_and_prompt_mentions_it():
    names = [t["name"] for t in Agent.TOOLS]
    assert "search_messages" in names and "search_messages" not in Agent.ADMIN_TOOLS
