"""Private state (C1): a separate private destination, failures never look like first use, no public writes.

Everything here is synthetic: a fake GitHub API behind httpx.MockTransport, made-up repo names and tokens,
and fake Discord objects. No network, no real state.
"""
import asyncio
import base64
import copy
import datetime as dt
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pactbot import transactions as T  # noqa: E402
from pactbot.agent import Agent  # noqa: E402
from pactbot.identity import Identity  # noqa: E402
from pactbot.memory import Memory  # noqa: E402
from pactbot.state import StateError, StateStore  # noqa: E402

PRIVATE = "example-owner/league-private-synthetic"
PUBLIC = "jonwill08/pact-stats"
TOKEN = "synthetic-state-token-123"
SECRET_MARKER = "SYNTHETIC-PRIVATE-MARKER-9f3"


def b64(obj) -> str:
    raw = obj if isinstance(obj, (bytes, str)) else json.dumps(obj)
    return base64.b64encode(raw.encode() if isinstance(raw, str) else raw).decode()


class FakeGitHub:
    """Just enough of the GitHub REST API: repo info, branches, contents GET/PUT with sha checks."""

    def __init__(self, private=True, branch=True):
        self.repos = {PRIVATE: {"private": private, "branches": {"main": {}} if branch else {}},
                      PUBLIC: {"private": False, "branches": {"main": {}, "bot-state": {}}}}
        self.requests: list[httpx.Request] = []
        self.fault = None  # fn(request) -> Response | Exception | None
        self.n = 0

    def seed(self, path, data, repo=PRIVATE, branch="main"):
        self.n += 1
        self.repos[repo]["branches"][branch][path] = (b64(data), f"seed{self.n}")

    def data(self, path, repo=PRIVATE, branch="main"):
        got = self.repos[repo]["branches"][branch].get(path)
        return json.loads(base64.b64decode(got[0])) if got else None

    def writes(self, repo=None):
        return [r for r in self.requests if r.method in ("PUT", "POST", "PATCH", "DELETE")
                and (repo is None or f"/repos/{repo}/" in r.url.path)]

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if self.fault:
            out = self.fault(req)
            if isinstance(out, Exception):
                raise out
            if out is not None:
                return out
        parts = req.url.path.strip("/").split("/")
        if parts[0] != "repos" or len(parts) < 3:
            return httpx.Response(404, json={"message": "Not Found"})
        repo = self.repos.get(f"{parts[1]}/{parts[2]}")
        if repo is None:
            return httpx.Response(404, json={"message": "Not Found"})
        rest = parts[3:]
        if not rest:
            return httpx.Response(200, json={"private": repo["private"], "full_name": f"{parts[1]}/{parts[2]}"})
        if rest[0] == "branches":
            return httpx.Response(200 if rest[1] in repo["branches"] else 404, json={})
        if rest[0] == "contents":
            path = "/".join(rest[1:])
            if req.method == "GET":
                br = repo["branches"].get(req.url.params.get("ref", "main"))
                if br is None or path not in br:
                    return httpx.Response(404, json={"message": "Not Found"})
                content, sha = br[path]
                return httpx.Response(200, json={"content": content, "sha": sha})
            if req.method == "PUT":
                body = json.loads(req.content)
                br = repo["branches"].get(body.get("branch", "main"))
                if br is None:
                    return httpx.Response(404, json={})
                cur = br.get(path)
                if cur and body.get("sha") != cur[1]:
                    return httpx.Response(409 if body.get("sha") else 422, json={"message": "sha mismatch"})
                if not cur and body.get("sha"):
                    return httpx.Response(409, json={})
                self.n += 1
                br[path] = (body["content"], f"w{self.n}")
                return httpx.Response(201 if not cur else 200, json={"content": {"sha": f"w{self.n}"}})
        return httpx.Response(404, json={})


def store(gh, **kw):
    args = {"repo": PRIVATE, "token": TOKEN, "public_repo": PUBLIC}
    args.update(kw)
    return StateStore(transport=httpx.MockTransport(gh), **args)


