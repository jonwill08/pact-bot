"""#transactions watcher and move tools: parsing (mocked Claude), applying moves to league_moves.json, duplicates,
warnings, the ✅ / ❌ approval path and the double-apply guard, corrections and backfill."""
import asyncio
import base64
import copy
import datetime as dt
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pactbot import moves as M  # noqa: E402
from pactbot import transactions as T  # noqa: E402
from pactbot import llm  # noqa: E402
from pactbot.agent import Agent  # noqa: E402
from state_fakes import MemoryState  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "league_moves.json"
TODAY = dt.date(2026, 12, 17)


def sample() -> dict:
    return {
        "TX": [
            {"d": "Dec 10 · 9:00 PM", "team": "Team Tre", "type": "Waived", "who": ["GGucci187"], "note": "Tre waives GGucci187."},
        ],
        "CONTRACTS3": [
            {"team": "Team Mace", "used": 5, "cap": 12, "note": "posted Nov 27", "rows": [
                ["Cam", "BLACKMIGO141", "4 yrs · guaranteed starter · player option (3 left)", "3 yrs", "ok", ""],
                ["BWillz22", "B_W1llz22", "2 yrs (re-signed)", "2 yrs", "ok", ""]], "fix": ""},
            {"team": "Team EJ", "used": 6, "cap": 13, "note": "posted Nov 27", "rows": [
                ["Joker", "IICertifiedII", "3 yrs · guaranteed starter · player option", "3 yrs", "ok", ""],
                ["Symmph", "Symmph", "2 yrs · guaranteed starter · NTC", "2 yrs", "ok", ""],
                ["John | Center", "J007_XL", "1 yr · reserve", "1 yr", "ok", ""]], "fix": ""},
            {"team": "Team Vee", "used": 4, "cap": 12, "note": "", "rows": [
                ["Flight", "IvFlight", "4 yrs max (3 left)", "3 yrs", "ok", ""],
                ["AC", "CashoutAC", "2 yrs (1 left)", "1 yr", "ok", ""]], "fix": ""},
        ],
        "CAPT3": {"Team Mace": "SonSonder", "Team EJ": "wristfroze5379", "Team Vee": "LILVEEJR"},
    }


LEAGUE_RAW = {"seasons": {"3": {"players": [{"player": p} for p in
                                            ("BLACKMIGO141", "B_W1llz22", "IICertifiedII", "Symmph", "J007_XL", "IvFlight",
                                             "CashoutAC", "GGucci187", "Mohskee420")],
                                "po_players": [], "rosters": {},
                                "awards": [{"award": "MVP", "players": ["IvFlight"]}, {"award": "All-Pact", "players": ["IICertifiedII"]}]}},
              "draft": {"picks": {"BLACKMIGO141": [2, "Team Cut"]}}, "aliases": {}}


def rows_of(m, team):
    return next(t for t in m["CONTRACTS3"] if t["team"] == team)["rows"]


# ---------------------------------------------------------------- file format

def test_real_file_round_trips_in_the_canonical_layout():
    raw = FIX.read_text(encoding="utf-8")
    m = M.load_moves(raw)
    assert M.dump_moves(m) == raw
    assert len(m["TX"]) > 50 and len(m["CONTRACTS3"]) == 8 and m["CAPT3"]["Team Mace"] == "SonSonder"


def test_rosters_match_export_rule():
    r = M.rosters(sample())
    assert r["Team Mace"] == ["SonSonder", "BLACKMIGO141", "B_W1llz22"]


# ---------------------------------------------------------------- applying each move type

def test_apply_sign():
    m = sample()
    mv = M.canon_move({"kind": "sign", "team": "mace", "player": "ggucci187", "years": 1, "reserve": True, "date": "Dec 16 · 8:00 PM"}, m,
                      M.known_gamertags(m, LEAGUE_RAW))
    assert mv["team"] == "Team Mace" and mv["player"] == "GGucci187"
    m, tx = M.apply_move(m, mv, "cutcarter", today=TODAY)
    assert tx == {"d": "Dec 16 · 8:00 PM", "team": "Team Mace", "type": "Signed", "who": ["GGucci187"],
                  "note": "Mace signs GGucci187 (1 yr · reserve)."}
    assert rows_of(m, "Team Mace")[-1][:4] == ["GGucci187", "GGucci187", "1 yr · reserve · signed Dec 16", "1 yr"]
    assert m["CONTRACTS3"][0]["used"] == 6  # posted count matched the sheet (3+2), so it follows the new year


def test_apply_release_keeps_a_row_on_the_old_team():
    m = sample()
    m, tx = M.apply_move(m, {"kind": "release", "team": "Team Vee", "player": "CashoutAC", "release_type": "Waived", "date": "Dec 14"},
                         "x", today=TODAY)
    row = next(r for r in rows_of(m, "Team Vee") if r[1] == "CashoutAC")
    assert row[0] == "Released" and row[2] == "Waived Dec 14" and row[3] is None
    assert tx["type"] == "Waived" and tx["who"] == ["CashoutAC"]
    assert "CashoutAC" not in M.rosters(m)["Team Vee"]


