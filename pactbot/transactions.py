"""#transactions watcher: reads league moves posted in the transactions channel, proposes them, and saves approved
ones to pact-stats league_moves.json through the GitHub API (no database).

Flow for a new post in #transactions:
  1. cheap prefilter (keywords or a screenshot), so chatter never costs a model call
  2. Claude reads the text (+ up to 4 screenshots) and returns structured moves as JSON
  3. names are matched to gamertags (league data, links.json in private state, box scores); warnings are computed
  4. the bot replies with a short proposal; an admin reacts ✅ to save or ❌ to discard,
     or replies to the proposal with a fix and the bot re-proposes (same message, same reactions)
  5. on ✅ the agent's usual approval path calls apply_moves(): one commit to league_moves.json

Admins can also ask in chat (sign_player / release_player / trade_players / contract_change tools); those use the
same proposal and ✅ path. /backfill-transactions proposes moves from older posts that aren't in the file yet.

Optional env:
  TRANSACTIONS_CHANNEL_ID   channel id to watch (default: any text channel whose name contains "transactions")
  TRANSACTIONS_WATCH        "0" turns the live watcher off (tools and backfill still work). Default on.
  TRANSACTIONS_THREADS      "1" posts each proposal in a thread on the post instead of a reply. Default off.
  TRANSACTIONS_MODEL        model for parsing (default: the bot's Claude model)
  TX_PRICE_IN_PER_M, TX_PRICE_OUT_PER_M   USD per million tokens for the cost log (defaults 2 and 10; estimates only)
  TX_BACKFILL_CAP           proposals per /backfill-transactions run (default 10)
  TX_BACKFILL_PARSE_CAP     model calls per backfill run (default 40)
"""
from __future__ import annotations

import base64
import copy
import hashlib
import datetime as dt
import json
import logging
import os
import re
import time
import uuid
from dataclasses import replace

import discord
import httpx

from . import llm
from . import moves as M
from .state import StateError

log = logging.getLogger("pactbot.transactions")
try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover
    TZ = dt.timezone(dt.timedelta(hours=-5))

GOOD, BAD = "✅", "❌"
PATH = "league_moves.json"
SEEN_PATH = "tx_seen.json"
APPLIED_PATH = "tx_applied.json"
DEFAULT_SINCE = dt.datetime(2026, 12, 2, tzinfo=TZ)
MAX_IMAGES = 4
LIVE_SECONDS = 15 * 60  # use the just-committed data for answers until the site rebuild has surely landed
SITE_DELAY = "The site and league.json catch up in about 2–5 minutes (GitHub Pages rebuild); my own answers use it right away."

KEYWORDS = ("sign", "waive", "release", "cut ", " cut", "cuts", "trade", "traded", "extend", "extension", "re-sign", "resign",
            "option", "contract", "deal", "yr", "year", "reserve", "guaranteed", "acquire", "send", "sent", "roster",
            "drop", "dropped", "picked up", "pick up", "claim", "swap", "ntc", "no-trade", "no trade", "opt in", "opted",
            "token", "free agent", " fa ", "re-up", "reup", "flip", "added", "welcome")


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def estimate_cost(tokens_in: int, tokens_out: int) -> float:
    return tokens_in / 1e6 * env_float("TX_PRICE_IN_PER_M", 2.0) + tokens_out / 1e6 * env_float("TX_PRICE_OUT_PER_M", 10.0)


def is_tx_channel(ch) -> bool:
    if ch is None:
        return False
    want = (os.environ.get("TRANSACTIONS_CHANNEL_ID") or "").strip()
    if want:
        return str(getattr(ch, "id", "")) == want
    return "transactions" in (getattr(ch, "name", "") or "").lower() and not isinstance(ch, discord.Thread)


def watching() -> bool:
    return (os.environ.get("TRANSACTIONS_WATCH", "1") or "1").strip().lower() not in ("0", "false", "off", "no")


def usable(att) -> bool:
    ct = (getattr(att, "content_type", "") or "").lower()
    return ct.startswith("image/") and ct != "image/gif"


def prefilter(text: str, n_images: int) -> bool:
    """True when the post might be a move. A screenshot always goes through (signings are often posted as images)."""
    if n_images:
        return True
    t = " " + re.sub(r"\s+", " ", (text or "").lower()) + " "
    if len(t.strip()) < 6:
        return False
    if re.search(r"\b\d\s*(yr|yrs|year|years)\b|\b\d\s*\+\s*\d\b", t):
        return True
    return any(k in t for k in KEYWORDS)


def jump(guild_id, ch_id, msg_id) -> str:
    return f"https://discord.com/channels/{guild_id or '@me'}/{ch_id}/{msg_id}"