class Chan:
    id = 42

    def __init__(self):
        self.sent = []

    async def send(self, text, **kw):
        self.sent.append(text)

    async def fetch_message(self, mid):
        chan = self

        class M:
            async def edit(self, content=None, **kw):
                chan.sent.append(content)
        return M()


class Client:
    user = SimpleNamespace(id=0)

    def __init__(self):
        self.chan = Chan()

    def get_channel(self, i):
        return self.chan

    def get_user(self, i):
        return SimpleNamespace(name="admin")


def agent(gh, monkeypatch=None, alerts=True):
    if monkeypatch is not None and alerts:
        monkeypatch.setenv("ADMIN_ALERT_CHANNEL_ID", "4242")
    ag = Agent(Client(), SimpleNamespace(raw={}, current="4", games=lambda *a: [], standings=lambda *a: [],
                                          all_players=lambda: [], resolve=lambda x: x))
    ag.gh_token = "synthetic-public-token"
    ag.state = store(gh)
    return ag


def assert_no_public_state_writes(gh):
    assert gh.writes(PUBLIC) == []
    assert not any("bot-state" in str(r.url) for r in gh.requests)
    assert not any(r.url.path.endswith("/git/refs") for r in gh.requests)


def run(coro):
    return asyncio.run(coro)


def http_error(status):
    return lambda req: httpx.Response(status, json={"message": "nope"}) if "/contents/" in req.url.path else None


# ------------------------------------------------------------ store: config and destination checks

@pytest.mark.parametrize("kw,kind", [({"repo": ""}, "missing_config"), ({"token": ""}, "missing_config"),
                                     ({"repo": "noslash"}, "bad_config"), ({"repo": PUBLIC}, "public_destination"),
                                     ({"repo": PUBLIC.upper()}, "public_destination")])
def test_bad_config_is_an_error_and_sends_nothing(kw, kind):
    gh = FakeGitHub()
    with pytest.raises(StateError) as e:
        run(store(gh, **kw).read("memory.json"))
    assert e.value.kind == kind
    assert gh.requests == []


def test_from_env_has_no_fallback_to_the_public_repo_or_token():
    st = StateStore.from_env({"GITHUB_TOKEN": "pub", "GITHUB_REPO": PUBLIC})
    assert st.repo == "" and st.token == "" and st.config_problem() == "missing_config"
    st = StateStore.from_env({"STATE_REPO": PRIVATE, "STATE_TOKEN": "t", "GITHUB_REPO": PUBLIC})
    assert st.configured and st.branch == "main"


def test_public_destination_is_refused_and_stays_refused():
    gh = FakeGitHub(private=False)
    st = store(gh)
    with pytest.raises(StateError) as e:
        run(st.read("pending.json"))
    assert e.value.kind == "destination_not_private"
    gh.repos[PRIVATE]["private"] = True  # even if it flips back, this process won't trust it until restart
    with pytest.raises(StateError):
        run(st.write("pending.json", {"x": 1}, "m", None))
    assert gh.writes() == []


def test_missing_repo_is_not_first_use():
    gh = FakeGitHub()
    del gh.repos[PRIVATE]
    with pytest.raises(StateError) as e:
        run(store(gh).read("links.json"))
    assert e.value.kind == "repo_missing_or_no_access"


def test_uninitialized_destination_is_not_created_automatically():
    gh = FakeGitHub(branch=False)
    with pytest.raises(StateError) as e:
        run(store(gh).write("memory.json", {"notes": []}, "m", None))
    assert e.value.kind == "not_initialized"
    assert gh.writes() == []
    assert_no_public_state_writes(gh)


# ------------------------------------------------------------ store: reads

def test_verified_absent_file_is_empty():
    gh = FakeGitHub()
    got = run(store(gh).read("tx_seen.json"))
    assert got.absent and got.data == {} and got.sha is None


def test_ambiguous_404_is_rechecked_and_not_treated_as_absent():
    gh = FakeGitHub()
    st = store(gh)
    run(st.verify())  # destination was fine a minute ago...
    gh.repos[PRIVATE]["private"] = True
    del gh.repos[PRIVATE]  # ...then the token lost access: the contents call now 404s too
    with pytest.raises(StateError) as e:
        run(st.read("pending.json"))
    assert e.value.kind == "repo_missing_or_no_access"