def test_apply_trade_moves_the_contract_and_leaves_gone_rows():
    m = sample()
    mv = M.canon_move({"kind": "trade", "pieces": [{"player": "Symmph", "from": "EJ", "to": "Mace"},
                                                   {"player": "B_W1llz22", "from": "Mace", "to": "EJ"}], "date": "Dec 15"}, m)
    m, tx = M.apply_move(m, mv, "x", today=TODAY)
    ej, mace = rows_of(m, "Team EJ"), rows_of(m, "Team Mace")
    assert ["Gone", "Symmph", "Traded"] == next(r for r in ej if r[1] == "Symmph")[:3]
    assert next(r for r in mace if r[1] == "Symmph" and r[0] != "Gone")[2] == "2 yrs · guaranteed starter · NTC · from EJ"
    assert next(r for r in mace if r[1] == "B_W1llz22")[0] == "Gone"
    assert next(r for r in ej if r[1] == "B_W1llz22")[3] == "2 yrs"
    assert tx["type"] == "Trade" and set(tx["who"]) == {"Symmph", "B_W1llz22"}
    assert "Symmph" in M.rosters(m)["Team Mace"] and "Symmph" not in M.rosters(m)["Team EJ"]


def test_apply_contract_changes():
    m = sample()
    m, tx = M.apply_move(m, {"kind": "contract_change", "team": "Team Mace", "player": "B_W1llz22", "change": "extension",
                             "years": 3, "date": "Dec 16"}, "x", today=TODAY)
    assert next(r for r in rows_of(m, "Team Mace") if r[1] == "B_W1llz22")[2:4] == ["3 yrs (extended Dec 16)", "3 yrs"]
    assert tx["type"] == "Extension"
    m, tx = M.apply_move(m, {"kind": "contract_change", "team": "Team EJ", "player": "IICertifiedII", "change": "re-sign",
                             "years": 2, "option": "player", "date": "Dec 16"}, "x", today=TODAY)
    assert next(r for r in rows_of(m, "Team EJ") if r[1] == "IICertifiedII")[2] == "2 yrs + player option (re-signed)"
    assert tx["type"] == "Re-signed"
    m, tx = M.apply_move(m, {"kind": "contract_change", "team": "Team EJ", "player": "IICertifiedII", "change": "option",
                             "option_exercised": "player", "date": "Dec 17"}, "x", today=TODAY)
    assert "player option exercised Dec 17" in next(r for r in rows_of(m, "Team EJ") if r[1] == "IICertifiedII")[2]
    assert tx["type"] == "Option"


# ---------------------------------------------------------------- duplicates and warnings

def test_duplicate_of_a_logged_move():
    m = sample()
    dup = {"kind": "release", "team": "Team Tre", "player": "GGucci187", "release_type": "Waived", "date": "Dec 11"}
    assert M.duplicate_of(dup, m, TODAY)
    later = dict(dup, date="Dec 30")
    assert M.duplicate_of(later, m, dt.date(2026, 12, 31)) is None  # same kind of move weeks later isn't a duplicate
    assert M.duplicate_of({"kind": "sign", "team": "Team Mace", "player": "BLACKMIGO141", "years": 1}, m, TODAY)  # already on the sheet
    assert M.duplicate_of({"kind": "sign", "team": "Team Mace", "player": "GGucci187", "years": 1}, m, TODAY) is None


def test_warnings_flag_rule_problems_without_blocking():
    m = sample()
    w = M.warnings({"kind": "trade", "teams": ["Team EJ", "Team Vee"], "pieces": [
        {"player": "Symmph", "from": "Team EJ", "to": "Team Vee"}, {"player": "CashoutAC", "from": "Team Vee", "to": "Team EJ"}]}, m, LEAGUE_RAW, TODAY)
    assert any("no-trade clause" in x for x in w)
    w = M.warnings({"kind": "sign", "team": "Team Vee", "player": "BrandNew1", "years": 2}, m, LEAGUE_RAW, TODAY)
    assert not any("reserve" in x for x in w)  # offseason
    for status, warned in (("in progress", True), ("final", False), ("not started", False)):
        raw = {**LEAGUE_RAW, "recording_season": "3", "seasons": {"3": {**LEAGUE_RAW["seasons"]["3"], "status": status}}}
        sign = {"kind": "sign", "team": "Team Vee", "player": "BrandNew1", "years": 1}
        assert any("reserve" in x for x in M.warnings(sign, m, raw, TODAY)) == warned, status
        assert not any("reserve" in x for x in M.warnings({**sign, "reserve": True}, m, raw, TODAY))
        assert not any("reserve" in x for x in M.warnings({**sign, "player": "GGucci187"}, m, raw, TODAY))
        held = sample()
        rows_of(held, "Team Vee").append(["Res", "J007_XL", "1 yr · reserve", "1 yr", "ok", ""])
        again = {"kind": "contract_change", "team": "Team Vee", "player": "J007_XL", "change": "re-sign", "years": 1}
        assert any("can't be re-signed" in x for x in M.warnings(again, held, raw, TODAY)) == warned, status
    w = M.warnings({"kind": "sign", "team": "Team Vee", "player": "GGucci187", "years": 1, "option": "player"}, m, LEAGUE_RAW, TODAY)
    assert any("award winners" in x for x in w)
    w = M.warnings({"kind": "sign", "team": "Team Mace", "player": "GGucci187", "years": 3, "reserve": True}, m, LEAGUE_RAW, TODAY)
    assert not any("tokens" in x for x in w)  # 5 + 3 = 8 of 12
    w = M.warnings({"kind": "contract_change", "team": "Team Mace", "player": "B_W1llz22", "change": "extension", "years": 4,
                    "option": "player"}, m, LEAGUE_RAW, TODAY)
    assert any("4-year" in x for x in w) and any("award winners" in x for x in w)
    w = M.warnings({"kind": "sign", "team": "Team Mace", "player": "GGucci187", "years": 3, "option": "player"},
                   M.apply_move(sample(), {"kind": "sign", "team": "Team Mace", "player": "Mohskee420", "years": 3,
                                           "option": "player"}, "x", today=TODAY)[0], LEAGUE_RAW, TODAY)
    assert not any("player options (max" in x for x in w)  # Jon, Dec 23: no limit per team
    big = sample()
    rows_of(big, "Team Vee").append(["X", "Mohskee420", "3 yrs", "3 yrs", "ok", ""])
    rows_of(big, "Team Vee").append(["Y", "J007_XL", "4 yrs", "4 yrs", "ok", ""])
    w = M.warnings({"kind": "sign", "team": "Team Vee", "player": "GGucci187", "years": 2}, big, LEAGUE_RAW, TODAY)
    assert any("over its cap of 12" in x for x in w)