def resolve_mentions(msg, ids) -> str:
    """Replace <@id> with '@Name [gamertag X]' or '@Name [gamertag unknown]' so the model sees who was named."""
    text = msg.content or ""
    for u in getattr(msg, "mentions", []) or []:
        tag = None
        try:
            tag = ids.gamertag(u) if ids is not None else None
        except Exception:
            tag = None
        name = getattr(u, "display_name", None) or getattr(u, "name", "?")
        lab = f"@{name} [gamertag {tag}]" if tag else f"@{name} [gamertag unknown, Discord name {getattr(u, 'name', name)}]"
        text = re.sub(rf"<@!?{u.id}>", lab, text)
    return text


# ---------------------------------------------------------------- the model call

SYSTEM = """You read posts from the #transactions channel of Pact Elite Basketball, an NBA 2K crew league on Discord, and turn league moves into JSON. Reply with JSON only, no prose.

Teams are "Team <captain>" (e.g. "Team Mace"). Captains post moves for their own team. Contracts are counted in years (tokens).

Move kinds:
- "sign": a team signs a free agent (or claims a waived player). Fields: team, player, years, reserve, guaranteed_starter, no_trade, option ("player"/"team"/null).
- "release": a team waives, cuts, drops or releases a player. release_type: "Waived", "Cut" or "Released".
- "trade": players moving between teams. List EVERY piece in "pieces": {"player", "from", "to"}. Non-player pieces (picks, tokens) get "other": true.
- "contract_change": a re-sign ("change": "re-sign"), an extension ("extension") or an option exercised ("option", with option_exercised "player"/"team"). Fields: years (new length), option, guaranteed_starter, no_trade, reserve.

Rules:
- Skip awards, rulings, rule talk, questions, jokes, trash talk, stats, game results and anything that isn't a move. If nothing is a move, return {"moves": []}.
- "player" is the gamertag. Mentions are shown as @Name [gamertag X]; use X. If the gamertag is unknown, use the best name you have and say so in "uncertain".
- If the author is a captain and doesn't name the team, it's the author's team.
- A whole roster or contract sheet: one "sign" per player who isn't on that team's sheet yet, a "contract_change" for one whose terms changed. Skip players already on the sheet with the same terms.
- "1+1" or "1 yr + team option" means years 1 with option "team". "TO" = team option, "PO" = player option, "GS" = guaranteed starter, "NTC" = no-trade clause.
- Never guess numbers. Leave years null when not given, and put what's unclear in "uncertain" (one short sentence).
- "note": one plain sentence describing the move, using gamertags.

Output: {"moves": [{"kind": "...", "team": "...", "player": "...", "display": "name as written if different", "years": 2, "option": null, "option_exercised": null, "reserve": false, "guaranteed_starter": false, "no_trade": false, "release_type": null, "change": null, "teams": [], "pieces": [], "note": "...", "uncertain": ""}]}"""


def league_brief(m: dict | None, directory: str = "") -> str:
    out = []
    if m:
        caps = m.get("CAPT3") or {}
        for t in M.book(m):
            rows = [f"{r[0]}={r[1] or '?'} ({r[2]})" for r in t.get("rows", []) if M.active(r)]
            out.append(f"{t['team']} (captain {caps.get(t['team'], '?')}): " + "; ".join(rows))
    if directory:
        out.append("Discord names -> gamertags: " + directory[:3000])
    return "\n".join(out)


def build_prompt(post: str, author: str, when: str, brief: str, prev: list | None = None, correction: str = "",
                 fixer: str = "") -> str:
    parts = [f"Current contract sheets (active players):\n{brief}" if brief else "",
             f"Post by {author} at {when}:\n{post or '(no text, screenshot only)'}"]
    if prev is not None:
        parts.append("Your earlier reading of that post:\n" + json.dumps({"moves": prev}, ensure_ascii=False))
        parts.append(f"Correction from admin {fixer}:\n{correction}\n\nApply the correction and return the FULL corrected list of moves "
                     "(keep the moves it doesn't touch; drop a move if they say it's wrong).")
    return "\n\n".join(p for p in parts if p)