@pytest.mark.parametrize("status,kind", [(401, "unauthorized"), (403, "forbidden"), (429, "rate_limited"),
                                         (500, "server_error"), (502, "server_error"), (503, "server_error")])
def test_http_failures_are_errors(status, kind):
    gh = FakeGitHub()
    gh.seed("memory.json", {"notes": [{"id": 1, "text": SECRET_MARKER}]})
    gh.fault = http_error(status)
    with pytest.raises(StateError) as e:
        run(store(gh).read("memory.json"))
    assert e.value.kind == kind and e.value.status == status
    assert SECRET_MARKER not in str(e.value) and TOKEN not in str(e.value) and PRIVATE not in str(e.value)


def test_auth_failure_during_verify_is_an_error():
    gh = FakeGitHub()
    gh.fault = lambda req: httpx.Response(401, json={})
    with pytest.raises(StateError) as e:
        run(store(gh).read("memory.json"))
    assert e.value.kind == "unauthorized"


@pytest.mark.parametrize("exc,kind", [(httpx.ReadTimeout("slow"), "timeout"), (httpx.ConnectTimeout("slow"), "timeout"),
                                      (httpx.ConnectError("down"), "network_error")])
def test_timeouts_and_network_errors(exc, kind):
    gh = FakeGitHub()
    gh.fault = lambda req: exc
    with pytest.raises(StateError) as e:
        run(store(gh).read("memory.json"))
    assert e.value.kind == kind


@pytest.mark.parametrize("payload", [{"content": b64("{not json"), "sha": "a"}, {"content": b64([1, 2]), "sha": "a"},
                                     {"sha": "a"}, {"content": "%%%", "sha": "a"}, {"content": b64({"a": 1})}])
def test_malformed_files_are_errors(payload):
    gh = FakeGitHub()
    gh.fault = lambda req: httpx.Response(200, json=payload) if "/contents/" in req.url.path else None
    with pytest.raises(StateError) as e:
        run(store(gh).read("links.json"))
    assert e.value.kind == "malformed"


def test_write_conflict():
    gh = FakeGitHub()
    gh.seed("memory.json", {"notes": []})
    with pytest.raises(StateError) as e:
        run(store(gh).write("memory.json", {"notes": [1]}, "m", "stale-sha"))
    assert e.value.kind == "conflict"


# ------------------------------------------------------------ agent: get_state / put_state / alerts

def test_get_state_raises_and_sends_one_redacted_alert(monkeypatch):
    gh = FakeGitHub()
    gh.seed("memory.json", {"notes": [{"id": 1, "text": SECRET_MARKER}]})
    gh.fault = http_error(503)
    ag = agent(gh, monkeypatch)
    for _ in range(3):
        with pytest.raises(StateError):
            run(ag.get_state("memory.json"))
    sent = ag.client.chan.sent
    assert len(sent) == 1  # throttled
    assert "server_error" in sent[0] and "memory.json" in sent[0] and "503" in sent[0]
    for leak in (SECRET_MARKER, TOKEN, PRIVATE, "synthetic-public-token"):
        assert leak not in sent[0]


def test_alert_without_channel_only_logs(monkeypatch):
    monkeypatch.delenv("ADMIN_ALERT_CHANNEL_ID", raising=False)
    gh = FakeGitHub()
    gh.fault = http_error(500)
    ag = agent(gh, alerts=False)
    with pytest.raises(StateError):
        run(ag.get_state("links.json"))
    assert ag.client.chan.sent == []


def test_put_state_after_failed_read_writes_nothing(monkeypatch):
    gh = FakeGitHub()
    gh.seed("links.json", {"by_id": {"1": "Someone"}})
    gh.fault = http_error(500)
    ag = agent(gh, monkeypatch)
    assert run(ag.put_state("links.json", {}, "m")) is False
    assert gh.writes() == []
    assert gh.data("links.json") == {"by_id": {"1": "Someone"}}
    assert_no_public_state_writes(gh)