def test_four_year_deals_use_the_leagues_first_round_list():
    raw = {"seasons": {}, "draft": {"picks": {"hunchochan": [3, "Team Jolo"], "SQUIDZONFIRE": [6, "Team Cut"]}}}
    def warned(player):
        mv = {"kind": "sign", "team": "Team Mace", "player": player, "years": 4}
        return any("4-year" in x for x in M.warnings(mv, sample(), raw, TODAY))
    assert not any(warned(p) for p in M.FIRST_ROUND_PICKS)
    assert warned("hunchochan") and warned("SQUIDZONFIRE")  # Season 1 round 1, but not on the league's list


def test_trades_warn_once_the_playoffs_start():
    trade = {"kind": "trade", "teams": ["Team EJ", "Team Mace"], "pieces": [
        {"player": "Symmph", "from": "Team EJ", "to": "Team Mace"}, {"player": "B_W1llz22", "from": "Team Mace", "to": "Team EJ"}]}
    for status, games, warned in (("in progress", [{"playoff": False}], False),
                                  ("in progress", [{"playoff": False}, {"playoff": True}], True),
                                  ("final", [{"playoff": True}], False), ("not started", [], False)):
        raw = {**LEAGUE_RAW, "recording_season": "3", "seasons": {"3": {**LEAGUE_RAW["seasons"]["3"], "status": status, "games": games}}}
        assert any("trade deadline" in x for x in M.warnings(trade, sample(), raw, TODAY)) == warned, (status, games)


def test_unknown_names_are_marked_uncertain():
    m = sample()
    mv = M.canon_move({"kind": "sign", "team": "Team Nobody", "player": "Bljr4", "years": 1}, m, M.known_gamertags(m, LEAGUE_RAW))
    assert "Bljr4 isn't a gamertag I know" in mv["uncertain"] and "no team called" in mv["uncertain"]


def test_prefilter_skips_chatter_and_keeps_moves_and_screenshots():
    assert not T.prefilter("lmao", 0)
    assert not T.prefilter("who got next tonight?", 0)
    assert T.prefilter("Signed @Guapo to a 1yr reserve", 0)
    assert T.prefilter("Mace extends Gucci 2 years", 0)
    assert T.prefilter("", 1)


def test_proposal_text_stays_under_discord_limit():
    mv = {"kind": "sign", "team": "Team Mace", "player": "GGucci187", "years": 1, "reserve": True, "uncertain": "x" * 100}
    text = T.proposal_text([mv] * 40, [["a warning " * 5]] * 40, "https://discord.com/channels/1/2/3", missing=True)
    assert len(text) <= 2000 and text.endswith("Reply to this message with a fix to change it.")
    short = T.proposal_text([mv], [[]])
    assert "1. Mace signs GGucci187, reserve, 1 yr" in short and "✅" in short


# ---------------------------------------------------------------- fakes

class Msg:
    _next = 5000

    def __init__(self, chan, content="", author=None, mentions=(), attachments=(), reference=None, created=None):
        Msg._next += 1
        self.id = Msg._next
        self.channel, self.content = chan, content
        self.author = author or SimpleNamespace(id=11, name="sonsonder", display_name="Mace", bot=False)
        self.mentions, self.attachments = list(mentions), list(attachments)
        self.reference = reference
        self.created_at = created or dt.datetime(2026, 12, 16, 21, 30, tzinfo=dt.timezone.utc)
        self.guild = SimpleNamespace(id=1)
        self.reactions = []
        self.added = []

    async def reply(self, text, **kw):
        return await self.channel.send(text, **kw)

    async def add_reaction(self, e):
        self.added.append(e)