class MoveParser:
    def __init__(self, cfg: llm.AIConfig | None = None, http: httpx.AsyncClient | None = None):
        self.cfg = cfg or llm.claude_config()
        model = (os.environ.get("TRANSACTIONS_MODEL") or "").strip()
        if model:
            self.cfg = replace(self.cfg, model=model)
        self.http = http
        self.calls = self.tokens_in = self.tokens_out = 0

    @property
    def cost(self) -> float:
        return estimate_cost(self.tokens_in, self.tokens_out)

    async def parse(self, prompt: str, image_urls: list[str] | None = None) -> list[dict] | None:
        """The moves in the post ([] for none), or None if the model call failed."""
        from .find_missing import parse_json
        if not self.cfg.enabled:
            return None
        content: list[dict] = [{"type": "text", "text": prompt}]
        content += [{"type": "image", "source": {"type": "url", "url": u}} for u in (image_urls or [])[:MAX_IMAGES]]
        body = {"model": self.cfg.model, "max_tokens": 8000, "system": SYSTEM, "output_config": {"effort": "medium"}, "messages": [{"role": "user", "content": content}]}
        own = self.http is None
        http = self.http or httpx.AsyncClient(timeout=self.cfg.timeout)
        try:
            self.calls += 1
            r = await llm.post_with_retry(http, self.cfg, body, "transactions")
            if llm.bad_request(r) and image_urls:
                if await llm.inline_images(http, body["messages"]):
                    r = await llm.post_with_retry(http, self.cfg, body, "transactions")
                if llm.bad_request(r) and llm.swap_images_for_note(body["messages"]):
                    r = await llm.post_with_retry(http, self.cfg, body, "transactions")
            if r.status_code != 200:
                log.error("transactions: %s API %s: %s", self.cfg.name, r.status_code, r.text[:500])
                return None
            data = r.json()
        except Exception:
            log.exception("transactions: model call failed")
            return None
        finally:
            if own:
                await http.aclose()
        u = data.get("usage") or {}
        tin, tout = int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
        self.tokens_in += tin
        self.tokens_out += tout
        log.info("transactions: %s %s call, %d in / %d out tokens, est $%.4f (run total $%.4f)",
                 self.cfg.name, self.cfg.model, tin, tout, estimate_cost(tin, tout), self.cost)
        text = "".join(b.get("text", "") for b in data.get("content", []) if isinstance(b, dict) and b.get("type") == "text")
        parsed = parse_json(text)
        if not isinstance(parsed, dict):
            log.warning("transactions: model reply wasn't JSON: %s", text[:300])
            return None
        mv = parsed.get("moves")
        return [x for x in mv if isinstance(x, dict)] if isinstance(mv, list) else []


# ---------------------------------------------------------------- proposals

def proposal_text(moves: list[dict], warns: list[list[str]], link: str = "", missing: bool = False,
                  header: str = "Transaction") -> str:
    lines = [f"📋 **{header}**" + (f" ({link})" if link else "")]
    for i, (mv, ws) in enumerate(zip(moves, warns), 1):
        lines.append(f"{i}. {M.describe(mv)}")
        for w in ws:
            lines.append(f"   ⚠️ {w}")
        if mv.get("uncertain"):
            lines.append(f"   ❓ {mv['uncertain']}")
    if missing:
        lines.append("⚠️ " + M.MISSING_TEXT.replace(" Nothing was saved.", "") + " ✅ won't work until it is.")
    tail = f"React {GOOD} to save to the site or {BAD} to discard (admins). Reply to this message with a fix to change it."
    body = "\n".join(lines)
    room = 1990 - len(tail) - 2
    if len(body) > room:
        body = body[:room - 2].rsplit("\n", 1)[0] + "\n…"
    return body + "\n\n" + tail


class Store:
    """Reads league_moves.json from pact-stats main (cached for 2 minutes)."""

    def __init__(self, agent):
        self.agent = agent
        self.data: dict | None = None
        self.sha = ""
        self.at = 0.0
        self.missing = False

    async def get(self, force: bool = False) -> dict | None:
        if not force and self.data is not None and time.time() - self.at < 120:
            return self.data
        from .league_moves_db import (
            LeagueMoveError,
            database_moves_enabled,
            league_database_url,
            load_sheet,
        )
        if database_moves_enabled():
            try:
                self.data = await load_sheet(league_database_url())
                self.sha, self.at, self.missing = "database", time.time(), self.data is None
            except (LeagueMoveError, Exception):
                log.exception("couldn't read the league database sheet")
            return self.data
        if not self.agent.gh_token:
            return self.data
        try:
            cur = await self.agent._gh("GET", PATH)
            self.data = M.load_moves(base64.b64decode(cur["content"]).decode("utf-8"))
            self.sha, self.at, self.missing = cur.get("sha", ""), time.time(), False
        except httpx.HTTPStatusError as e:
            if e.response is not None and e.response.status_code == 404:
                self.missing, self.data = True, None
            else:
                log.exception("couldn't read %s", PATH)
        except Exception:
            log.exception("couldn't read %s", PATH)
        return self.data


def _store(agent) -> Store:
    st = getattr(agent, "moves_store", None)
    if st is None:
        st = agent.moves_store = Store(agent)
    return st


