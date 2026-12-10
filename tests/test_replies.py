import asyncio
import datetime as dt
import types
from zoneinfo import ZoneInfo

import discord

from pactbot.channels import line, reply_chain

TZ = ZoneInfo("America/New_York")
T = dt.datetime(2026, 12, 10, 17, 0, tzinfo=dt.timezone.utc)


class M:
    def __init__(self, i, who, text, ref=None, chan=None):
        self.id, self.content, self.created_at = i, text, T + dt.timedelta(minutes=i)
        self.author = types.SimpleNamespace(display_name=who, name=who)
        self.attachments, self.embeds, self.mentions, self.reactions = [], [], [], []
        self.channel = chan
        self.reference = None
        if ref is not None:
            self.reference = types.SimpleNamespace(message_id=ref.id, channel_id=None,
                                                   resolved=ref if not getattr(ref, "_unresolved", False) else None)


class Chan:
    id = 1
    def __init__(self, msgs): self.msgs = {m.id: m for m in msgs}
    async def fetch_message(self, i): return self.msgs[i]


def test_reply_chain_walks_up_and_fetches_missing_parents(monkeypatch):
    monkeypatch.setattr(discord, "Message", M)  # let isinstance(resolved, discord.Message) see the fakes
    a = M(1, "Cut", "Mace is 0-10 and still talking")
    b = M(2, "Mr. 2ndHalf", "we cooking next week", ref=a)
    b._unresolved = True
    c = M(3, "Jonny Boy", "@bot is he right?", ref=b)
    ch = Chan([a, b, c])
    for m in (a, b, c):
        m.channel = ch
    c.reference.resolved = None  # force a fetch for the first hop too
    out = asyncio.run(reply_chain(c, None, TZ))
    assert len(out) == 2
    assert "Cut: Mace is 0-10" in out[0] and "Mr. 2ndHalf" in out[1]
    assert 'replying to Cut [1]: "Mace is 0-10 and still talking"' in out[1]
    assert "Jonny Boy" not in "".join(out)


def test_line_shows_reply_target(monkeypatch):
    monkeypatch.setattr(discord, "Message", M)
    a = M(1, "Cut", "x" * 120)
    b = M(2, "Vee", "nah", ref=a)
    s = line(b, None, TZ)
    assert s.startswith("[2] ") and "Vee: nah" in s
    assert '(replying to Cut [1]: "' + "x" * 80 + '…")' in s
