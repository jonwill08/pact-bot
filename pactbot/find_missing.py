"""One-time, admin-only /find-missing sweep: look through the league Discord for roster and contract data the site is missing.

REPORT ONLY. Nothing here writes to the site repo or commits anywhere. The result is a summary posted in the channel plus
a Markdown report and a JSON file (for a later step that applies approved fixes) attached to it.

Steps:
  1. Work out the gaps from the league data the bot already has (league.json): contract rows with no gamertag, players in
     Season 3 box scores who aren't on any roster, teams whose contracts were never posted, and the date of the last
     logged transaction.
  2. Scan the channels the bot is allowed to read (same READ_CHANNELS rules as read_channel / search_messages), using
     the search history cache, back FIND_MISSING_DAYS days (default 180), at most FIND_MISSING_SCAN_CAP messages
     (default 20000).
  3. Keep only messages that could matter (move/contract/rule keywords, the gap names, gamertags), and send those to
     Claude in batches to pull out structured findings.
  4. Check every finding: it must cite a message that was actually sent, and any gamertag must be one the league knows.
     Build the sources (channel, ET date, author, jump link) from the real messages, never from the model's text.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import logging
import os
import re

import discord
import httpx

from . import channels, llm

log = logging.getLogger("pactbot.find_missing")

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover
    TZ = dt.timezone(dt.timedelta(hours=-5))

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

MOVE_WORDS = ("sign", "trade", "traded", "waive", "waived", "release", "released", "cut ", "drop", "extend", "extension",
              "option", "re-sign", "resign", "re sign", "contract", "deal", "years", " yr", "free agent",
              "roster", "token", "pick up", "picked up", "acquire", "welcome", "joined", "buyout", "ntc", "no-trade")
RULE_WORDS = ("rule", "ruling", "allowed", "allow", "can't", "cannot", "illegal", "legal", "commissioner", "playoff",
              "captain", "deadline", "second waive", "2nd waive", "cost a token", "costs a token")
PRIORITY_HINTS = ("transaction", "trade", "signing", "free", "contract", "roster", "rule", "commission", "announce")

RULE_QUESTIONS = {
    "contract_changes": "Are contract changes (extensions, options, re-signings) allowed, and when?",
    "playoff_moves": "Can moves (trades, signings, releases) happen during the playoffs?",
    "captain_trades": "Can captains be traded?",
    "second_waive": "What does a team's second (or later) waive in a season cost?",
}

BATCH_CHARS = 14000      # roughly 4k tokens of messages per extraction call
MAX_BATCHES = 40
MAX_CANDIDATES = 2500
MAX_IMAGES = 12
MAX_MSG_CHARS = 1500


def days_back() -> int:
    return int(os.environ.get("FIND_MISSING_DAYS", "180") or 180)


def scan_cap() -> int:
    return int(os.environ.get("FIND_MISSING_SCAN_CAP", "20000") or 20000)


def _norm(s) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def is_admin(user) -> bool:
    ids = {int(x) for x in re.split(r"[,\s]+", os.environ.get("ALLOWED_USER_IDS", "")) if x.strip().isdigit()}
    names = {x.strip().lower().lstrip("@") for x in os.environ.get("ALLOWED_USERNAMES", "").split(",") if x.strip()}
    return user.id in ids or (getattr(user, "name", "") or "").lower() in names


# ---------------------------------------------------------------- gaps from the league data

def parse_tx_date(s: str, ref: dt.datetime) -> dt.datetime | None:
    """'Dec 2 · 9:30 PM' -> aware ET datetime. The log has no year: use the latest such date not after ref (+1 day)."""
    m = re.match(r"\s*([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})(?:\s*[·,-]?\s*(\d{1,2}):(\d{2})\s*([AP]M))?", s or "", re.I)
    if not m or m.group(1).lower() not in MONTHS:
        return None
    mon, day = MONTHS[m.group(1).lower()], int(m.group(2))
    hour, minute = 0, 0
    if m.group(3):
        hour, minute = int(m.group(3)) % 12 + (12 if m.group(5).upper() == "PM" else 0), int(m.group(4))
    for year in (ref.year, ref.year - 1):
        try:
            d = dt.datetime(year, mon, day, hour, minute, tzinfo=TZ)
        except ValueError:
            continue
        if d <= ref + dt.timedelta(days=1):
            return d
    return None


def compute_gaps(raw: dict, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(TZ)
    cur = str(raw.get("current_season", "3"))
    season = (raw.get("seasons") or {}).get(cur, {})
    contracts = raw.get("contracts") or []
    captains = set((season.get("captains") or {}).values())
    rosters = season.get("rosters") or {}
    rostered = {p for r in rosters.values() for p in r}

    null_rows = []
    for c in contracts:
        for row in c.get("rows") or []:
            row = list(row) + [None] * 6
            if not row[1]:
                null_rows.append({"team": c.get("team"), "name": row[0], "deal": row[2], "note": row[5] or ""})

    plays: dict[str, dict] = {}
    for key in ("games", "po_games"):
        for g in season.get(key) or []:
            for sd in g.get("sides") or []:
                for p in sd.get("players") or []:
                    e = plays.setdefault(p["p"], {"games": 0, "teams": set(), "dates": set()})
                    e["games"] += 1
                    e["teams"].add(sd.get("team", "?"))
                    if g.get("date"):
                        e["dates"].add(g["date"])
    unrostered = [{"player": p, "games": e["games"], "played_for": sorted(e["teams"]), "dates": sorted(e["dates"])}
                  for p, e in sorted(plays.items()) if p not in rostered]

    no_contracts = []
    by_team = {c.get("team"): c for c in contracts}
    for team in list(rosters) + [t for t in by_team if t not in rosters]:
        c = by_team.get(team)
        rows = (c or {}).get("rows") or []
        posted = [r for r in rows if len(r) > 2 and r[2] and "not posted" not in str(r[2]).lower()]
        if c is None or not posted:
            no_contracts.append({"team": team, "players": [r[1] or r[0] for r in rows] or rosters.get(team, []),
                                 "note": (c or {}).get("note", "no contract entry")})

    tx = raw.get("transactions") or []
    # The last logged transaction is the last entry in the log (entries can be inserted earlier out of date order).
    # An entry with no time counts as the start of that day, so later posts that day still show up.
    last = None
    for t in reversed(tx):
        d = parse_tx_date(t.get("d", ""), now)
        if d:
            last = (d, t)
            break
    known_tags = sorted({p for p in rostered} | {r[1] for c in contracts for r in c.get("rows") or [] if len(r) > 1 and r[1]}
                        | set(plays) | captains)
    return {
        "season": cur,
        "null_gamertags": null_rows,
        "unrostered": unrostered,
        "no_contracts": no_contracts,
        "last_tx": {"when": last[0].isoformat(), "label": last[1].get("d"),
                    "what": f"{last[1].get('team')} {last[1].get('type')} {', '.join(last[1].get('who') or [])}"} if last else None,
        "tx_logged": [{"d": t.get("d"), "team": t.get("team"), "type": t.get("type"), "who": t.get("who") or []} for t in tx],
        "captains": sorted(captains),
        "teams": sorted(set(rosters) | set(by_team)),
        "aliases": raw.get("aliases") or {},
        "known_tags": known_tags,
    }


# ---------------------------------------------------------------- scanning

def _priority(ch) -> int:
    n = (getattr(ch, "name", "") or "").lower()
    n += " " + (getattr(getattr(ch, "parent", None), "name", "") or "").lower()
    for i, h in enumerate(PRIORITY_HINTS):
        if h in n:
            return i
    return len(PRIORITY_HINTS)


async def scan(ctx, now: dt.datetime) -> dict:
    """Fetch allowed channels back days_back() days. ctx has .channel, .guild, .author (the admin who ran it)."""
    chans, err = await channels._search_channels(ctx, "all")
    chans = sorted(chans, key=_priority)
    cutoff = now - dt.timedelta(days=days_back())
    budget = scan_cap()
    fetched = 0
    problems: list[str] = []
    failed: set = set()
    for ch in chans:  # catch up on anything posted since the cache was filled
        h = channels._hist(ch.id)
        if h.newest is None or budget <= 0:
            continue
        n, e = await channels._catch_up(ch, h, min(budget, 1000))
        fetched += n
        budget -= n
        if e:
            problems.append(e)
            failed.add(ch.id)
    # priority channels first, each paged back fully before the next, so the transactions channel is never starved
    incomplete = []
    for ch in chans:
        if ch.id in failed:
            continue
        h = channels._hist(ch.id)
        while budget > 0 and not channels._covered(h, cutoff):
            n, e = await channels._fetch_older(ch, h, min(500, budget))
            fetched += n
            budget -= n
            if e:
                problems.append(e)
                failed.add(ch.id)
                break
        if ch.id not in failed and not channels._covered(h, cutoff):
            incomplete.append(ch.name)
    msgs = []
    per_channel = {}
    for ch in chans:
        rows = [m for m in channels._hist(ch.id).msgs.values() if m.created_at >= cutoff]
        per_channel[ch.name] = {"messages": len(rows), "oldest": min((m.created_at for m in rows), default=None)}
        msgs += [(ch, m) for m in rows]
    msgs.sort(key=lambda x: (x[1].created_at, x[1].id))
    return {"channels": chans, "messages": msgs, "fetched": fetched, "problems": problems,
            "incomplete": incomplete, "per_channel": per_channel, "cutoff": cutoff, "error": err}


# ---------------------------------------------------------------- prefilter

def gap_terms(gaps: dict) -> set[str]:
    terms = set()
    for r in gaps["null_gamertags"]:
        name = re.sub(r"\b(PG|SG|SF|PF|C)\b", "", str(r["name"]), flags=re.I).strip()
        terms.add(name.lower())
        first = name.split()
        if first and len(first[0]) >= 3:
            terms.add(first[0].lower())
    for u in gaps["unrostered"]:
        terms.add(u["player"].lower())
    for t in gaps["no_contracts"]:
        terms.add(t["team"].lower().replace("team ", ""))
        terms |= {p.lower() for p in t["players"]}
    targets = {_norm(t) for t in terms}
    for k, v in gaps["aliases"].items():
        if _norm(v) in targets and len(k) >= 3:
            terms.add(k.lower())
    return {t for t in terms if len(_norm(t)) >= 3}


def _contains(hay: str, term: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", hay) is not None


def prefilter(scanned: dict, gaps: dict, me, lab) -> list[dict]:
    terms = gap_terms(gaps)
    rows = scanned["messages"]
    info: list[dict | None] = []
    for ch, m in rows:
        if me is not None and m.author == me:
            info.append(None)
            continue
        text = channels._visible_text(m, me, lab)
        hay = (text + " " + channels._author_names(m.author, lab)).lower()
        prio = _priority(ch) < len(PRIORITY_HINTS)
        why = []
        if any(w in hay for w in MOVE_WORDS):
            why.append("move")
        if any(w in hay for w in RULE_WORDS):
            why.append("rule")
        if any(_contains(hay, t) for t in terms):
            why.append("gap name")
        imgs = [a for a in getattr(m, "attachments", []) or []
                if channels.usable_image(getattr(a, "content_type", None), getattr(a, "width", None), getattr(a, "height", None))]
        if prio and imgs and len(text) < 40:
            why.append("image post")
        info.append({"ch": ch, "m": m, "text": text, "who": lab(m.author), "why": why, "images": imgs, "prio": prio})
    keep = {i for i, x in enumerate(info) if x and x["why"]}
    # neighbours: the next message often carries the terms ("2 years" right after "signed X")
    for i in sorted(keep):
        for j in (i - 1, i + 1):
            if 0 <= j < len(rows) and j not in keep and info[j] is not None and rows[j][0].id == rows[i][0].id:
                if abs((rows[j][1].created_at - rows[i][1].created_at).total_seconds()) < 900 and len(info[j]["text"]) >= 3:
                    info[j]["why"] = ["next to a match"]
                    keep.add(j)
    return [info[i] for i in sorted(keep)]


def fmt_et(d: dt.datetime) -> str:
    return d.astimezone(TZ).strftime("%b %d %Y %I:%M %p").replace(" 0", " ") + " ET"


def jump(guild_id, ch_id, msg_id) -> str:
    return f"https://discord.com/channels/{guild_id}/{ch_id}/{msg_id}"


def msg_line(x: dict) -> str:
    m = x["m"]
    text = x["text"]
    if len(text) > MAX_MSG_CHARS:
        text = text[:MAX_MSG_CHARS] + "…"
    ref = ""
    r = getattr(m, "reference", None)
    if r is not None and getattr(r, "message_id", None):
        ref = f" (reply to {r.message_id})"
    img = f" [{len(x['images'])} image{'s' if len(x['images']) > 1 else ''} attached]" if x["images"] else ""
    ok = " [checked]" if any(str(rr.emoji) in ("✅", "✔️", "☑️") for rr in getattr(m, "reactions", []) or []) else ""
    return f"[{m.id}] #{x['ch'].name} | {fmt_et(m.created_at)} | {x['who']}: {text or '(no text)'}{img}{ok}{ref}"


# ---------------------------------------------------------------- extraction

SYSTEM = """You extract facts from a Discord league's chat history for a data cleanup. You are careful and literal.