def prepare(agent, raw_moves: list[dict], m: dict | None) -> tuple[list[dict], list[list[str]]]:
    """Clean and canonicalize moves, and compute warnings against the current data.

    Successive moves in one proposal are evaluated on a working copy, in the same order they will be applied,
    so a later move sees earlier ones from the same batch. Warnings are recomputed for that sheet; nothing
    from an earlier preview is carried forward.
    """
    league_raw = getattr(agent.league, "raw", {}) or {}
    base = m or {"TX": [], "CONTRACTS3": [], "CAPT3": {}}
    tags = M.known_gamertags(base, league_raw)
    try:
        ids = getattr(agent, "ids", None)
        for name, tag in ((ids.links.get("by_name", {}) if ids else {}) or {}).items():
            tags.setdefault(M.norm(name), tag)
        for k, v in (league_raw.get("aliases") or {}).items():
            tags.setdefault(M.norm(k), v)
    except Exception:
        pass
    today = dt.datetime.now(TZ).date()
    work = copy.deepcopy(base) if m else None
    sheet = work if work is not None else base
    out, warns = [], []
    for x in raw_moves:
        mv = M.canon_move(x, sheet, tags)
        if mv.get("kind") not in M.KINDS:
            continue
        if mv["kind"] != "trade" and not (mv.get("team") and mv.get("player")):
            continue
        if mv["kind"] == "trade" and not mv.get("pieces"):
            continue
        out.append(mv)
        warns.append(M.warnings(mv, sheet, league_raw, today) if m else [])
        if work is not None:
            work, _, _ = M.apply_all(work, [mv], "preview", today=today)
            sheet = work
    return out, warns


def preview_snapshot(m: dict | None, moves: list[dict], warns: list[list[str]]) -> dict:
    """Material facts the commissioner saw: warnings plus roster, cap and limit state for involved players and teams."""
    if not m:
        return {"warnings": warns, "players": [], "teams": []}
    players, teams, seen_p, seen_t = [], [], set(), set()
    caps = m.get("CAPT3") or {}
    for mv in moves:
        for p in M.move_players(mv):
            key = M.norm(p)
            if not key or key in seen_p:
                continue
            seen_p.add(key)
            rows = []
            for t in M.book(m):
                for r in t.get("rows", []):
                    if M.same_player(r, p):
                        rows.append([t.get("team"), r[0], r[2], r[3], bool(M.active(r))])
            players.append([p, rows])
        for name in M.move_teams(mv):
            if not name or name in seen_t:
                continue
            seen_t.add(name)
            t = M.team_obj(m, name)
            if t:
                roster = sorted(M.norm(r[1] or r[0]) for r in t.get("rows", []) if M.active(r))
                teams.append([name, t.get("cap"), t.get("used"), M.limits(t, caps.get(name)), roster])
            else:
                teams.append([name, None, None, None])
    return {"moves": moves, "warnings": warns, "players": players, "teams": teams}


def facts_id(snapshot: dict) -> str:
    blob = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def bind_preview(args: dict, m: dict | None, moves: list[dict], warns: list[list[str]]) -> None:
    """Bind this pending approval to the facts currently on the sheet. A later change requires a fresh ✅."""
    args["moves"] = moves
    args["warnings"] = warns
    args["facts"] = facts_id(preview_snapshot(m, moves, warns))
    args["pid"] = uuid.uuid4().hex


def facts_changed(args: dict, m: dict | None, moves: list[dict], warns: list[list[str]]) -> bool:
    bound = args.get("facts")
    if bound:
        return facts_id(preview_snapshot(m, moves, warns)) != bound
    return True  # Legacy proposals have no verified baseline.


async def post_proposal(agent, moves: list[dict], warns: list[list[str]], *, reply_to=None, channel=None, source=None,
                        text: str = "", author: str = "", when: str = "", by: str = "", header: str = "Transaction"):
    """Post the proposal (reply, thread, or plain message) and register it as a pending approval. Returns the message."""
    if not await agent.approvals_durable():
        log.warning("proposal not posted: private storage unavailable")
        return None
    st = _store(agent)
    link = jump(getattr(getattr(source, "guild", None), "id", None), source.channel.id, source.id) if source is not None and reply_to is None else ""
    sheet = await st.get()
    moves, warns = prepare(agent, moves, sheet)
    if not moves:
        return None
    args = {"text": (text or "")[:1500], "author": author, "when": when, "header": header, "link": link}
    bind_preview(args, sheet, moves, warns)
    body = proposal_text(moves, warns, link, missing=st.missing, header=header)
    none = discord.AllowedMentions.none()
    posted = None
    if reply_to is not None:
        if (os.environ.get("TRANSACTIONS_THREADS") or "").strip() == "1" and is_tx_channel(getattr(reply_to, "channel", None)):
            try:
                th = await reply_to.create_thread(name=("Moves: " + M.describe(moves[0]))[:90])
                posted = await th.send(body, allowed_mentions=none)
            except (discord.HTTPException, AttributeError):
                log.warning("couldn't open a thread (Create Public Threads permission?); replying instead")
        if posted is None:
            try:
                posted = await reply_to.reply(body, mention_author=False, allowed_mentions=none)
            except discord.HTTPException:
                posted = await reply_to.channel.send(body, allowed_mentions=none)
    else:
        posted = await channel.send(body, allowed_mentions=none)
    try:
        await posted.add_reaction(GOOD)
        await posted.add_reaction(BAD)
    except discord.HTTPException:
        log.warning("Missing Add Reactions permission; approvers can still add the reactions themselves")
    ok = await agent.register_pending(posted, {
        "kind": "moves", "by": by,
        "args": args,
        "sources": [(source.channel.id, source.id)] if source is not None else []})
    return posted if ok else None