def test_put_state_detects_a_conflicting_save():
    gh = FakeGitHub()
    gh.seed("digest.json", {"last": "2026-12-13"})
    ag = agent(gh)
    assert run(ag.get_state("digest.json")) == {"last": "2026-12-13"}
    gh.seed("digest.json", {"last": "2026-12-20"})  # another instance saved in between
    assert run(ag.put_state("digest.json", {"last": "2026-12-14"}, "m")) is False
    assert gh.data("digest.json") == {"last": "2026-12-20"}
    # the next try re-reads first
    assert run(ag.put_state("digest.json", {"last": "2026-12-21"}, "m")) is True


def test_missing_config_suspends_state_without_touching_public_repo(monkeypatch):
    gh = FakeGitHub()
    ag = agent(gh, monkeypatch)
    ag.state = store(gh, repo="", token="")
    with pytest.raises(StateError):
        run(ag.get_state("memory.json"))
    assert run(ag.put_state("memory.json", {"notes": []}, "m")) is False
    ag.pending[1] = {"kind": "moves", "args": {}, "by": "u", "sources": []}
    run(ag.save_pending())
    assert gh.requests == []
    assert "missing_config" in ag.client.chan.sent[0]


# ------------------------------------------------------------ pending approvals and restart

def test_restart_during_outage_never_overwrites_saved_approvals(monkeypatch):
    gh = FakeGitHub()
    saved = {"111": {"kind": "moves", "args": {"pid": "p1"}, "by": "u", "sources": [[1, 2]]}}
    gh.seed("pending.json", saved)
    gh.fault = http_error(502)
    ag = agent(gh, monkeypatch)  # fresh process: nothing in memory yet
    assert run(ag.load_pending()) is False
    ag.pending[222] = {"kind": "moves", "args": {"pid": "p2"}, "by": "u", "sources": []}
    run(ag.save_pending())
    assert gh.writes() == [] and gh.data("pending.json") == saved
    # storage comes back: the saved approval is merged, then both are saved
    gh.fault = None
    run(ag.save_pending())
    assert set(gh.data("pending.json")) == {"111", "222"}
    assert ag.pending[111]["sources"] == [(1, 2)]
    assert_no_public_state_writes(gh)


def test_malformed_pending_file_is_not_replaced(monkeypatch):
    gh = FakeGitHub()
    gh.seed("pending.json", {"not-an-id": {"kind": "moves"}})
    ag = agent(gh, monkeypatch)
    assert run(ag.load_pending()) is False
    ag.pending[5] = {"kind": "moves", "args": {}, "by": "u", "sources": []}
    run(ag.save_pending())
    assert gh.writes() == []
    assert "malformed" in ag.client.chan.sent[0]


def test_pending_save_retries_once_on_conflict():
    gh = FakeGitHub()
    gh.seed("pending.json", {})
    ag = agent(gh)
    ag.pending[9] = {"kind": "moves", "args": {}, "by": "u", "sources": []}
    first = {"done": False}

    def race(req):
        if req.method == "PUT" and not first["done"]:
            first["done"] = True
            return httpx.Response(409, json={})
        return None
    gh.fault = race
    run(ag.save_pending())
    assert gh.data("pending.json") == {"9": {"kind": "moves", "args": {}, "by": "u", "sources": []}}


# ------------------------------------------------------------ memory, identity

def test_memory_outage_keeps_notes_and_refuses_changes(monkeypatch):
    gh = FakeGitHub()
    gh.seed("memory.json", {"notes": [{"id": 1, "text": "old", "by": "u", "at": "Dec 1"}]})
    ag = agent(gh, monkeypatch)
    mem = Memory(ag)
    assert run(mem.load(force=True)) is True and len(mem.notes) == 1
    gh.fault = http_error(500)
    assert run(mem.load(force=True)) is False and len(mem.notes) == 1
    out = run(mem.remember("new note", "u", dt.date(2026, 12, 18)))
    assert "unavailable" in out and len(mem.notes) == 1
    assert gh.writes() == []