class Chan:
    def __init__(self, name="transactions", id=9):
        self.name, self.id = name, id
        self.sent, self.edits, self.posted = [], [], {}
        self.history_msgs = []

    async def send(self, text, **kw):
        self.sent.append(text)
        m = Msg(self, text, author=SimpleNamespace(id=0, name="bot", display_name="bot", bot=True))
        self.posted[m.id] = m
        return m

    async def fetch_message(self, mid):
        chan = self

        class E:
            async def edit(self, content, **kw):
                chan.edits.append(content)

            async def add_reaction(self, e):
                chan.added = getattr(chan, "added", [])
                chan.added.append(e)

            async def clear_reactions(self):
                chan.cleared = getattr(chan, "cleared", 0) + 1
        return E()

    def history(self, limit=100, after=None, oldest_first=True):
        msgs = list(self.history_msgs)

        async def gen():
            for m in msgs:
                yield m
        return gen()


class Client:
    user = SimpleNamespace(id=0)

    def __init__(self, chan):
        self.chan = chan

    def get_user(self, i):
        return SimpleNamespace(name="cutcarter", id=i)

    def get_channel(self, i):
        return self.chan


def claude_transport(replies: list, seen: list):
    def handler(request: httpx.Request):
        body = json.loads(request.content)
        seen.append(body)
        text = replies.pop(0) if replies else '{"moves": []}'
        return httpx.Response(200, json={"content": [{"type": "text", "text": text}], "usage": {"input_tokens": 1000, "output_tokens": 200}})
    return httpx.MockTransport(handler)


def make(data=None, missing=False):
    chan = Chan()
    league = SimpleNamespace(raw=LEAGUE_RAW, current="3", games=lambda *a: [], standings=lambda *a: [],
                             all_players=lambda: [p["player"] for p in LEAGUE_RAW["seasons"]["3"]["players"]])
    ag = Agent(Client(chan), league)
    ag.gh_token = "x"
    ag.state = MemoryState()
    files = {"moves": M.dump_moves(data if data is not None else sample())}
    state: dict = {}
    ag.puts = []

    async def _gh(method, path, **kw):
        await asyncio.sleep(0)
        assert path == "league_moves.json"
        if missing:
            req = httpx.Request(method, "https://api.github.com/x")
            raise httpx.HTTPStatusError("nf", request=req, response=httpx.Response(404, request=req))
        if method == "GET":
            return {"sha": "s%d" % len(ag.puts), "content": base64.b64encode(files["moves"].encode()).decode()}
        files["moves"] = base64.b64decode(kw["json"]["content"]).decode()
        ag.puts.append(kw["json"])
        return {"commit": {"html_url": "https://github.com/jonwill08/pact-stats/commit/abc"}}

    async def get_state(path):
        return copy.deepcopy(state.get(path, {}))

    async def put_state(path, data, message):
        state[path] = copy.deepcopy(data)
        return True

    ag._gh, ag.get_state, ag.put_state = _gh, get_state, put_state
    ag.files, ag.kv = files, state
    return ag, chan


def watcher(ag, replies, seen):
    w = T.Watcher(ag, lambda u: getattr(u, "name", "") in ("cutcarter", "omgimsobricked"))
    w.parser = T.MoveParser(llm.AIConfig("anthropic", "k", "claude-test", llm.ANTHROPIC_URL, "Claude"),
                            http=httpx.AsyncClient(transport=claude_transport(replies, seen)))
    return w


def react(ag, mid, emoji):
    return ag.on_reaction(SimpleNamespace(user_id=1, message_id=mid, channel_id=9, emoji=emoji), lambda u: True)


SIGN_REPLY = json.dumps({"moves": [{"kind": "sign", "team": "Team Mace", "player": "GGucci187", "years": 1, "reserve": True,
                                    "note": "Mace signs GGucci187 to a reserve deal."}]})


# ---------------------------------------------------------------- watcher + mocked Claude

def test_post_in_transactions_is_parsed_and_proposed():
    ag, chan = make()
    seen = []
    w = watcher(ag, [SIGN_REPLY], seen)
    gucci = SimpleNamespace(id=1099752671394664499, name="ggucci187", display_name="Gucci", bot=False)
    post = Msg(chan, "Mace picks up <@1099752671394664499> on a reserve, 1 yr", mentions=[gucci])
    assert asyncio.run(w.on_message(post)) is True
    prompt = seen[0]["messages"][0]["content"][0]["text"]
    assert "@Gucci [gamertag GGucci187]" in prompt and "Team Mace (captain SonSonder)" in prompt
    assert "Post by" in prompt and "Dec 16 · 4:30 PM" in prompt  # posted time in Eastern
    assert len(chan.sent) == 1 and "1. Mace signs GGucci187, reserve, 1 yr" in chan.sent[0]
    pid, change = next(iter(ag.pending.items()))
    assert change["kind"] == "moves" and change["sources"] == [(9, post.id)]
    assert change["args"]["moves"][0]["date"] == "Dec 16 · 4:30 PM"


def test_chatter_costs_no_model_call():
    ag, chan = make()
    seen = []
    w = watcher(ag, [], seen)
    assert asyncio.run(w.on_message(Msg(chan, "lol who cares"))) is False
    assert not seen and not chan.sent


def test_model_says_no_moves_posts_nothing():
    ag, chan = make()
    seen = []
    w = watcher(ag, ['{"moves": []}'], seen)
    assert asyncio.run(w.on_message(Msg(chan, "congrats on the MVP award, contract talk later"))) is False
    assert len(seen) == 1 and not chan.sent and not ag.pending