async def propose_moves(agent, raw_moves: list[dict], msg, by: str, text: str = "", turn=None) -> str:
    """Chat-tool path: one proposal replying to the admin's message. Returns the tool result for the model."""
    from .league_moves_db import database_moves_enabled
    if not database_moves_enabled() and not agent.gh_token:
        return "Site updates aren't set up (no GITHUB_TOKEN)."
    m = await _store(agent).get()
    moves, warns = prepare(agent, raw_moves, m)
    if not moves:
        return "That move is missing a team or a player. Ask them for it."
    await post_proposal(agent, moves, warns, reply_to=msg, text=text, author=by, when=M.tx_date(dt.datetime.now(TZ)), by=by)
    if turn is not None:
        turn.proposed += 1
    return "Proposal posted as its own message. Do not repeat or summarize it; your final text is discarded when a proposal was posted."


# ---------------------------------------------------------------- applying (called from Agent.apply on ✅)

async def apply_moves(agent, change: dict, approver: str):
    from .league_moves_db import apply_database_moves, database_moves_enabled
    if database_moves_enabled():
        return await apply_database_moves(agent, change, approver)
    from .agent import ApplyResult
    res = ApplyResult("")
    a = change.get("args") or {}
    pid = a.get("pid") or ""
    try:
        applied = await agent.get_state(APPLIED_PATH)
    except StateError:
        # Without the applied list a replayed ✅ could add the move twice: keep the approval and change nothing.
        res.message = "Private bot storage is unavailable, so I can't confirm this wasn't saved already. Nothing changed. React ✅ again later"
        res.keep_pending = True
        return res
    if pid and pid in (applied.get("applied") or []):
        res.message = "Already saved earlier. Nothing changed."
        return res
    st = _store(agent)
    for attempt in range(2):
        try:
            cur = await agent._gh("GET", PATH)
        except httpx.HTTPStatusError as e:
            if e.response is not None and e.response.status_code == 404:
                st.missing = True
                res.message = M.MISSING_TEXT + " React ✅ again once it's merged"
                res.keep_pending = True
                return res
            raise
        m = M.load_moves(base64.b64decode(cur["content"]).decode("utf-8"))
        today = dt.datetime.now(TZ).date()
        moves, warns = prepare(agent, list(a.get("moves") or []), m)
        _probe, added_probe, skipped_probe = M.apply_all(copy.deepcopy(m), list(moves), approver, today=today)
        if not added_probe:
            # Replay of this same approval after a commit: duplicate log checks win over reapproval.
            res.message = "Already on the site: " + "; ".join(M.describe(x) for x in skipped_probe) + ". Nothing changed."
            break
        if facts_changed(a, m, moves, warns):
            # Keep the change pending. The previous ✅ approved a different sheet; it cannot commit this one.
            bind_preview(a, m, moves, warns)
            change["args"] = a
            body = proposal_text(moves, warns, a.get("link", ""), header=a.get("header") or "Transaction")
            res.preview = "⚠️ Facts changed. Review this new proposal.\n" + body
            if len(res.preview) > 2000 or "\n…\n" in body:
                res.message = "Updated preview too long. Cancel and resubmit as smaller batches."
                res.keep_pending = True
                return res
            res.message = res.preview
            res.keep_pending = True
            res.reapprove = True
            return res
        a["moves"], a["warnings"] = moves, warns
        m, added, skipped = M.apply_all(m, list(moves), approver, today=today)
        if not added:
            res.message = "Already on the site: " + "; ".join(M.describe(x) for x in skipped) + ". Nothing changed."
            break
        title = M.describe(a["moves"][0]) + (f" (+{len(added) - 1} more)" if len(added) > 1 else "")
        body = M.dump_moves(m)
        try:
            put = await agent._gh("PUT", PATH, json={"message": f"PactBot: {title} (approved by {approver})",
                                                      "content": base64.b64encode(body.encode("utf-8")).decode(), "sha": cur["sha"]})
        except httpx.HTTPStatusError as e:
            if attempt == 0 and e.response is not None and e.response.status_code in (409, 422):
                continue  # someone committed in between: re-read and apply again
            raise
        url = ((put or {}).get("commit") or {}).get("html_url") or ""
        res.committed = True
        commit_sha = ((put or {}).get("commit") or {}).get("sha")
        if commit_sha:
            res.editorial_event = {"season": "s" + str(getattr(agent.league, "recording", "4")),
                                   "moves": [dict(tx, id=f"{commit_sha}:{i}") for i, tx in enumerate(added)]}
        st.data, st.at, st.missing = m, time.time(), False
        agent.moves_live = (time.time(), m)
        lines = [f"✅ Saved by {approver}:"] + [f"- {M.describe(x)}" for x in a["moves"] if x not in skipped]
        if skipped:
            lines.append("Already on the site, skipped: " + "; ".join(M.describe(x) for x in skipped))
        if url:
            lines.append(f"Commit: <{url}>")
        lines.append(SITE_DELAY)
        res.message = "\n".join(lines)[:1990]
        break
    if pid:
        for _ in range(2):
            try:
                applied = await agent.get_state(APPLIED_PATH)
            except StateError:
                log.warning("couldn't record applied transaction id; league_moves.json duplicate checks still apply")
                break
            ids = (applied.get("applied") or [])[-2000:] + [pid]
            if await agent.put_state(APPLIED_PATH, {"applied": ids}, "PactBot applied transactions"):
                break
    return res


