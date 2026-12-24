"""/find-missing: one-time admin sweep for roster and contract gaps. Mocked channels and mocked model."""
import asyncio
import datetime as dt
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pactbot import channels, find_missing as fm  # noqa: E402

ET = ZoneInfo("America/New_York")
NOW = dt.datetime(2026, 12, 16, 21, 0, tzinfo=ET)
UTC = dt.timezone.utc
RAW = json.loads((Path(__file__).resolve().parent / "fixtures" / "league.json").read_text())


def user(name, uid, display=None):
    return SimpleNamespace(name=name, id=uid, display_name=display or name)


class Chan:
    def __init__(self, cid, name, msgs=(), visible=True):
        self.id, self.name = cid, name
        self.msgs = sorted(msgs, key=lambda m: m.id, reverse=True)
        self.visible = visible
        self.fetched = 0

    def permissions_for(self, member):
        return SimpleNamespace(read_messages=self.visible)

    def history(self, limit=100, before=None, after=None, oldest_first=None, around=None):
        rows = list(self.msgs)
        if before is not None:
            rows = [m for m in rows if m.id < before.id]
        if after is not None:
            rows = sorted([m for m in rows if m.id > after.id], key=lambda m: m.id)
        if limit is not None:
            rows = rows[:limit]
        chan = self

        async def gen():
            for m in rows:
                chan.fetched += 1
                yield m
        return gen()


def message(mid, ch, author, text, when, attachments=()):
    return SimpleNamespace(id=mid, channel=ch, author=author, content=text, mentions=[], attachments=list(attachments),
                           embeds=[], reference=None, reactions=[], created_at=when.astimezone(UTC))


ADMIN = user("cassiusclayed", 1, "omgiturneditover")
TRE = user("tre", 10, "Tre")
CUT = user("cutcarter", 2, "Cut")


def et(month, day, hour=12, minute=0):
    return dt.datetime(2026, month, day, hour, minute, tzinfo=ET)


def build():
    general = Chan(1, "general")
    trans = Chan(2, "pebl-transactions")
    mod = Chan(4, "mod-chat")
    trans.msgs = sorted([
        message(2001, trans, TRE, "M50 is MellyDinero btw", et(11, 28)),
        message(2002, trans, TRE, "Signed GGucci187, 2 year deal", et(12, 1, 13)),
        message(2003, trans, CUT, "Team Algorithm contracts: SLIMEMAL80 2 yrs, rkwilli35_ 1 yr", et(12, 4, 20)),
        message(2004, trans, TRE, "Trade: Tre sends IHoop4Kobe_hb to Team Tone", et(12, 5, 18)),
        message(2005, trans, CUT, "Ruling: second waive costs a token", et(12, 6, 9)),
        message(2006, trans, TRE, "lol gg", et(12, 7, 9)),
        message(2007, trans, TRE, "old signing M50", dt.datetime(2026, 5, 1, tzinfo=ET)),
    ], key=lambda m: m.id, reverse=True)
    general.msgs = [message(1001, general, TRE, "who is the goat", et(12, 8))]
    mod.msgs = [message(4001, mod, CUT, "secret: M50 is someone", et(12, 8))]
    guild = SimpleNamespace(id=777, text_channels=[general, trans, mod], threads=[], get_member=lambda i: ADMIN)
    ctx = SimpleNamespace(channel=general, guild=guild, author=ADMIN)
    return ctx, dict(general=general, trans=trans, mod=mod)


class League:
    def __init__(self):
        self.raw = RAW

    def maybe_refresh(self):
        pass


