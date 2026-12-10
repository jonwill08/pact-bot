"""Streak alerts in the ✅ publish path: sent after a successful publish, never able to break it."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_approvals import MID, game, make, propose, react  # noqa: E402


def wins(n):
    return [{"id": i + 1, **game("Team Vee", "Team Mace", 50 + i, 40, tag=f"h{i}")} for i in range(n)]


def test_alert_sent_after_publish():
    ag, chan = make(existing=wins(3))
    propose(ag, [game("Team Vee", "Team Mace", 70, 30, tag="new")])
    asyncio.run(react(ag, "✅"))
    assert len(ag.puts[0]) == 4 and MID not in ag.pending
    assert chan.sent[-1].startswith("**Streaks**") and "Team Vee has won 4 straight" in chan.sent[-1]
    assert chan.edits  # the approval message was rewritten as the summary first


def test_batch_alert_sent():
    ag, chan = make(existing=wins(2))
    propose(ag, [game("Team Vee", "Team Mace", 70, 30, tag="a"), game("Team Vee", "Team Mace", 71, 30, tag="b")])
    asyncio.run(react(ag, "✅"))
    assert "Team Vee has won 4 straight" in chan.sent[-1]


def test_nothing_sent_when_not_notable():
    ag, chan = make(existing=wins(1))
    propose(ag, [game("Team Vee", "Team Mace", 70, 30, tag="new")])
    asyncio.run(react(ag, "✅"))
    assert len(ag.puts) == 1
    assert not any("Streaks" in s for s in chan.sent)


def test_alert_failure_does_not_break_publishing(monkeypatch):
    import pactbot.streaks as streaks

    def boom(*a, **k):
        raise RuntimeError("nope")
    monkeypatch.setattr(streaks, "streak_alerts", boom)
    ag, chan = make(existing=wins(3))
    sources = []

    async def marks(s):
        sources.append(s)
    ag._checkmark_sources = marks
    propose(ag, [game("Team Vee", "Team Mace", 70, 30, tag="new")], sources=[(1, 2)])
    asyncio.run(react(ag, "✅"))
    assert len(ag.puts) == 1 and MID not in ag.pending
    assert sources == [[(1, 2)]]
    assert not any("couldn't be posted" in s for s in chan.sent)


def test_alert_send_failure_does_not_break_publishing():
    ag, chan = make(existing=wins(3))
    real = chan.send

    async def flaky(text, **kw):
        if text.startswith("**Streaks**"):
            raise RuntimeError("discord down")
        await real(text, **kw)
    chan.send = flaky
    sources = []

    async def marks(s):
        sources.append(s)
    ag._checkmark_sources = marks
    propose(ag, [game("Team Vee", "Team Mace", 70, 30, tag="new")], sources=[(1, 2)])
    asyncio.run(react(ag, "✅"))
    assert sources == [[(1, 2)]] and len(ag.puts) == 1