Rules:
- Only report what the messages actually say. Never guess, infer a gamertag from a nickname, or fill gaps from general knowledge.
- Every finding must cite the id(s) of the message(s) it comes from, copied exactly from the [id] at the start of the line.
- If messages disagree (different teams, terms or gamertags for the same thing), report each version and say they conflict.
- Players are identified by gamertag when the message gives one. Keep display names exactly as written otherwise.
- Rumors, jokes and proposals that nobody confirmed are not moves; skip them, unless they are a commissioner ruling.
- Reply with ONE JSON object and nothing else."""


def gaps_brief(gaps: dict) -> str:
    lines = ["GAPS TO FILL (from the league site's data):"]
    lines.append("1. Contract rows with no gamertag: " + ("; ".join(
        f"{r['name']} ({r['team']}, {r['deal']})" for r in gaps["null_gamertags"]) or "none"))
    lines.append(f"2. Played in Season {gaps.get('season', '3')} but not on any roster: " + ("; ".join(
        f"{u['player']} (played for {', '.join(u['played_for'])})" for u in gaps["unrostered"]) or "none"))
    lines.append("3. Teams whose contracts were never posted: " + ("; ".join(
        f"{t['team']} (roster: {', '.join(t['players'])})" for t in gaps["no_contracts"]) or "none"))
    lt = gaps["last_tx"]
    lines.append("4. Transactions after the last logged one" + (f" ({lt['label']} ET: {lt['what']})" if lt else "") +
                 ": trades, signings, releases/waives, extensions, options, re-signings.")
    lines.append("5. Rule calls: " + " ".join(f"[{k}] {v}" for k, v in RULE_QUESTIONS.items()))
    lines.append("Teams: " + ", ".join(gaps["teams"]) + ". Captains: " + ", ".join(gaps["captains"]))
    if gaps["aliases"]:
        lines.append("Known aliases (name -> gamertag): " + "; ".join(f"{k}->{v}" for k, v in gaps["aliases"].items()))
    return "\n".join(lines)


def batch_prompt(gaps: dict, lines: list[str], image_ids: list[str]) -> str:
    out = [gaps_brief(gaps), "", "MESSAGES (oldest first). Format: [id] #channel | date ET | author: text", *lines, ""]
    if image_ids:
        out.append("Images are attached after this text, in this order, for messages: " + ", ".join(image_ids) +
                   ". Read them; they are often contract or roster posts.")
    out += ["", 'Return JSON: {"findings": [ ... ]} where each finding is one of:',
            '{"kind":"gamertag","name":"<contract row name from gap 1>","gamertag":"<gamertag>","confidence":"high|medium|low","sources":["id"],"quote":"short quote"}',
            '{"kind":"signing","player":"<player from gap 2>","team":"Team X","signed_by":"who","when":"as stated","terms":"deal terms as stated, or empty","confidence":"...","sources":["id"],"quote":"..."}',
            '{"kind":"team_contract","team":"<team from gap 3>","player":"gamertag or name","terms":"deal terms as stated","confidence":"...","sources":["id"],"quote":"..."}',
            '{"kind":"transaction","type":"trade|signing|release|extension|option|re-signing|other","team":"Team X","players":["..."],"details":"what happened, including the other team in a trade","terms":"deal terms if stated","when":"as stated","confidence":"...","sources":["id"],"quote":"..."}',
            '{"kind":"rule","topic":"contract_changes|playoff_moves|captain_trades|second_waive","ruling":"what was said","by":"who said it","confidence":"...","sources":["id"],"quote":"..."}',
            'Only include findings that answer one of the gaps. If nothing here answers any gap, return {"findings": []}.']
    return "\n".join(out)


def parse_json(text: str) -> dict | None:
    m = re.search(r"\{.*\}", (text or "").strip(), re.S)
    if not m:
        return None
    for attempt in (m.group(0), re.sub(r",\s*([}\]])", r"\1", m.group(0))):
        try:
            return json.loads(attempt)
        except json.JSONDecodeError:
            continue
    return None


class Extractor:
    def __init__(self, cfg: llm.AIConfig | None = None, http: httpx.AsyncClient | None = None):
        self.cfg = cfg or llm.claude_config()
        self.http = http
        self.calls = 0
        self.in_tokens = 0
        self.out_tokens = 0
        self.errors: list[str] = []

    async def ask(self, prompt: str, images: list) -> dict | None:
        content: list[dict] = [{"type": "text", "text": prompt}]
        for a in images:
            content.append({"type": "image", "source": {"type": "url", "url": a.url}})
        body = {"model": self.cfg.model, "max_tokens": 12000, "system": SYSTEM, "output_config": {"effort": "medium"},
                "messages": [{"role": "user", "content": content}]}
        own = self.http is None
        http = self.http or httpx.AsyncClient(timeout=300)
        try:
            self.calls += 1
            r = await llm.post_with_retry(http, self.cfg, body, "find-missing")
            if llm.bad_request(r) and images:
                log.warning("find-missing: %s rejected a batch with images, retrying without them", self.cfg.name)
                body["messages"][0]["content"] = content[:1]
                self.calls += 1
                r = await llm.post_with_retry(http, self.cfg, body, "find-missing")
            if r.status_code != 200:
                self.errors.append("the Anthropic account hit its spend limit or ran out of credit" if llm.out_of_money(r)
                                   else f"{self.cfg.name} API {r.status_code}")
                log.error("find-missing: %s API %s: %s", self.cfg.name, r.status_code, r.text[:500])
                return None
            data = r.json()
        except Exception as e:  # network trouble: record it and carry on with the other batches
            self.errors.append(f"{self.cfg.name} call failed ({type(e).__name__})")
            log.exception("find-missing: model call failed")
            return None
        finally:
            if own:
                await http.aclose()
        u = data.get("usage") or {}
        self.in_tokens += int(u.get("input_tokens") or 0)
        self.out_tokens += int(u.get("output_tokens") or 0)
        text = "".join(b.get("text", "") for b in data.get("content", []) if isinstance(b, dict) and b.get("type") == "text")
        parsed = parse_json(text)
        if parsed is None:
            self.errors.append("a batch reply wasn't valid JSON")
        return parsed


def make_batches(cands: list[dict]) -> list[tuple[list[dict], list[str]]]:
    batches: list[list[dict]] = []
    cur: list[dict] = []
    size = 0
    for x in cands:
        n = len(msg_line(x)) + 1
        if cur and size + n > BATCH_CHARS:
            batches.append(cur)
            cur, size = [], 0
        cur.append(x)
        size += n
    if cur:
        batches.append(cur)
    return [(b, [msg_line(x) for x in b]) for b in batches]


# ---------------------------------------------------------------- checking and merging

KINDS = {"gamertag", "signing", "team_contract", "transaction", "rule"}
CONF = {"high": 3, "medium": 2, "low": 1}


def _ids(f: dict) -> list[str]:
    s = f.get("sources") or f.get("source") or []
    if isinstance(s, (str, int)):
        s = [s]
    return [str(x).strip().strip("[]") for x in s if str(x).strip()]


def check_findings(found, batch: list[dict], gaps: dict, guild_id) -> tuple[list[dict], int]:
    """Keep findings that cite a message from this batch; attach sources built from the real messages."""
    by_id = {str(x["m"].id): x for x in batch}
    known = {_norm(t): t for t in gaps["known_tags"]}
    ok, dropped = [], 0
    for f in found or []:
        if not isinstance(f, dict) or f.get("kind") not in KINDS:
            dropped += 1
            continue
        ids = [i for i in _ids(f) if i in by_id]
        if not ids:
            dropped += 1
            continue
        srcs = []
        for i in dict.fromkeys(ids):
            x = by_id[i]
            srcs.append({"channel": x["ch"].name, "channel_id": str(x["ch"].id), "message_id": i,
                         "date": fmt_et(x["m"].created_at), "at": x["m"].created_at.isoformat(),
                         "author": x["who"], "link": jump(guild_id, x["ch"].id, i), "text": x["text"][:300]})
        conf = str(f.get("confidence", "low")).lower()
        item = {k: f.get(k) for k in ("kind", "name", "gamertag", "player", "team", "signed_by", "when", "terms",
                                      "type", "players", "details", "topic", "ruling", "by", "quote")
                if f.get(k) not in (None, "", [])}
        item["confidence"] = conf if conf in CONF else "low"
        item["sources"] = srcs
        notes = []
        if item["kind"] == "gamertag":
            names = {_norm(r["name"]): r["name"] for r in gaps["null_gamertags"]}
            key = _norm(item.get("name"))
            match = names.get(key) or next((v for k, v in names.items() if key and (key in k or k in key)), None)
            if not match or not item.get("gamertag"):
                dropped += 1
                continue
            item["name"] = match
            if _norm(item["gamertag"]) in known:
                item["gamertag"] = known[_norm(item["gamertag"])]
            else:
                notes.append("gamertag isn't one the league data knows; check the spelling")
                if item["confidence"] == "high":
                    item["confidence"] = "medium"
        if item["kind"] == "rule" and item.get("topic") not in RULE_QUESTIONS:
            dropped += 1
            continue
        if notes:
            item["notes"] = notes
        ok.append(item)
    return ok, dropped


def _subject(f: dict) -> tuple:
    k = f["kind"]
    if k == "gamertag":
        return (k, _norm(f.get("name")))
    if k == "signing":
        return (k, _norm(f.get("player")))
    if k == "team_contract":
        return (k, _norm(f.get("team")), _norm(f.get("player")))
    if k == "rule":
        return (k, f.get("topic"))
    return (k, _norm(f.get("team")), tuple(sorted(_norm(p) for p in f.get("players") or [])), str(f.get("type", "")).lower())


def _answer(f: dict) -> str:
    k = f["kind"]
    if k == "gamertag":
        return _norm(f.get("gamertag"))
    if k == "signing":
        return _norm(f.get("team")) + "|" + _norm(f.get("terms"))
    if k == "team_contract":
        return _norm(f.get("terms"))
    if k == "rule":
        return _norm(f.get("ruling"))
    return _norm(f.get("details")) + "|" + _norm(f.get("terms"))


def _logged(f: dict, gaps: dict) -> bool:
    """A transaction finding that matches an entry already in the site's log."""
    if f["kind"] != "transaction":
        return False
    al = {_norm(k): _norm(v) for k, v in gaps["aliases"].items()}
    players = {_norm(p) for p in f.get("players") or []}
    players |= {al.get(p, p) for p in players}
    if not players:
        return False
    for t in gaps["tx_logged"]:
        who = {_norm(w) for w in t["who"]}
        who |= {al.get(w, w) for w in who}
        same_team = not f.get("team") or _norm(f.get("team")) == _norm(t["team"]) or "trade" in str(f.get("type", "")).lower()
        if players & who and same_team:
            return True
    return False