class FakeExtractor:
    def __init__(self, reply):
        self.reply = reply
        self.cfg = SimpleNamespace(name="Claude", model="claude-test", provider="anthropic")
        self.calls = self.in_tokens = self.out_tokens = 0
        self.errors = []
        self.prompts = []

    async def ask(self, prompt, images):
        self.calls += 1
        self.prompts.append(prompt)
        return self.reply(prompt) if callable(self.reply) else self.reply


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    channels.clear_cache()
    for v in ("READ_CHANNELS", "FIND_MISSING_DAYS", "FIND_MISSING_SCAN_CAP"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("ALLOWED_USERNAMES", "cassiusclayed,cutcarter")
    monkeypatch.delenv("ALLOWED_USER_IDS", raising=False)


def gaps():
    return fm.compute_gaps(RAW, NOW)


def test_gaps_come_from_the_data():
    g = gaps()
    names = [r["name"] for r in g["null_gamertags"]]
    for n in ("M50", "Leek 2wavey", "NLS PG/SG", "Blazers", "Beetle juice", "Baron Davis", "Ju1ce"):
        assert n in names
    players = [u["player"] for u in g["unrostered"]]
    assert "GGucci187" in players and "MellyDinero" in players
    assert [t["team"] for t in g["no_contracts"]] == ["Team Algorithm"]
    assert g["last_tx"]["label"] == "Dec 2 · 9:30 PM"
    assert g["last_tx"]["when"].startswith("2026-12-02T21:30")


def test_admin_check(monkeypatch):
    assert fm.is_admin(ADMIN) and fm.is_admin(CUT)
    assert not fm.is_admin(TRE)
    monkeypatch.setenv("ALLOWED_USERNAMES", "")
    monkeypatch.setenv("ALLOWED_USER_IDS", "10")
    assert fm.is_admin(TRE) and not fm.is_admin(ADMIN)


def reply_all(prompt):
    return {"findings": [
        {"kind": "gamertag", "name": "M50", "gamertag": "mellydinero", "confidence": "high", "sources": ["2001"], "quote": "M50 is MellyDinero"},
        {"kind": "gamertag", "name": "Ju1ce", "gamertag": "SomeoneNew", "confidence": "high", "sources": ["2001"]},
        {"kind": "gamertag", "name": "Blazers", "gamertag": "vNard0_", "confidence": "high", "sources": ["999999"]},
        {"kind": "signing", "player": "GGucci187", "team": "Team Tre", "signed_by": "Tre", "terms": "2 year deal",
         "confidence": "medium", "sources": [2002]},
        {"kind": "team_contract", "team": "Algorithm", "player": "SLIMEMAL80", "terms": "2 yrs", "confidence": "high", "sources": ["2003"]},
        {"kind": "transaction", "type": "trade", "team": "Team Tre", "players": ["IHoop4Kobe_hb"],
         "details": "Tre sends IHoop4Kobe_hb to Team Tone", "confidence": "high", "sources": ["2004"]},
        {"kind": "transaction", "type": "signing", "team": "Team Tre", "players": ["GGucci187"],
         "details": "signed", "confidence": "high", "sources": ["2002"]},
        {"kind": "rule", "topic": "second_waive", "ruling": "second waive costs a token", "by": "Cut", "confidence": "high", "sources": ["2005"]},
        {"kind": "rule", "topic": "made_up", "ruling": "x", "sources": ["2005"]},
    ]}


def test_sweep_report_sources_and_not_found():
    ctx, c = build()
    ex = FakeExtractor(reply_all)
    res = asyncio.run(fm.run_sweep(ctx, None, League(), extractor=ex, now=NOW))
    md, js = res["markdown"], res["json"]
    assert res["filename"] == "find-missing-2026-12-16"
    assert c["mod"].fetched == 0 and "secret" not in "".join(ex.prompts)
    sent = "\n".join(ex.prompts)
    assert "[2001]" in sent and "[2007]" not in sent and "who is the goat" not in sent
    assert "https://discord.com/channels/777/2/2001" in md
    assert "Nov 28 2026" in md and " ET " in md
    g1 = {r["name"]: r for r in js["gaps"]["null_gamertags"]}
    assert g1["M50"]["findings"][0]["gamertag"] == "MellyDinero"  # canonical spelling
    assert g1["Blazers"]["status"] == "not found"  # cited a message that wasn't sent
    assert g1["Ju1ce"]["findings"][0]["confidence"] == "medium"  # unknown gamertag gets flagged
    assert "isn't one the league data knows" in md
    assert "**Not found**" in md
    g2 = {u["player"]: u for u in js["gaps"]["unrostered"]}
    assert g2["GGucci187"]["status"] == "found" and g2["TallGuardx"]["status"] == "not found"
    assert js["gaps"]["no_contracts"][0]["status"] == "found"
    new = js["gaps"]["new_transactions"]["new"]
    assert [f["players"] for f in new] == [["IHoop4Kobe_hb"]]  # Dec 1 signing is before the last logged move
    assert js["gaps"]["rules"]["second_waive"]["status"] == "found"
    assert js["gaps"]["rules"]["captain_trades"]["status"] == "not found"
    assert js["scan"]["calls"] == ex.calls >= 1
    assert len(res["summary"]) < 2000 and "report only" in res["summary"]
    json.dumps(js)


def test_conflicts_are_marked():
    ctx, _ = build()
    ex = FakeExtractor({"findings": [
        {"kind": "gamertag", "name": "M50", "gamertag": "MellyDinero", "confidence": "high", "sources": ["2001"]},
        {"kind": "gamertag", "name": "M50", "gamertag": "TallGuardx", "confidence": "low", "sources": ["2002"]},
    ]})
    res = asyncio.run(fm.run_sweep(ctx, None, League(), extractor=ex, now=NOW))
    m50 = [r for r in res["json"]["gaps"]["null_gamertags"] if r["name"] == "M50"][0]
    assert len(m50["findings"]) == 2 and all(f["conflict"] for f in m50["findings"])
    assert "CONFLICT" in res["markdown"]


def test_model_failure_still_reports():
    ctx, _ = build()
    ex = FakeExtractor(None)
    ex.errors.append("Claude API 500")
    res = asyncio.run(fm.run_sweep(ctx, None, League(), extractor=ex, now=NOW))
    assert "Model problem: Claude API 500" in res["markdown"]
    assert all(r["status"] == "not found" for r in res["json"]["gaps"]["null_gamertags"])


def test_only_one_run_at_a_time():
    ctx, _ = build()

    class Slow(FakeExtractor):
        async def ask(self, prompt, images):
            await asyncio.sleep(0.05)
            return await super().ask(prompt, images)

    async def both():
        a = asyncio.create_task(fm.run_sweep(ctx, None, League(), extractor=Slow({"findings": []}), now=NOW))
        await asyncio.sleep(0.01)
        assert fm.running()
        with pytest.raises(RuntimeError):
            await fm.run_sweep(ctx, None, League(), extractor=Slow({"findings": []}), now=NOW)
        await a
        assert not fm.running()
    asyncio.run(both())


def test_json_parsing_tolerates_fences():
    assert fm.parse_json('json fence {"findings": []}') == {"findings": []}
    assert fm.parse_json("no json") is None


def test_command_registered_and_admin_only():
    import discord
    from discord import app_commands
    client = discord.Client(intents=discord.Intents.none())
    tree = app_commands.CommandTree(client)
    guild = discord.Object(id=1)
    fm.setup(tree, League(), guild, None)
    assert [c.name for c in tree.get_commands(guild=guild)] == ["find-missing"]