def test_memory_conflicting_saves_keep_both_notes():
    gh = FakeGitHub()
    gh.seed("memory.json", {"notes": []})
    ag = agent(gh)
    mem = Memory(ag)
    other = {"done": False}

    def concurrent(req):  # another instance saves right before our first write lands
        if req.method == "PUT" and not other["done"]:
            other["done"] = True
            gh.seed("memory.json", {"notes": [{"id": 1, "text": "theirs", "by": "x", "at": "Dec 18"}]})
        return None
    gh.fault = concurrent
    run(mem.remember("ours", "u", dt.date(2026, 12, 18)))
    texts = [n["text"] for n in gh.data("memory.json")["notes"]]
    assert texts == ["theirs", "ours"]


def test_identity_outage_keeps_links_and_refuses_changes(monkeypatch):
    gh = FakeGitHub()
    gh.seed("links.json", {"by_id": {"7": "Tag7"}, "by_name": {}, "seen": {}})
    ag = agent(gh, monkeypatch)
    league = SimpleNamespace(raw={}, resolve=lambda x: x, all_players=lambda: ["Tag7", "Tag8"])
    ids = Identity(ag, league)
    run(ids.load(force=True))
    gh.fault = http_error(403)
    assert run(ids.load(force=True)) is False and ids.links["by_id"] == {"7": "Tag7"}
    assert "unavailable" in run(ids.link(None, "someone", "Tag8"))
    assert "unavailable" in run(ids.unlink(None, "someone"))
    ids.dirty, ids.flushed_at = True, 0
    run(ids.flush())
    assert ids.dirty and gh.writes() == []


# ------------------------------------------------------------ transactions: dedup-dependent paths

def test_apply_moves_pauses_when_applied_ids_cannot_be_read(monkeypatch):
    gh = FakeGitHub()
    gh.seed("tx_applied.json", {"applied": ["p1"]})
    gh.fault = http_error(500)
    ag = agent(gh, monkeypatch)
    public_calls = []

    async def _gh(method, path, **kw):
        public_calls.append((method, path))
        raise AssertionError("league_moves.json must not be touched")
    ag._gh = _gh
    res = run(T.apply_moves(ag, {"args": {"pid": "p2", "moves": [{"type": "sign"}]}}, "admin"))
    assert res.keep_pending and not res.committed and "unavailable" in res.message
    assert public_calls == [] and gh.writes() == []


def test_backfill_pauses_when_seen_list_cannot_be_read(monkeypatch):
    gh = FakeGitHub()
    gh.seed("tx_seen.json", {"seen": ["1", "2"]})
    gh.fault = lambda req: httpx.ReadTimeout("slow")
    ag = agent(gh, monkeypatch)
    w = T.Watcher(ag, lambda u: True)

    class NoHistory:
        def history(self, **kw):
            raise AssertionError("must not scan without the seen list")
    stats = run(w.backfill(NoHistory(), None, dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)))
    assert stats["state_unavailable"] and stats["proposals"] == 0
    assert "paused" in T.backfill_summary(stats, dt.datetime(2026, 12, 1))
    w.seen.add(99)
    run(w.save_seen())  # not loaded: must not replace the saved list
    assert gh.writes() == [] and gh.data("tx_seen.json") == {"seen": ["1", "2"]}


def test_save_seen_merges_on_conflict():
    gh = FakeGitHub()
    gh.seed("tx_seen.json", {"seen": ["1"]})
    ag = agent(gh)
    w = T.Watcher(ag, lambda u: True)
    run(w.load_seen())
    gh.seed("tx_seen.json", {"seen": ["1", "5"]})  # someone else saved meanwhile
    w.seen.add(3)
    run(w.save_seen())
    assert gh.data("tx_seen.json") == {"seen": ["1", "3", "5"]}