def test_other_channels_are_ignored():
    ag, chan = make()
    seen = []
    w = watcher(ag, [SIGN_REPLY], seen)
    assert asyncio.run(w.on_message(Msg(Chan("general", 3), "Mace signs Gucci 1yr"))) is False
    assert not seen


def test_screenshot_is_sent_to_the_model():
    ag, chan = make()
    seen = []
    w = watcher(ag, [SIGN_REPLY], seen)
    att = SimpleNamespace(url="https://cdn.discordapp.com/x.png", content_type="image/png", width=1200, height=800)
    asyncio.run(w.on_message(Msg(chan, "", attachments=[att])))
    assert seen[0]["messages"][0]["content"][1] == {"type": "image", "source": {"type": "url", "url": "https://cdn.discordapp.com/x.png"}}


# ---------------------------------------------------------------- approval and the double-apply guard

def _proposed():
    ag, chan = make()
    w = watcher(ag, [SIGN_REPLY], [])
    asyncio.run(w.on_message(Msg(chan, "Mace signs Gucci, 1 yr reserve")))
    mid = next(iter(ag.pending))
    return ag, chan, w, mid


def test_check_commits_tx_and_contract_row_and_links_the_commit():
    ag, chan, w, mid = _proposed()
    change = copy.deepcopy(ag.pending[mid])
    asyncio.run(react(ag, mid, "✅"))
    assert len(ag.puts) == 1 and mid not in ag.pending
    assert ag.puts[0]["message"].startswith("PactBot: Mace signs GGucci187") and "approved by cutcarter" in ag.puts[0]["message"]
    m = M.load_moves(ag.files["moves"])
    assert m["TX"][-1]["type"] == "Signed" and m["TX"][-1]["who"] == ["GGucci187"]
    assert any(r[1] == "GGucci187" for r in rows_of(m, "Team Mace"))
    assert M.dump_moves(m) == ag.files["moves"]
    assert "commit/abc" in chan.edits[-1] and "Saved by cutcarter" in chan.edits[-1] and len(chan.edits[-1]) <= 2000
    assert ag.live_moves() is not None  # answers use the new data before league.json rebuilds
    # the same approval coming back (e.g. pending restored after a restart) is not applied twice
    ag.pending[mid] = change
    ag._completed.clear()  # as after a restart: only the content checks against the site remain
    asyncio.run(react(ag, mid, "✅"))
    assert len(ag.puts) == 1 and "Already saved" in chan.edits[-1]


def test_double_check_applies_once():
    ag, chan, w, mid = _proposed()

    async def go():
        await asyncio.gather(react(ag, mid, "✅"), react(ag, mid, "✅"))
    asyncio.run(go())
    assert len(ag.puts) == 1


def test_exact_entry_already_logged_is_not_committed_even_without_ledger():
    ag, chan, w, mid = _proposed()
    change = copy.deepcopy(ag.pending[mid])
    asyncio.run(react(ag, mid, "✅"))
    ag.kv.clear()  # ledger lost
    ag.pending[mid] = change
    ag._completed.clear()  # as after a restart: only the content checks against the site remain
    asyncio.run(react(ag, mid, "✅"))
    assert len(ag.puts) == 1 and "Already on the site" in chan.edits[-1]


def test_cross_discards():
    ag, chan, w, mid = _proposed()
    asyncio.run(react(ag, mid, "❌"))
    assert mid not in ag.pending and not ag.puts and "Nothing saved" in chan.edits[-1]


def test_missing_league_moves_file_keeps_the_approval_and_says_why():
    ag, chan = make(missing=True)
    w = watcher(ag, [SIGN_REPLY], [])
    asyncio.run(w.on_message(Msg(chan, "Mace signs Gucci, 1 yr reserve")))
    assert "isn't merged" in chan.sent[0]  # the proposal already warns
    mid = next(iter(ag.pending))
    asyncio.run(react(ag, mid, "✅"))
    assert mid in ag.pending and not ag.puts and "isn't merged" in chan.sent[-1]


# ---------------------------------------------------------------- corrections

def test_admin_reply_corrects_the_proposal():
    ag, chan = make()
    seen = []
    fixed = json.dumps({"moves": [{"kind": "sign", "team": "Team Mace", "player": "GGucci187", "years": 2}]})
    w = watcher(ag, [SIGN_REPLY, fixed], seen)
    asyncio.run(w.on_message(Msg(chan, "Mace signs Gucci, 1 yr reserve")))
    mid = next(iter(ag.pending))
    old_pid = ag.pending[mid]["args"]["pid"]
    admin = SimpleNamespace(id=2, name="cutcarter", display_name="Cut", bot=False)
    fix = Msg(chan, "nah it's 2 years, not a reserve", author=admin, reference=SimpleNamespace(message_id=mid, resolved=None))
    assert asyncio.run(w.on_message(fix)) is True
    assert "Your earlier reading" in seen[1]["messages"][0]["content"][0]["text"] and "2 years" in seen[1]["messages"][0]["content"][0]["text"]
    assert mid not in ag.pending
    a = next(iter(ag.pending.values()))["args"]
    assert a["moves"][0]["years"] == 2 and not a["moves"][0].get("reserve") and a["pid"] != old_pid
    assert chan.sent[-1].startswith("✏️ Updated.") and "Mace signs GGucci187, 2 yrs" in chan.sent[-1]
    asyncio.run(react(ag, mid, "✅"))
    assert not ag.puts