def merge(findings: list[dict], gaps: dict) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for f in findings:
        if f["kind"] == "transaction":
            lt = gaps["last_tx"]
            newest = max(s["at"] for s in f["sources"])
            if lt and dt.datetime.fromisoformat(newest) <= dt.datetime.fromisoformat(lt["when"]):
                f["before_last_logged"] = True
            if _logged(f, gaps):
                f["already_logged"] = True
        groups.setdefault(_subject(f), []).append(f)
    out = []
    for key, items in groups.items():
        byans: dict[str, dict] = {}
        for f in items:  # the same answer from several messages becomes one finding with all sources
            a = _answer(f)
            if a in byans:
                have = byans[a]
                seen = {s["message_id"] for s in have["sources"]}
                have["sources"] += [s for s in f["sources"] if s["message_id"] not in seen]
                if CONF[f["confidence"]] > CONF[have["confidence"]]:
                    have["confidence"] = f["confidence"]
            else:
                byans[a] = dict(f, sources=list(f["sources"]))
        merged = list(byans.values())
        conflict = len(merged) > 1 and key[0] != "transaction"
        for f in merged:
            f["sources"].sort(key=lambda s: s["at"])
            if conflict:
                f["conflict"] = True
        out += merged
    return out


# ---------------------------------------------------------------- report