def test_every_failure_mode_makes_zero_public_state_writes(monkeypatch):
    faults = [http_error(s) for s in (401, 403, 404, 500, 503)] + [lambda r: httpx.ReadTimeout("t"),
                                                                    lambda r: httpx.Response(200, json={"content": "%%", "sha": "a"})
                                                                    if "/contents/" in r.url.path else None]
    for fault in faults:
        gh = FakeGitHub()
        gh.seed("pending.json", {"1": {"kind": "moves", "args": {}, "by": "u", "sources": []}})
        gh.fault = fault
        ag = agent(gh, monkeypatch)
        ag.pending[2] = {"kind": "moves", "args": {}, "by": "u", "sources": []}
        run(ag.save_pending())
        run(ag.put_state("memory.json", {"notes": []}, "m"))
        run(Memory(ag).remember("x", "u", dt.date(2026, 12, 18)))
        assert_no_public_state_writes(gh)
        assert gh.data("pending.json") == {"1": {"kind": "moves", "args": {}, "by": "u", "sources": []}}


# ------------------------------------------------------------ pending saves: races and durability (review on #18)

from state_fakes import MemoryState  # noqa: E402

E = lambda tag: {"kind": "moves", "args": {"pid": tag}, "by": "u", "sources": []}  # noqa: E731


def test_retry_after_concurrent_save_rebuilds_snapshot_and_keeps_newer_approval():
    """Reviewer repro: another writer saves during our first PUT; the retry must not write the stale body."""
    gh = FakeGitHub()
    gh.seed("pending.json", {"111": E("a")})
    ag = agent(gh)
    assert run(ag.load_pending())
    ag.pending[222] = E("b")
    raced = {"done": False}

    def other_instance(req):
        if req.method == "PUT" and "pending.json" in req.url.path and not raced["done"]:
            raced["done"] = True
            gh.seed("pending.json", {"111": E("a"), "333": E("c")})  # lands first; our PUT now has a stale sha
        return None
    gh.fault = other_instance
    assert run(ag.save_pending()) is True
    assert set(gh.data("pending.json")) == {"111", "222", "333"}
    assert 333 in ag.pending


def test_concurrent_removal_elsewhere_and_local_resolution_are_not_resurrected():
    gh = FakeGitHub()
    gh.seed("pending.json", {"111": E("a"), "444": E("d")})
    ag = agent(gh)
    assert run(ag.load_pending())
    ag.pending[222] = E("b")          # new here
    ag.pending.pop(444)               # resolved here
    raced = {"done": False}

    def other_instance(req):  # elsewhere: 111 resolved, 333 proposed (444 still in their copy)
        if req.method == "PUT" and not raced["done"]:
            raced["done"] = True
            gh.seed("pending.json", {"444": E("d"), "333": E("c")})
        return None
    gh.fault = other_instance
    assert run(ag.save_pending()) is True
    assert set(gh.data("pending.json")) == {"222", "333"}
    assert set(ag.pending) == {222, 333}


class SlowState(MemoryState):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.inflight = self.max_inflight = 0

    async def write(self, *a, **k):
        self.inflight += 1
        self.max_inflight = max(self.max_inflight, self.inflight)
        await asyncio.sleep(0.01)
        try:
            return await super().write(*a, **k)
        finally:
            self.inflight -= 1


def test_saves_in_one_process_are_serialized_and_end_matching_memory():
    ag = agent(FakeGitHub())
    ag.state = SlowState({"pending.json": {"1": E("a"), "2": E("b")}})

    async def go():
        assert await ag.load_pending()

        async def add(k):
            ag.pending[k] = E(str(k))
            assert await ag.save_pending()

        async def resolve(k):
            ag.pending.pop(k, None)
            assert await ag.save_pending()
        await asyncio.gather(add(10), resolve(1), add(11), resolve(2), add(12))
    run(go())
    assert ag.state.max_inflight == 1
    assert set(ag.state.files["pending.json"][0]) == {"10", "11", "12"}
    assert set(ag.pending) == {10, 11, 12}


def test_backend_contract_lets_another_store_replace_github():
    """Pending tracking only uses read/write/verify with an opaque version, so another backend can slot in."""
    ag = agent(FakeGitHub())
    ag.state = MemoryState({"pending.json": {"5": E("x")}})
    ag.pending[6] = E("y")
    assert run(ag.save_pending())
    assert set(ag.state.files["pending.json"][0]) == {"5", "6"}


