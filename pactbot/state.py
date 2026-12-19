"""Private bot state: pending approvals, memory, who's who, digest and transaction dedup.

State lives in its own private GitHub repository with its own token (STATE_REPO, STATE_TOKEN, optional
STATE_BRANCH, default "main"). It is never written to the public site repo, never falls back to it, and
the branch is never created automatically: the owner provisions and initializes the repo once.

Reads tell apart:
  - a file that is verifiably absent (repo reachable, private, branch exists, file 404) -> {} is safe
  - everything else (bad config, 401, 403, missing repo, missing branch, public repo, 5xx, timeouts,
    malformed JSON) -> StateError. Callers must not treat that as first use and must not overwrite.

Nothing here logs or alerts with state contents, the token or the repo name.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Protocol

import httpx

log = logging.getLogger("pactbot.state")

API = "https://api.github.com"
VERIFY_TTL = 600  # re-check that the destination is still private and initialized every 10 minutes


class StateError(Exception):
    """Private state couldn't be read or written. `kind` is a short, safe label; there's no payload."""

    def __init__(self, kind: str, path: str = "", status: int | None = None, op: str = "read"):
        self.kind, self.path, self.status, self.op = kind, path, status, op
        super().__init__(self.redacted())

    def redacted(self) -> str:
        bits = [f"{self.kind} while trying to {self.op}"]
        if self.path:
            bits.append(f"`{self.path}`")
        if self.status:
            bits.append(f"(HTTP {self.status})")
        return " ".join(bits)


@dataclass
class Read:
    data: dict
    sha: str | None      # opaque version token of what was read; None when verifiably absent
    absent: bool


class StateBackend(Protocol):
    """What the bot needs from private storage. StateStore (private GitHub repo) is one implementation; a
    database backend (e.g. private Postgres tables) can replace it as long as it keeps these semantics:

    - read(key) -> Read. Read({}, None, True) only for a verified-missing key; any failure raises StateError.
    - write(key, data, message, version) replaces the value only if it is still at `version` (None = must not
      exist yet) and returns the new version token, or raises StateError("conflict") if someone else wrote first.
    - verify() raises StateError unless the destination is reachable, private and initialized.
    - configured is False when settings are missing; nothing then falls back to public storage.
    """

    configured: bool

    async def verify(self) -> None: ...

    async def read(self, path: str) -> Read: ...

    async def write(self, path: str, data: dict, message: str, sha: str | None) -> str | None: ...


def _kind_for(status: int) -> str:
    if status == 401:
        return "unauthorized"
    if status == 403:
        return "forbidden"
    if status == 404:
        return "not_found"
    if status in (409, 422):
        return "conflict"
    if status == 429:
        return "rate_limited"
    if status >= 500:
        return "server_error"
    return "unexpected_status"


class StateStore:
    def __init__(self, repo: str = "", token: str = "", branch: str = "main", public_repo: str = "",
                 transport: httpx.AsyncBaseTransport | None = None, timeout: float = 20):
        self.repo = (repo or "").strip()
        self.token = (token or "").strip()
        self.branch = (branch or "main").strip()
        self.public_repo = (public_repo or "").strip()
        self.transport = transport
        self.timeout = timeout
        self.verified_at = 0.0
        self.refused: StateError | None = None  # a destination that turned out public stays refused until restart

    @classmethod
    def from_env(cls, env=None, transport=None) -> "StateStore":
        env = os.environ if env is None else env
        return cls(env.get("STATE_REPO", ""), env.get("STATE_TOKEN", ""), env.get("STATE_BRANCH", "") or "main",
                   public_repo=env.get("GITHUB_REPO", "jonwill08/pact-stats"), transport=transport)

    # ------------------------------------------------------------ config

    def config_problem(self) -> str:
        if not self.repo or not self.token:
            return "missing_config"
        if "/" not in self.repo:
            return "bad_config"
        if self.public_repo and self.repo.lower() == self.public_repo.lower():
            return "public_destination"  # the site repo is public: never store private state there
        return ""

    @property
    def configured(self) -> bool:
        return not self.config_problem()

    # ------------------------------------------------------------ HTTP

    def _client(self) -> httpx.AsyncClient:
        kw = {"timeout": self.timeout}
        if self.transport is not None:
            kw["transport"] = self.transport
        return httpx.AsyncClient(**kw)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json"}

    async def _req(self, h: httpx.AsyncClient, method: str, url: str, path: str, op: str, **kw) -> httpx.Response:
        try:
            return await h.request(method, url, headers=self._headers(), **kw)
        except httpx.TimeoutException:
            raise StateError("timeout", path, op=op) from None
        except httpx.HTTPError:
            raise StateError("network_error", path, op=op) from None

    def _check_config(self, path: str, op: str) -> None:
        if self.refused is not None:
            raise StateError(self.refused.kind, path, op=op)
        bad = self.config_problem()
        if bad:
            raise StateError(bad, path, op=op)

    async def verify(self, h: httpx.AsyncClient | None = None, force: bool = False, path: str = "") -> None:
        """The destination must exist, be reachable, be private and have the state branch. Never creates anything."""
        self._check_config(path, "verify")
        if not force and time.time() - self.verified_at < VERIFY_TTL:
            return
        own = h is None
        h = h or self._client()
        try:
            r = await self._req(h, "GET", f"{API}/repos/{self.repo}", path, "verify")
            if r.status_code == 404:
                raise StateError("repo_missing_or_no_access", path, 404, "verify")
            if r.status_code != 200:
                raise StateError(_kind_for(r.status_code), path, r.status_code, "verify")
            try:
                info = r.json()
            except ValueError:
                raise StateError("malformed_response", path, op="verify") from None
            if not isinstance(info, dict) or info.get("private") is not True:
                self.refused = StateError("destination_not_private", path, op="verify")
                raise self.refused
            b = await self._req(h, "GET", f"{API}/repos/{self.repo}/branches/{self.branch}", path, "verify")
            if b.status_code == 404:
                raise StateError("not_initialized", path, 404, "verify")
            if b.status_code != 200:
                raise StateError(_kind_for(b.status_code), path, b.status_code, "verify")
            self.verified_at = time.time()
        finally:
            if own:
                await h.aclose()

    # ------------------------------------------------------------ files

    async def read(self, path: str) -> Read:
        self._check_config(path, "read")
        async with self._client() as h:
            await self.verify(h, path=path)
            r = await self._req(h, "GET", f"{API}/repos/{self.repo}/contents/{path}", path, "read",
                                params={"ref": self.branch})
            if r.status_code == 404:
                # A 404 can also mean the token lost access or the branch went away: confirm before calling it absent.
                self.verified_at = 0.0
                await self.verify(h, force=True, path=path)
                return Read({}, None, True)
            if r.status_code != 200:
                raise StateError(_kind_for(r.status_code), path, r.status_code)
            try:
                cur = r.json()
                data = json.loads(base64.b64decode(cur["content"]))
                sha = cur["sha"]
            except (ValueError, KeyError, TypeError):
                raise StateError("malformed", path) from None
            if not isinstance(data, dict) or not isinstance(sha, str):
                raise StateError("malformed", path)
            return Read(data, sha, False)

    async def write(self, path: str, data: dict, message: str, sha: str | None) -> str | None:
        """Create (sha None) or replace (sha of the version that was read). 409/422 -> StateError('conflict').
        Returns the new file sha when GitHub reports it."""
        self._check_config(path, "write")
        if not isinstance(data, dict):
            raise StateError("bad_payload", path, op="write")
        body = {"message": message, "branch": self.branch,
                "content": base64.b64encode(json.dumps(data, indent=1, ensure_ascii=False).encode()).decode()}
        if sha:
            body["sha"] = sha
        async with self._client() as h:
            await self.verify(h, path=path)
            r = await self._req(h, "PUT", f"{API}/repos/{self.repo}/contents/{path}", path, "write", json=body)
            if r.status_code not in (200, 201):
                raise StateError(_kind_for(r.status_code), path, r.status_code, "write")
            try:
                return ((r.json() or {}).get("content") or {}).get("sha")
            except (ValueError, AttributeError):
                return None