def _src_md(f: dict) -> str:
    return "; ".join(f"[#{s['channel']} · {s['date']} · {s['author']}]({s['link']})" for s in f["sources"])


def _flag(f: dict) -> str:
    bits = [f["confidence"]]
    if f.get("conflict"):
        bits.append("CONFLICT")
    bits += f.get("notes") or []
    return ", ".join(bits)


def _q(f: dict) -> str:
    q = str(f.get("quote") or "").replace("\n", " ").strip()
    return f' "{q[:200]}"' if q else ""


def _team_key(t) -> str:
    return _norm(t).replace("team", "", 1) if _norm(t).startswith("team") else _norm(t)


def build_report(gaps: dict, found: list[dict], scan_info: dict, ex, cands: int, dropped: int,
                 today: dt.date) -> tuple[str, str, dict]:
    by = lambda k: [f for f in found if f["kind"] == k]
    md = [f"# /find-missing report · {today.isoformat()}", "",
          "Report only. Nothing was written to the site. Check each finding against its source link before using it.", ""]
    js: dict = {"generated": dt.datetime.now(TZ).isoformat(), "report_only": True, "season": gaps["season"], "gaps": {}}

    md += ["## 1. Contract rows with no gamertag", ""]
    g1 = []
    for r in gaps["null_gamertags"]:
        fs = [f for f in by("gamertag") if f.get("name") == r["name"]]
        md.append(f"### {r['name']} ({r['team']}, {r['deal']})")
        if r["note"]:
            md.append(f"Site note: {r['note']}")
        if not fs:
            md.append("- **Not found** in the scanned messages.")
        for f in fs:
            md.append(f"- **{f['gamertag']}** ({_flag(f)}){_q(f)}  \n  Source: {_src_md(f)}")
        md.append("")
        g1.append({**r, "findings": fs, "status": "found" if fs else "not found"})
    js["gaps"]["null_gamertags"] = g1

    md += [f"## 2. Played in Season {gaps.get('season', '3')} but not on any roster", ""]
    g2 = []
    for u in gaps["unrostered"]:
        tag = _norm(u["player"])
        fs = [f for f in found if f["kind"] in ("signing", "transaction") and
              tag in ({_norm(f.get("player"))} | {_norm(p) for p in f.get("players") or []})]
        md.append(f"### {u['player']} ({u['games']} game{'s' if u['games'] != 1 else ''} for {', '.join(u['played_for'])})")
        if not fs:
            md.append("- **Not found**: no signing or move for this player in the scanned messages.")
        for f in fs:
            bits = []
            if f.get("type"):
                bits.append(str(f["type"]))
            bits.append(f"team {f.get('team', '?')}")
            if f.get("signed_by"):
                bits.append(f"by {f['signed_by']}")
            if f.get("when"):
                bits.append(f"when: {f['when']}")
            if f.get("terms"):
                bits.append(f"terms: {f['terms']}")
            if f.get("details"):
                bits.append(str(f["details"]))
            md.append(f"- {'; '.join(bits)} ({_flag(f)}){_q(f)}  \n  Source: {_src_md(f)}")
        md.append("")
        g2.append({**u, "findings": fs, "status": "found" if fs else "not found"})
    js["gaps"]["unrostered"] = g2

    md += ["## 3. Teams whose contracts were never posted", ""]
    g3 = []
    for t in gaps["no_contracts"]:
        fs = [f for f in by("team_contract") if _team_key(f.get("team")) == _team_key(t["team"])]
        others = [f for f in by("transaction") if _team_key(f.get("team")) == _team_key(t["team"])]
        md.append(f"### {t['team']} (roster: {', '.join(t['players']) or '?'}; site note: {t['note']})")
        if not fs and not others:
            md.append("- **Not found** in the scanned messages.")
        for f in fs:
            md.append(f"- {f.get('player', '?')}: {f.get('terms', 'terms not stated')} ({_flag(f)}){_q(f)}  \n  Source: {_src_md(f)}")
        for f in others:
            md.append(f"- move: {f.get('type', '')} {', '.join(f.get('players') or [])} {f.get('details', '')}"
                      f"{(' · terms: ' + f['terms']) if f.get('terms') else ''} ({_flag(f)})  \n  Source: {_src_md(f)}")
        md.append("")
        g3.append({**t, "findings": fs, "moves": others, "status": "found" if (fs or others) else "not found"})
    js["gaps"]["no_contracts"] = g3

    lt = gaps["last_tx"]
    md += ["## 4. Transactions after the last logged one" + (f" ({lt['label']} ET: {lt['what']})" if lt else ""), ""]
    tx = by("transaction")
    new = sorted([f for f in tx if not f.get("before_last_logged") and not f.get("already_logged")],
                 key=lambda f: f["sources"][0]["at"])
    old = [f for f in tx if f.get("before_last_logged") or f.get("already_logged")]
    if not new:
        md.append("- **Not found**: no new moves in the scanned messages.")
    for f in new:
        md.append(f"- {f['sources'][0]['date']}: **{f.get('type', 'move')}** · {f.get('team', '?')} · "
                  f"{', '.join(f.get('players') or [])} · {f.get('details', '')}"
                  f"{(' · terms: ' + f['terms']) if f.get('terms') else ''} ({_flag(f)}){_q(f)}  \n  Source: {_src_md(f)}")
    if old:
        md += ["", "Already logged or posted before the last logged transaction (for reference):", ""]
        for f in old:
            md.append(f"- {f['sources'][0]['date']}: {f.get('type', 'move')} · {f.get('team', '?')} · "
                      f"{', '.join(f.get('players') or [])}{' · already in the log' if f.get('already_logged') else ''}")
    md.append("")
    js["gaps"]["new_transactions"] = {"last_logged": lt, "new": new, "already_logged_or_older": old}

    md += ["## 5. Rule calls", ""]
    g5 = {}
    for topic, q in RULE_QUESTIONS.items():
        fs = [f for f in by("rule") if f.get("topic") == topic]
        md.append(f"### {q}")
        if not fs:
            md.append("- **Not found** in the scanned messages.")
        for f in fs:
            md.append(f"- {f.get('ruling', '')}{(' (said by ' + f['by'] + ')') if f.get('by') else ''} ({_flag(f)}){_q(f)}  \n  Source: {_src_md(f)}")
        md.append("")
        g5[topic] = {"question": q, "findings": fs, "status": "found" if fs else "not found"}
    js["gaps"]["rules"] = g5

    md += ["## Scan details", "", f"- Window: back to {fmt_et(scan_info['cutoff'])} ({days_back()} days)"]
    for name, pc in scan_info["per_channel"].items():
        md.append(f"- #{name}: {pc['messages']} messages" + (f", oldest {fmt_et(pc['oldest'])}" if pc["oldest"] else ""))
    md.append(f"- Messages scanned: {len(scan_info['messages'])}; candidates sent to the model: {cands}")
    md.append(f"- Model: {ex.cfg.name} {ex.cfg.model}; calls: {ex.calls}; tokens in/out: {ex.in_tokens}/{ex.out_tokens}")
    if dropped:
        md.append(f"- Dropped {dropped} model finding(s) that cited no scanned message or didn't match a gap.")
    if scan_info["incomplete"]:
        md.append("- Scan cap hit before reaching the start of the window in: " + ", ".join("#" + c for c in scan_info["incomplete"]))
    for p in dict.fromkeys(scan_info["problems"]):
        md.append(f"- {p}")
    for e in dict.fromkeys(ex.errors):
        md.append(f"- Model problem: {e}")
    md.append("- Only a limited number of screenshots are read; details that exist only in an unread image can be missed.")
    js["scan"] = {"cutoff": scan_info["cutoff"].isoformat(), "messages": len(scan_info["messages"]), "candidates": cands,
                  "channels": {k: v["messages"] for k, v in scan_info["per_channel"].items()},
                  "incomplete": scan_info["incomplete"], "problems": list(dict.fromkeys(scan_info["problems"])),
                  "model": f"{ex.cfg.provider} {ex.cfg.model}", "calls": ex.calls,
                  "input_tokens": ex.in_tokens, "output_tokens": ex.out_tokens, "dropped": dropped,
                  "errors": list(dict.fromkeys(ex.errors))}

    s = ["**/find-missing report** (report only, nothing was changed)"]
    s.append(f"**No gamertag on contract** ({len(g1)}): " + (", ".join(
        f"{x['name']} → " + (" / ".join(dict.fromkeys(f['gamertag'] for f in x['findings'])) or "not found")
        + (" (conflict)" if any(f.get("conflict") for f in x["findings"]) else "") for x in g1) or "none"))
    s.append(f"**Played but not on a roster** ({len(g2)}): info found for {sum(x['status'] == 'found' for x in g2)}. " + ", ".join(
        x["player"] + ("" if x["status"] == "found" else " (not found)") for x in g2))
    s.append(f"**Contracts never posted** ({len(g3)}): " + (", ".join(f"{x['team']}: {x['status']}" for x in g3) or "none"))
    s.append(f"**Moves after the last logged one**" + (f" ({lt['label']})" if lt else "") + f": {len(new)} found")
    s.append("**Rule calls**: " + "; ".join(f"{k.replace('_', ' ')}: {v['status']}" for k, v in g5.items()))
    conflicts = sum(1 for f in found if f.get("conflict"))
    s.append(f"Findings marked as conflicts: {conflicts}. Scanned {len(scan_info['messages'])} messages, {ex.calls} model call(s).")
    s.append("Full report and JSON attached. Check every item against its source link.")
    summary = "\n".join(s)
    if len(summary) > 1950:
        summary = summary[:1900] + "…\nFull report attached."
    return summary, "\n".join(md) + "\n", js