class Posted:
    def __init__(self, i):
        self.id, self.edits, self.reactions = i, [], []

    async def edit(self, content=None, **kw):
        self.edits.append(content)

    async def add_reaction(self, e):
        self.reactions.append(e)


class Src:
    def __init__(self):
        self.channel = SimpleNamespace(id=5, send=self._send, name="general")
        self.id, self.sent, self.author = 77, [], SimpleNamespace(name="admin")

    async def _send(self, text, **kw):
        self.sent.append(text)
        return Posted(900 + len(self.sent))

    async def reply(self, text, **kw):
        return await self._send(text)


def test_no_proposal_is_posted_when_approvals_cannot_be_tracked():
    ag = agent(FakeGitHub())
    ag.state = MemoryState(down="server_error")
    src = Src()
    out = run(T.post_proposal(ag, [{"type": "sign", "team": "Team A", "player": "P"}], [[]], reply_to=src, by="admin"))
    assert out is None and src.sent == [] and ag.pending == {}
    turn = SimpleNamespace(queued=[], proposed=0, sources=[])
    msg = run(ag.propose(src, turn, "grade_out", {"player": "P", "label": "G1"}))
    assert "unavailable" in msg and src.sent == [] and ag.pending == {}


def test_proposal_that_cannot_be_saved_is_withdrawn_and_gone_after_restart():
    ag = agent(FakeGitHub())
    ag.state = MemoryState()
    posted = Posted(321)

    async def fail():
        return False
    ag.save_pending = fail
    assert run(ag.register_pending(posted, E("z"))) is False
    assert 321 not in ag.pending and posted.edits == [ag.UNTRACKED]
    # restart: storage never had it, so it doesn't come back and its reactions do nothing
    ag2 = agent(FakeGitHub())
    ag2.state = ag.state
    assert run(ag2.load_pending()) and 321 not in ag2.pending


def test_approve_is_refused_while_approvals_cannot_be_recorded():
    ag = agent(FakeGitHub())
    ag.state = MemoryState({"pending.json": {"55": E("m")}})
    assert run(ag.load_pending())
    applied = []

    async def apply(change, who):
        applied.append(change)
    ag.apply = apply
    ag.state.down = "timeout"
    chan = Chan()
    run(ag._decide(55, "\u2705", SimpleNamespace(name="admin"), chan))
    assert applied == [] and 55 in ag.pending and "Not published" in chan.sent[0]


def test_cancel_and_drop_that_cannot_be_saved_leave_the_approval_unchanged():
    """Otherwise a restart would bring back the old version and a later ✅ could apply what was cancelled."""
    ag = agent(FakeGitHub())
    games = [{"date": "Dec 8", "sides": [{"team": "A", "pts": 50}, {"team": "B", "pts": 40}]},
             {"date": "Dec 8", "sides": [{"team": "C", "pts": 45}, {"team": "D", "pts": 41}]}]
    ag.state = MemoryState({"pending.json": {"55": E("m"), "66": {"kind": "add_games", "args": {"games": games},
                                                                  "by": "u", "sources": []}}})
    assert run(ag.load_pending())
    ag.state.down = "server_error"
    chan = Chan()
    run(ag._decide(55, "\u274c", SimpleNamespace(name="admin"), chan))
    assert 55 in ag.pending and chan.sent[-1].startswith("Not cancelled")
    assert run(ag.drop_pending(66, 1, chan)) is True
    assert len(ag.pending[66]["args"]["games"]) == 2 and "dropped" not in ag.pending[66]
    ag.state.down = ""
    run(ag._decide(55, "\u274c", SimpleNamespace(name="admin"), chan))  # works once storage is back
    assert 55 not in ag.pending and "55" not in ag.state.files["pending.json"][0]


# ------------------------------------------------------------ content-aware merge and post-publish clearing (review 2)

from pactbot.agent import ApplyResult  # noqa: E402


def two_writers(files):
    """Our agent plus a handle to mutate 'storage' as another writer would."""
    ag = agent(FakeGitHub())
    ag.state = MemoryState(files)
    assert run(ag.load_pending())
    return ag, ag.state