# ---------------------------------------------------------------- the watcher

class Watcher:
    def __init__(self, agent, is_admin):
        self.agent = agent
        self.is_admin = is_admin
        self.parser: MoveParser | None = None
        self.seen: set[int] = set()
        self.seen_loaded = False

    def _parser(self) -> MoveParser:
        if self.parser is None:
            self.parser = MoveParser(self.agent.ai)
        return self.parser

    async def load_seen(self) -> None:
        if self.seen_loaded:
            return
        data = await self.agent.get_state(SEEN_PATH)
        self.seen |= {int(x) for x in (data.get("seen") or []) if str(x).isdigit()}
        self.seen_loaded = True

    async def save_seen(self) -> None:
        if not self.seen_loaded:
            return  # never replace the saved list with one that didn't start from it
        for _ in range(2):
            keep = sorted(self.seen)[-5000:]
            if await self.agent.put_state(SEEN_PATH, {"seen": [str(x) for x in keep]}, "PactBot transactions read"):
                return
            try:  # conflict or outage: merge what's saved now and try once more
                data = await self.agent.get_state(SEEN_PATH)
            except StateError:
                return
            self.seen |= {int(x) for x in (data.get("seen") or []) if str(x).isdigit()}

    def _pending_sources(self) -> set[int]:
        return {int(s[1]) for v in self.agent.pending.values() if v.get("kind") == "moves" for s in v.get("sources", [])}

    async def on_message(self, msg) -> bool:
        """Handle a message. True means it's taken care of and the @mention handler should skip it."""
        if getattr(msg.author, "bot", False):
            return False
        ref = getattr(getattr(msg, "reference", None), "message_id", None)
        if ref:
            if ref not in self.agent.pending:
                await self.agent.load_pending()
            ch = self.agent.pending.get(ref)
            if ch and ch.get("kind") == "moves" and self.is_admin(msg.author):
                await self.correct(msg, ref)
                return True
        if watching() and is_tx_channel(msg.channel):
            return await self.handle_post(msg) > 0
        return False

    async def read_post(self, msg) -> tuple[list[dict], list[list[str]], str, str] | None:
        """(moves, warnings, text, author label) for one post, or None if the prefilter skipped it or the model failed."""
        imgs = [a.url for a in getattr(msg, "attachments", []) if usable(a)][:MAX_IMAGES]
        if not prefilter(msg.content or "", len(imgs)):
            return None
        ids = getattr(self.agent, "ids", None)
        try:
            if ids is not None:
                await ids.load()
        except Exception:
            pass
        text = resolve_mentions(msg, ids)
        m = await _store(self.agent).get()
        author = ids.label(msg.author) if ids is not None else getattr(msg.author, "display_name", "?")
        when = M.tx_date(msg.created_at.astimezone(TZ))
        cap = ids.gamertag(msg.author) if ids is not None else None
        team = next((t for t, c in ((m or {}).get("CAPT3") or {}).items() if cap and M.norm(c) == M.norm(cap)), None)
        if team:
            author += f" (captain of {team})"
        brief = league_brief(m, ids.directory() if ids is not None else "")
        raw = await self._parser().parse(build_prompt(text, author, when, brief), imgs)
        if raw is None:
            return None
        for x in raw:
            x["date"] = when
        moves, warns = prepare(self.agent, raw, m)
        return moves, warns, text, author

    async def handle_post(self, msg) -> int:
        from .league_moves_db import database_moves_enabled
        if not database_moves_enabled() and not self.agent.gh_token:
            return 0
        got = await self.read_post(msg)
        if got is not None:
            self.seen.add(msg.id)  # a post the AI couldn't read stays unread, so /backfill-transactions picks it up
        if not got or not got[0]:
            return 0
        moves, warns, text, author = got
        await post_proposal(self.agent, moves, warns, reply_to=msg, source=msg, text=text, author=author,
                            when=M.tx_date(msg.created_at.astimezone(TZ)), by=msg.author.name)
        return 1

    async def correct(self, msg, mid: int) -> None:
        """An admin replied to a proposal with a fix: re-read with the correction and post a new approval."""
        change = self.agent.pending.get(mid)
        if not change or mid in self.agent._claimed:
            return
        a = change["args"]
        ids = getattr(self.agent, "ids", None)
        m = await _store(self.agent).get()
        fix = resolve_mentions(msg, ids)
        prompt = build_prompt(a.get("text", ""), a.get("author", ""), a.get("when", ""),
                              league_brief(m, ids.directory() if ids is not None else ""),
                              prev=a.get("moves") or [], correction=fix,
                              fixer=ids.label(msg.author) if ids is not None else msg.author.name)
        raw = await self._parser().parse(prompt, [])
        none = discord.AllowedMentions.none()
        if raw is None:
            await msg.reply("Couldn't read that fix (model call failed). The proposal is unchanged; try again.",
                            mention_author=False, allowed_mentions=none)
            return
        for x in raw:
            x["date"] = a.get("when") or x.get("date") or M.tx_date(dt.datetime.now(TZ))
        moves, warns = prepare(self.agent, raw, m)
        if mid not in self.agent.pending or mid in self.agent._claimed:
            return  # decided while we were thinking
        if not moves:
            if not await self.agent.update_pending(mid, None):
                await msg.reply(self.agent.NOT_SAVED, mention_author=False, allowed_mentions=none)
                return
            await self.agent._edit_or_send(msg.channel, mid, f"Discarded after {msg.author.name}'s fix: no moves left. Nothing saved.")
            await self.agent._clear_reactions(msg.channel, mid)
            return
        new = copy.deepcopy(self.agent.pending[mid])  # edit a copy: memory only changes once the fix is saved
        a = new["args"]
        bind_preview(a, m, moves, warns)
        a["text"] = (a.get("text", "") + f"\n[fix from {msg.author.name}: {fix}]")[:1500]
        body = proposal_text(moves, warns, a.get("link", ""), missing=_store(self.agent).missing, header=a.get("header") or "Transaction")
        self.agent._claimed.add(mid)
        try:
            if not await self.agent.replace_move_preview(msg.channel, mid, change, new, ("✏️ Updated. " + body)[:2000]):
                return
        finally:
            self.agent._claimed.discard(mid)
        try:
            await msg.add_reaction("👍")
        except discord.HTTPException:
            pass

    # ------------------------------------------------------------ backfill

    async def backfill(self, channel, out_channel, since: dt.datetime, *, cap: int | None = None,
                       parse_cap: int | None = None, scan_cap: int = 3000) -> dict:
        """Propose moves from posts since 'since' that aren't in league_moves.json yet. Oldest first, 'cap' proposals per run."""
        cap = cap or env_int("TX_BACKFILL_CAP", 10)
        parse_cap = parse_cap or env_int("TX_BACKFILL_PARSE_CAP", 40)
        try:
            await self.load_seen()
        except StateError:
            return {"scanned": 0, "parsed": 0, "proposals": 0, "duplicates": 0, "no_moves": 0, "more": False,
                    "missing": False, "state_unavailable": True}
        st = _store(self.agent)
        m = await st.get(force=True)
        stats = {"scanned": 0, "parsed": 0, "proposals": 0, "duplicates": 0, "no_moves": 0, "more": False, "missing": st.missing}
        pending_src = self._pending_sources()
        parser = self._parser()
        start_calls, start_cost = parser.calls, parser.cost
        async for msg in channel.history(limit=scan_cap, after=since, oldest_first=True):
            stats["scanned"] += 1
            if getattr(msg.author, "bot", False) or msg.id in self.seen or msg.id in pending_src:
                continue
            if any(str(r.emoji) == GOOD and getattr(r, "me", False) for r in getattr(msg, "reactions", [])):
                continue  # the bot already saved this one
            n_img = len([a for a in getattr(msg, "attachments", []) if usable(a)])
            if not prefilter(msg.content or "", n_img):
                self.seen.add(msg.id)
                continue
            if stats["proposals"] >= cap or parser.calls - start_calls >= parse_cap:
                stats["more"] = True
                break
            calls_before = parser.calls
            got = await self.read_post(msg)
            if parser.calls > calls_before:
                stats["parsed"] += 1
            if got is None:
                continue  # model call failed: not marked as read, so the next run retries it
            self.seen.add(msg.id)
            moves, warns, text, author = got
            day = msg.created_at.astimezone(TZ).date()
            keep = [(mv, w) for mv, w in zip(moves, warns) if not (m and M.duplicate_of(mv, m, day))]
            stats["duplicates"] += len(moves) - len(keep)
            if not moves:
                stats["no_moves"] += 1
            if not keep:
                continue
            await post_proposal(self.agent, [k[0] for k in keep], [k[1] for k in keep], channel=out_channel, source=msg,
                                text=text, author=author, when=M.tx_date(msg.created_at.astimezone(TZ)),
                                by=getattr(msg.author, "name", "?"), header="Backfill")
            stats["proposals"] += 1
        await self.save_seen()
        stats["calls"] = parser.calls - start_calls
        stats["cost"] = round(parser.cost - start_cost, 4)
        log.info("backfill-transactions: %s", stats)
        return stats