# ---------------------------------------------------------------- run

_RUNNING = False


def running() -> bool:
    return _RUNNING


async def run_sweep(ctx, me, league, lab=None, extractor=None, now: dt.datetime | None = None) -> dict:
    """Run the whole sweep. Returns {summary, markdown, json, filename}."""
    global _RUNNING
    if _RUNNING:
        raise RuntimeError("a /find-missing sweep is already running")
    _RUNNING = True
    try:
        now = now or dt.datetime.now(TZ)
        lab = lab or (lambda u: getattr(u, "display_name", "?"))
        league.maybe_refresh()
        gaps = compute_gaps(league.raw, now)
        scanned = await scan(ctx, now)
        guild_id = getattr(getattr(ctx, "guild", None), "id", "@me")
        cands = prefilter(scanned, gaps, me, lab)
        if len(cands) > MAX_CANDIDATES:  # keep gap-name matches and league channels first
            cands.sort(key=lambda x: (0 if "gap name" in x["why"] else 1 if x["prio"] else 2))
            cands = sorted(cands[:MAX_CANDIDATES], key=lambda x: (x["m"].created_at, x["m"].id))
            scanned["problems"].append(f"more than {MAX_CANDIDATES} candidate messages; only the most relevant were read by the model")
        ex = extractor or Extractor()
        batches = make_batches(cands)
        if len(batches) > MAX_BATCHES:
            scanned["problems"].append(f"{len(batches)} batches needed; only the first {MAX_BATCHES} were sent to the model")
            batches = batches[:MAX_BATCHES]
        findings: list[dict] = []
        dropped = 0
        images_used = 0
        log.info("find-missing: %d messages scanned, %d candidates, %d batches", len(scanned["messages"]), len(cands), len(batches))
        for batch, lines in batches:
            imgs, ids = [], []
            for x in batch:
                for a in x["images"]:
                    if images_used < MAX_IMAGES:
                        imgs.append(a)
                        ids.append(str(x["m"].id))
                        images_used += 1
            res = await ex.ask(batch_prompt(gaps, lines, ids), imgs)
            if not isinstance(res, dict):
                continue
            ok, d = check_findings(res.get("findings"), batch, gaps, guild_id)
            findings += ok
            dropped += d
        log.info("find-missing: %d model calls, %d in / %d out tokens, %d findings, %d dropped",
                 ex.calls, ex.in_tokens, ex.out_tokens, len(findings), dropped)
        merged = merge(findings, gaps)
        summary, md, js = build_report(gaps, merged, scanned, ex, len(cands), dropped, now.astimezone(TZ).date())
        return {"summary": summary, "markdown": md, "json": js,
                "filename": f"find-missing-{now.astimezone(TZ).date().isoformat()}"}
    finally:
        _RUNNING = False