def external_write(st, path, data):
    st.n += 1
    st.files[path] = (copy.deepcopy(data), f"ext{st.n}")



def test_edit_made_elsewhere_survives_an_unrelated_local_save():
    """Reviewer repro: a corrected entry must not revert when we remove a different approval."""
    ag, st = two_writers({"pending.json": {"111": E("old"), "222": E("b")}})
    external_write(st, "pending.json", {"111": E("corrected"), "222": E("b")})
    ag.pending.pop(222)
    assert run(ag.save_pending())
    assert st.files["pending.json"][0] == {"111": E("corrected")}
    assert ag.pending[111]["args"]["pid"] == "corrected"


def test_conflicting_edits_keep_storage_version_and_reject_the_local_edit():
    ag, st = two_writers({"pending.json": {"111": E("old")}})
    external_write(st, "pending.json", {"111": E("theirs")})
    ok = run(ag.update_pending(111, E("ours")))
    assert ok is False
    assert st.files["pending.json"][0]["111"]["args"]["pid"] == "theirs"
    assert ag.pending[111]["args"]["pid"] == "theirs"
    # a later edit made on top of their version goes through
    assert run(ag.update_pending(111, E("ours-on-top"))) is True
    assert st.files["pending.json"][0]["111"]["args"]["pid"] == "ours-on-top"


def test_same_edit_on_both_sides_is_not_a_conflict():
    ag, st = two_writers({"pending.json": {"111": E("old")}})
    external_write(st, "pending.json", {"111": E("same")})
    assert run(ag.update_pending(111, E("same"))) is True


def test_local_edit_of_an_approval_resolved_elsewhere_is_rejected():
    ag, st = two_writers({"pending.json": {"111": E("old"), "222": E("b")}})
    external_write(st, "pending.json", {"222": E("b")})
    assert run(ag.update_pending(111, E("ours"))) is False
    assert 111 not in ag.pending and set(st.files["pending.json"][0]) == {"222"}


def test_resolved_here_stays_resolved_even_if_edited_elsewhere():
    ag, st = two_writers({"pending.json": {"111": E("old"), "222": E("b")}})
    external_write(st, "pending.json", {"111": E("edited"), "222": E("b")})
    assert run(ag.update_pending(111, None)) is True
    assert set(st.files["pending.json"][0]) == {"222"}


def test_failed_clear_after_publish_alerts_blocks_replay_and_retries(monkeypatch):
    monkeypatch.setenv("ADMIN_ALERT_CHANNEL_ID", "4242")
    ag, st = two_writers({"pending.json": {"55": E("m"), "66": E("other")}})
    calls = []

    async def apply(change, who):
        calls.append(change)
        st.down = "server_error"  # storage fails right after the commit landed
        return ApplyResult("✅ Saved", committed=True)
    ag.apply = apply
    ag.CLEAR_RETRY = (0, 0)
    chan = Chan()

    async def scenario():
        await ag._decide(55, "\u2705", SimpleNamespace(name="admin"), chan)
        assert 55 in ag._completed and 55 not in ag.pending
        await ag._decide(55, "\u2705", SimpleNamespace(name="admin"), chan)  # replayed ✅ in this process
        assert len(calls) == 1
        assert "55" in st.files["pending.json"][0]  # still stored: not cleared yet
        st.down = ""
        await asyncio.gather(*list(ag._clear_tasks))  # the background retry
    run(scenario())
    assert set(st.files["pending.json"][0]) == {"66"}
    assert any("published_but_not_cleared" in m for m in ag.client.chan.sent)
    for leak in (TOKEN, PRIVATE, "\"pid\""):
        assert all(leak not in m for m in ag.client.chan.sent)


def test_completed_approval_is_not_adopted_back_from_storage():
    ag, st = two_writers({"pending.json": {"55": E("m")}})
    ag._completed.add(55)
    ag.pending.pop(55)
    ag._pending_base = {}  # worst case: storage looks like it was added elsewhere
    ag.pending[77] = E("new")
    assert run(ag.save_pending())
    assert set(st.files["pending.json"][0]) == {"77"} and 55 not in ag.pending