def test_non_admin_reply_is_not_a_correction():
    ag, chan = make()
    w = watcher(ag, [SIGN_REPLY], [])
    asyncio.run(w.on_message(Msg(chan, "Mace signs Gucci, 1 yr reserve")))
    mid = next(iter(ag.pending))
    rando = SimpleNamespace(id=3, name="rando", display_name="R", bot=False)
    assert asyncio.run(w.on_message(Msg(Chan("general", 4), "it's 4 years", author=rando,
                                        reference=SimpleNamespace(message_id=mid, resolved=None)))) is False


# ---------------------------------------------------------------- chat tools

def test_chat_tool_goes_through_the_same_proposal():
    ag, chan = make()
    req = Msg(Chan("general", 4), "@bot sign Gucci to Mace 2yr", author=SimpleNamespace(id=2, name="cutcarter", display_name="Cut", bot=False))
    turn = SimpleNamespace(proposed=0)
    out = asyncio.run(T.propose_moves(ag, [{"kind": "release", "team": "Vee", "player": "CashoutAC", "release_type": "Cut"}],
                                      req, "cutcarter", turn=turn))
    assert "Proposal posted" in out and turn.proposed == 1
    mid = next(iter(ag.pending))
    assert ag.pending[mid]["kind"] == "moves" and ag.pending[mid]["args"]["moves"][0]["team"] == "Team Vee"
    assert "Vee cuts CashoutAC" in req.channel.sent[0]
    ag.client.chan = req.channel
    asyncio.run(ag.on_reaction(SimpleNamespace(user_id=1, message_id=mid, channel_id=4, emoji="✅"), lambda u: True))
    assert len(ag.puts) == 1


def test_move_tools_are_admin_only_tools():
    names = {t["name"] for t in Agent.TOOLS}
    for n in ("sign_player", "release_player", "trade_players", "contract_change"):
        assert n in names and n in Agent.ADMIN_TOOLS


# ---------------------------------------------------------------- backfill

def test_backfill_skips_duplicates_and_chatter_and_caps_proposals():
    ag, chan = make()
    out = Chan("admin", 5)
    dup = json.dumps({"moves": [{"kind": "release", "team": "Team Tre", "player": "GGucci187", "release_type": "Waived"}]})
    new1 = json.dumps({"moves": [{"kind": "release", "team": "Team Vee", "player": "CashoutAC", "release_type": "Cut"}]})
    new2 = SIGN_REPLY
    seen = []
    w = watcher(ag, [dup, new1, new2], seen)
    d = dt.datetime(2026, 12, 11, 2, 0, tzinfo=dt.timezone.utc)
    chan.history_msgs = [Msg(chan, "gg lol", created=d), Msg(chan, "Tre waives Gucci", created=d),
                         Msg(chan, "Vee cuts AC", created=d), Msg(chan, "Mace signs Gucci 1yr reserve", created=d)]
    stats = asyncio.run(w.backfill(chan, out, T.DEFAULT_SINCE, cap=1))
    assert stats["proposals"] == 1 and stats["duplicates"] == 1 and stats["more"] is True and len(seen) == 2
    assert len(out.sent) == 1 and "Vee cuts CashoutAC" in out.sent[0] and "discord.com/channels/1/9/" in out.sent[0]
    assert "Backfill" in out.sent[0]
    # next run continues where it stopped and doesn't re-read posts already read
    stats2 = asyncio.run(w.backfill(chan, out, T.DEFAULT_SINCE, cap=5))
    assert stats2["proposals"] == 1 and len(seen) == 3 and "Mace signs GGucci187" in out.sent[-1]
    assert "more posts" not in T.backfill_summary(stats2, T.DEFAULT_SINCE)
    assert "Dec 2" in T.backfill_summary(stats, T.DEFAULT_SINCE) and "more posts" in T.backfill_summary(stats, T.DEFAULT_SINCE)


def test_parse_since():
    now = dt.datetime(2026, 12, 17, 9, 0, tzinfo=T.TZ)
    assert T.parse_since(None, None, now) == T.DEFAULT_SINCE
    assert T.parse_since(None, "2026-12-05", now).day == 5
    assert T.parse_since(None, "Dec 9", now).day == 9
    assert T.parse_since(3, "Dec 9", now).day == 14


def test_cost_estimate():
    assert abs(T.estimate_cost(1_000_000, 100_000) - 3.0) < 1e-9