def setup(tree, league, guild, asker) -> None:
    from discord import app_commands  # noqa: F401

    @tree.command(name="find-missing",
                  description="Admin only: one-time sweep of Discord for missing roster and contract data (report only)",
                  guild=guild)
    async def find_missing(inter: discord.Interaction):
        if not is_admin(inter.user):
            await inter.response.send_message("Only league admins can run /find-missing.", ephemeral=True)
            return
        if running():
            await inter.response.send_message("A /find-missing sweep is already running. Wait for it to finish.", ephemeral=True)
            return
        if not llm.claude_config().enabled:
            await inter.response.send_message("The AI that reads the messages is off right now, so there's nothing to run.", ephemeral=True)
            return
        if inter.guild is None:
            await inter.response.send_message("Run this in the league server.", ephemeral=True)
            return
        await inter.response.defer(thinking=True)
        ctx = type("Ctx", (), {})()
        ctx.channel, ctx.guild, ctx.author = inter.channel, inter.guild, inter.user
        agent = getattr(asker, "agent", None)
        me = getattr(getattr(inter, "client", None), "user", None)
        lab = None
        ids = getattr(agent, "ids", None)
        if ids is not None and callable(getattr(ids, "label", None)):
            lab = ids.label
        try:
            res = await run_sweep(ctx, me, league, lab)
        except Exception:
            log.exception("find-missing failed")
            await inter.followup.send("/find-missing failed. The error is in the bot logs. Nothing was changed.")
            return
        files = [discord.File(io.BytesIO(res["markdown"].encode("utf-8")), filename=res["filename"] + ".md"),
                 discord.File(io.BytesIO(json.dumps(res["json"], indent=1, ensure_ascii=False, default=str).encode("utf-8")),
                              filename=res["filename"] + ".json")]
        await inter.followup.send(res["summary"], files=files, allowed_mentions=discord.AllowedMentions.none())