def backfill_summary(stats: dict, since: dt.datetime) -> str:
    if stats.get("state_unavailable"):
        return ("Backfill paused: private bot storage is unavailable, so I can't tell which posts were already read. "
                "Nothing was proposed. Try again later.")
    lines = [f"Backfill since {since.strftime('%b')} {since.day}: scanned {stats['scanned']} posts, read {stats['parsed']} with the model "
             f"({stats.get('calls', 0)} calls, est \x24{stats.get('cost', 0):.2f}), posted {stats['proposals']} proposals, "
             f"skipped {stats['duplicates']} moves already in league_moves.json."]
    if stats.get("missing"):
        lines.append("⚠️ " + M.MISSING_TEXT.replace(" Nothing was saved.", "") + " Duplicates couldn't be checked and ✅ won't work yet.")
    if stats.get("more"):
        lines.append("There are more posts to go. Approve or ❌ these, then run /backfill-transactions again for the next batch.")
    elif stats["proposals"] == 0:
        lines.append("Nothing new to propose.")
    return "\n".join(lines)[:1990]


def parse_since(days: int | None, since: str | None, now: dt.datetime | None = None) -> dt.datetime:
    now = now or dt.datetime.now(TZ)
    if days:
        return now - dt.timedelta(days=max(1, min(int(days), 180)))
    s = (since or "").strip()
    if s:
        try:
            d = dt.date.fromisoformat(s)
            return dt.datetime(d.year, d.month, d.day, tzinfo=TZ)
        except ValueError:
            d2 = M.parse_tx_date(s, now.date())
            if d2:
                return dt.datetime(d2.year, d2.month, d2.day, tzinfo=TZ)
    return DEFAULT_SINCE