def test_roster_limit_is_7_not_counting_the_captain():
    # From Season 4 the max roster is 8 with the captain (Jon, Dec 22), so 7 besides the captain.
    m = sample()
    vee = rows_of(m, "Team Vee")
    base = M.limits(M.team_obj(m, "Team Vee"), m["CAPT3"].get("Team Vee"))["players"]
    for i in range(7 - base):
        vee.append([f"P{i}", f"Extra{i}", "1 yr", "1 yr", "ok", ""])
    assert M.limits(M.team_obj(m, "Team Vee"), m["CAPT3"].get("Team Vee"))["players"] == 7
    w = M.warnings({"kind": "sign", "team": "Team Vee", "player": "GGucci187", "years": 1}, m, LEAGUE_RAW, TODAY)
    assert any("not counting the captain (max 7)" in x for x in w), w
    six = sample()
    v2 = rows_of(six, "Team Vee")
    for i in range(6 - base):
        v2.append([f"Q{i}", f"Extra{i}", "1 yr", "1 yr", "ok", ""])
    w = M.warnings({"kind": "sign", "team": "Team Vee", "player": "GGucci187", "years": 1}, six, LEAGUE_RAW, TODAY)
    assert not any("players on the sheet" in x for x in w), w  # 7 players is allowed


# ---------------------------------------------------------------- C2: retry, reapproval, no stale commit

def _sign_reply(team, player, years=1, reserve=True):
    return json.dumps({"moves": [{"kind": "sign", "team": team, "player": player, "years": years, "reserve": reserve}]})


def _two_pending():
    ag, chan = make()
    w = watcher(ag, [_sign_reply("Team Mace", "GGucci187"), _sign_reply("Team Vee", "GGucci187")], [])
    asyncio.run(w.on_message(Msg(chan, "Mace signs Gucci, 1 yr reserve")))
    asyncio.run(w.on_message(Msg(chan, "Vee signs Gucci, 1 yr reserve")))
    ids = list(ag.pending)
    assert len(ids) == 2
    return ag, chan, ids[0], ids[1]


def test_prepare_evaluates_batch_moves_on_a_working_copy():
    ag, _chan = make()
    m = sample()
    # Team Vee starts at 4 used. Two 2-year signings together go over the cap of 12; independently neither does.
    moves, warns = T.prepare(ag, [
        {"kind": "sign", "team": "Team Vee", "player": "GGucci187", "years": 5, "reserve": True},
        {"kind": "sign", "team": "Team Vee", "player": "Mohskee420", "years": 5, "reserve": True},
    ], m)
    assert len(moves) == 2
    assert not any("over its cap" in w for w in warns[0])
    assert any("over its cap" in w for w in warns[1]), warns


def test_two_pending_signings_for_one_player_need_fresh_approval():
    ag, chan, first, second = _two_pending()
    asyncio.run(react(ag, first, "✅"))
    assert len(ag.puts) == 1 and first not in ag.pending
    asyncio.run(react(ag, second, "✅"))
    assert len(ag.puts) == 1 and second not in ag.pending
    fresh, = ag.pending
    assert "Facts changed" in chan.sent[-1]
    assert any("still under contract" in w for w in ag.pending[fresh]["args"]["warnings"][0])
    assert fresh != second and "Superseded" in chan.edits[-1]
    asyncio.run(react(ag, second, "✅"))
    assert len(ag.puts) == 1
    m = M.load_moves(ag.files["moves"])
    assert sum(1 for e in m["TX"] if e.get("who") == ["GGucci187"] and e.get("type") == "Signed") == 1
    # commissioner discretion: a fresh ✅ on the rewritten preview can still save
    asyncio.run(react(ag, fresh, "✅"))
    assert len(ag.puts) == 2 and not ag.pending


def test_competing_commit_during_put_reloads_warnings_and_does_not_apply_stale_facts():
    ag, chan, w, mid = _proposed()
    orig = ag._gh
    raced = {"n": 0}

    async def _gh(method, path, **kw):
        if method == "PUT" and raced["n"] == 0:
            raced["n"] += 1
            other = M.load_moves(ag.files["moves"])
            other, _ = M.apply_move(other, {"kind": "sign", "team": "Team Vee", "player": "GGucci187",
                                            "years": 1, "reserve": True, "date": "Dec 16"}, "other", today=TODAY)
            ag.files["moves"] = M.dump_moves(other)
            req = httpx.Request("PUT", "https://api.github.com/x")
            raise httpx.HTTPStatusError("conflict", request=req, response=httpx.Response(409, request=req))
        return await orig(method, path, **kw)

    ag._gh = _gh
    asyncio.run(react(ag, mid, "✅"))
    assert raced["n"] == 1 and not ag.puts and mid not in ag.pending and len(ag.pending) == 1
    assert "Facts changed" in chan.sent[-1]
    m = M.load_moves(ag.files["moves"])
    assert sum(1 for e in m["TX"] if e.get("who") == ["GGucci187"] and e.get("type") == "Signed") == 1


def test_stale_reaction_replay_after_facts_change_does_not_commit():
    ag, chan, first, second = _two_pending()
    asyncio.run(react(ag, first, "✅"))
    event = SimpleNamespace(user_id=1, message_id=second, channel_id=9, emoji="✅")
    asyncio.run(ag.on_reaction(event, lambda u: True))
    fresh, = ag.pending
    assert second != fresh and len(ag.puts) == 1
    asyncio.run(ag.on_reaction(event, lambda u: True))
    assert len(ag.puts) == 1 and list(ag.pending) == [fresh]
    assert list(ag.state.files["pending.json"][0]) == [str(fresh)]
    m = M.load_moves(ag.files["moves"])
    assert "GGucci187" not in M.rosters(m).get("Team Vee", [])


def test_second_rejection_after_reapproval_saves_nothing():
    ag, chan, first, second = _two_pending()
    asyncio.run(react(ag, first, "❌"))
    assert first not in ag.pending and not ag.puts
    asyncio.run(react(ag, second, "✅"))
    assert len(ag.puts) == 1 and second not in ag.pending  # first was rejected, so facts did not change
    ag, chan, first, second = _two_pending()
    asyncio.run(react(ag, first, "✅"))
    asyncio.run(react(ag, second, "✅"))  # facts changed, preview rewritten
    assert second not in ag.pending and len(ag.puts) == 1
    fresh, = ag.pending
    asyncio.run(react(ag, fresh, "❌"))
    assert not ag.pending
    assert second not in ag.pending and len(ag.puts) == 1
    assert "Nothing saved" in chan.edits[-1]


def test_multi_move_batch_revalidates_the_whole_preview():
    ag, chan = make()
    batch = json.dumps({"moves": [
        {"kind": "sign", "team": "Team Mace", "player": "GGucci187", "years": 1, "reserve": True},
        {"kind": "sign", "team": "Team Vee", "player": "Mohskee420", "years": 1, "reserve": True},
    ]})
    w = watcher(ag, [batch, _sign_reply("Team EJ", "GGucci187")], [])
    asyncio.run(w.on_message(Msg(chan, "Mace signs Gucci and Vee signs Mohskee")))
    batch_id = next(iter(ag.pending))
    asyncio.run(w.on_message(Msg(chan, "EJ signs Gucci")))
    other = next(k for k in ag.pending if k != batch_id)
    asyncio.run(react(ag, other, "✅"))
    assert len(ag.puts) == 1
    asyncio.run(react(ag, batch_id, "✅"))
    assert len(ag.puts) == 1 and batch_id not in ag.pending
    batch_id, = ag.pending
    assert "Facts changed" in chan.sent[-1]
    warns = ag.pending[batch_id]["args"]["warnings"]
    assert any("still under contract" in w for row in warns for w in row)
    m = M.load_moves(ag.files["moves"])
    assert not any(r[1] == "Mohskee420" for r in rows_of(m, "Team Vee"))


def test_warnings_that_no_longer_apply_are_not_carried_forward():
    big = sample()
    rows_of(big, "Team Vee").append(["X", "Mohskee420", "8 yrs", "8 yrs", "ok", ""])
    ag, chan = make(data=big)
    w = watcher(ag, [_sign_reply("Team Vee", "GGucci187", years=2)], [])
    asyncio.run(w.on_message(Msg(chan, "Vee signs Gucci 2yr reserve")))
    mid = next(iter(ag.pending))
    assert any("over its cap" in w for w in ag.pending[mid]["args"]["warnings"][0])
    released = M.load_moves(ag.files["moves"])
    released, _ = M.apply_move(released, {"kind": "release", "team": "Team Vee", "player": "Mohskee420",
                                          "release_type": "Waived", "date": "Dec 16"}, "x", today=TODAY)
    ag.files["moves"] = M.dump_moves(released)
    asyncio.run(react(ag, mid, "✅"))
    assert mid not in ag.pending and not ag.puts
    mid, = ag.pending
    assert "Facts changed" in chan.sent[-1]
    assert not any("over its cap" in w for w in ag.pending[mid]["args"]["warnings"][0])
    asyncio.run(react(ag, mid, "✅"))
    assert len(ag.puts) == 1 and mid not in ag.pending


def test_restart_after_commit_before_state_save_does_not_duplicate():
    ag, chan, w, mid = _proposed()
    change = copy.deepcopy(ag.pending[mid])
    asyncio.run(react(ag, mid, "✅"))
    assert len(ag.puts) == 1
    # process died after the site commit, before pending.json and tx_applied.json were saved
    ag.pending[mid] = change
    ag.kv.clear()
    ag._completed.clear()
    asyncio.run(react(ag, mid, "✅"))
    assert len(ag.puts) == 1
    m = M.load_moves(ag.files["moves"])
    assert sum(1 for e in m["TX"] if e.get("who") == ["GGucci187"] and e.get("type") == "Signed") == 1
    assert "Already" in chan.edits[-1]

def test_replacement_write_failure_leaves_original_terms_and_no_new_approval():
    from pactbot.state import StateError
    ag, chan, first, old = _two_pending()
    asyncio.run(react(ag, first, "✅"))
    original = copy.deepcopy(ag.pending[old])

    async def fail(*args):
        raise StateError("server_error")

    ag.state.write = fail
    asyncio.run(react(ag, old, "✅"))
    failed = max(chan.posted)
    assert failed != old and ag.pending == {old: original}
    assert list(ag.state.files["pending.json"][0]) == [str(old)]
    asyncio.run(react(ag, failed, "✅"))
    assert len(ag.puts) == 1


def test_replacement_send_failure_never_rebinds_old_approval():
    import discord
    ag, chan, first, old = _two_pending()
    asyncio.run(react(ag, first, "✅"))
    original = copy.deepcopy(ag.pending[old])

    async def fail(*args, **kwargs):
        raise discord.HTTPException(SimpleNamespace(status=403, reason="Forbidden"), "no send")

    chan.send = fail
    for _ in range(2):
        asyncio.run(react(ag, old, "✅"))
    assert ag.pending == {old: original} and len(ag.puts) == 1