def find_tx_channel(guild):
    want = (os.environ.get("TRANSACTIONS_CHANNEL_ID") or "").strip()
    chans = list(getattr(guild, "text_channels", []) or [])
    if want:
        return next((c for c in chans if str(c.id) == want), None)
    exact = [c for c in chans if c.name.lower() == "transactions"]
    loose = [c for c in chans if "transactions" in c.name.lower()]
    return (exact or loose or [None])[0]


def setup(tree, guild, watcher: Watcher) -> None:
    from discord import app_commands
    from .find_missing import is_admin
    running = {"on": False}

    @tree.command(name="backfill-transactions",
                  description="Admin only: propose #transactions moves (since Dec 2 by default) that aren't on the site yet",
                  guild=guild)
    @app_commands.describe(days="How many days back to read (overrides since)", since="Start date, e.g. 2026-12-02 or Dec 2")
    async def backfill_cmd(inter: discord.Interaction, days: int | None = None, since: str | None = None):
        if not is_admin(inter.user):
            await inter.response.send_message("Only league admins can run /backfill-transactions.", ephemeral=True)
            return
        if running["on"]:
            await inter.response.send_message("A backfill is already running.", ephemeral=True)
            return
        from .league_moves_db import database_moves_enabled
        if inter.guild is None or (not database_moves_enabled() and not watcher.agent.gh_token):
            await inter.response.send_message("Run this in the league server (and GITHUB_TOKEN must be set).", ephemeral=True)
            return
        if not watcher.agent.ai.enabled:
            await inter.response.send_message("The AI that reads the posts is off right now, so there's nothing to run.", ephemeral=True)
            return
        ch = find_tx_channel(inter.guild)
        if ch is None:
            await inter.response.send_message("Couldn't find the transactions channel (set TRANSACTIONS_CHANNEL_ID).", ephemeral=True)
            return
        await inter.response.defer(thinking=True)
        start = parse_since(days, since)
        running["on"] = True
        try:
            await watcher.agent.load_pending()
            stats = await watcher.backfill(ch, inter.channel, start)
        except discord.Forbidden:
            await inter.followup.send(f"I can't read the history of #{ch.name}. Give my role View Channel and Read Message History there.")
            return
        except Exception:
            log.exception("backfill failed")
            await inter.followup.send("/backfill-transactions failed. The error is in the bot logs. Nothing was saved.")
            return
        finally:
            running["on"] = False
        await inter.followup.send(backfill_summary(stats, start), allowed_mentions=discord.AllowedMentions.none())
