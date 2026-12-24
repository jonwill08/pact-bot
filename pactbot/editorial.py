"""Generate, ground, store, and publish Pact Network columns. Failures never raise into the bot loop."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import uuid
from pathlib import Path

import httpx
from psycopg.types.json import Jsonb

from . import journalists, llm
from .editorial_facts import (
    LEDGER,
    article_problems,
    flatten_allowed,
    interview_quote,
    prompt_for,
    season4_offseason_packets,
    style_problems,
    validate_article,
    without_quotes,
)
from .event_columns import event_facts
from .journalists import desks_for_event, journalist
from .postgres_state import PostgresState

log = logging.getLogger("pactbot.editorial")

SAMPLE_PATH = Path(__file__).resolve().parent / "data" / "editorial_samples.json"
SOURCE_PATH = Path(__file__).resolve().parent / "data" / "season4_editorial_source.json"


def load_s4_source() -> dict:
    if not SOURCE_PATH.is_file():
        return {"TX": [], "CONTRACTS4": [], "FREE_AGENTS": []}
    return json.loads(SOURCE_PATH.read_text())

DEFAULT_DESKS = {"algorithm-repeat": "historian", "ivflight-trade": "insider", "remaining-free-agents": "insider", "roster-construction": "analyst", "most-to-prove": "hater", "fraud-watch": "hater", "gm-rankings": "analyst"}
_GENERATION_LOCK = asyncio.Lock()
_EVENT_LOCK = asyncio.Lock()

SETTINGS_AUTO_GENERATE = "auto_generate"
SETTINGS_AUTO_PUBLISH = "auto_publish"


async def current_offseason_facts(angle: str) -> dict:
    from psycopg.rows import dict_row
    from .league_moves_db import database_moves_enabled, league_database_url, load_sheet_conn
    url = os.environ.get("LEAGUE_DATA_URL", "").strip()
    if not url or not database_moves_enabled():
        raise ValueError("Live league feed is unavailable")
    async with httpx.AsyncClient(timeout=10, follow_redirects=True) as http:
        response = await http.get(url, headers={"Cache-Control": "no-cache"})
        response.raise_for_status()
        league = response.json()
    seasons = league.get("seasons") or {}
    if str(league.get("recording_season")) != "4" or not isinstance(seasons.get("4"), dict) or seasons["4"].get("games") or seasons["4"].get("status") != "not started":
        raise ValueError("These angles are only for the Season 4 offseason")
    s3 = seasons.get("3") or {}
    winners = {a["award"]: a.get("players") for a in s3.get("awards") or []}
    if s3.get("champion") != "Team Algorithm" or not all("JohnnyNoHands" in (winners.get(a) or []) for a in ("MVP", "Finals MVP")):
        raise ValueError("Season 3 championship facts could not be verified")
    db = PostgresState(league_database_url())
    async with db.connection() as conn:
        await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.row_factory = dict_row
        revision = await (await conn.execute("SELECT revision FROM public.league_snapshots WHERE season='s4'")).fetchone()
        sheet = await load_sheet_conn(conn, "s4")
        ids = await (await conn.execute("SELECT public_id FROM pact_private.moves WHERE season='s4' AND applied ORDER BY public_id")).fetchall()
    if not revision or not sheet or len(sheet["CONTRACTS4"]) != 8 or len(ids) != len(sheet["TX"]):
        raise ValueError("Published Season 4 sheet is unavailable")
    moves = [dict(tx, id=row["public_id"]) for tx, row in zip(sheet["TX"], ids)]
    packets = season4_offseason_packets(moves, sheet["CONTRACTS4"], sheet["FREE_AGENTS"],
                                        captains=sheet["CAPT3"], revision=revision["revision"], season3=s3)
    facts = next((p for p in packets if p["angle"] == angle), None)
    if not facts:
        raise ValueError("No verified facts for that angle")
    return facts


async def facts_for_angle(angle: str) -> dict:
    if angle == "fraud-watch":
        from .data import League
        from .rankings import fraud_items
        from .editorial_facts import fact_hash
        league = League(url=os.environ.get("LEAGUE_DATA_URL") or None)
        league.load()
        col = fraud_items(league)
        if not col.get("ready"):
            raise ValueError(col.get("reason") or "Fraud Watch needs logged games.")
        # The site publishes the full board (players too). Use it when it covers the same games.
        logged = sum(not g.get("playoff") for g in league.games(col["season"]))
        published = (((league.raw.get("graphics_data") or {}).get(col["season"]) or {}).get("boards") or {}).get("fraud") or {}
        if published.get("ready") and published.get("games") == logged and published.get("rows"):
            # Rows read "Name: Name averages ... · next fact". Drop the label and the separators.
            col["items"] = [str(r).split(": ", 1)[-1].replace(" · ", " ") for r in published["rows"]]
            subjects = {str(r).split(": ", 1)[0] for r in published["rows"]}
        else:
            subjects = set()
        names = sorted(subjects & {p.get("player") for p in league.season(col["season"]).get("players", [])})
        facts = {
            "angle": "fraud-watch",
            "kind": "column",
            "season": f"s{col['season']}" if str(col["season"]).isdigit() else col["season"],
            "sample_size": col["sample_size"],
            "disclaimer": col["reason"],
            "items": col["items"],
            "related_players": names,
            "related_teams": col.get("related_teams", []),
            "event_ids": [f"fraud-watch:s{col['season']}"],
            "unknown": ["Fraud Watch is opinion from logged stats. It is not an official rating or badge."],
        }
        facts["hash"] = fact_hash({k: facts[k] for k in facts if k != "hash"})
        return facts
    if angle == "gm-rankings":
        from .data import League
        from .front_office import build_board, editorial_facts
        from .editorial_facts import fact_hash
        league = League(url=os.environ.get("LEAGUE_DATA_URL") or None)
        league.load()
        board = build_board(league, None)
        facts = editorial_facts(board)
        facts["hash"] = fact_hash({k: facts[k] for k in facts if k != "hash"})
        return facts
    return await current_offseason_facts(angle)


def auto_generate_enabled(env=None) -> bool:
    env = os.environ if env is None else env
    return (env.get("EDITORIAL_AUTO_GENERATE") or "0").strip() == "1"


def auto_publish_enabled(env=None) -> bool:
    env = os.environ if env is None else env
    return (env.get("EDITORIAL_AUTO_PUBLISH") or "0").strip() == "1"


def max_per_event(env=None) -> int:
    env = os.environ if env is None else env
    try:
        return max(1, min(int(env.get("EDITORIAL_MAX_PER_EVENT") or "3"), 5))
    except ValueError:
        return 3


def max_per_day(env=None) -> int:
    env = os.environ if env is None else env
    try:
        return max(1, min(int(env.get("EDITORIAL_MAX_PER_DAY") or "8"), 24))
    except ValueError:
        return 8


def max_automatic_per_day(env=None) -> int:
    """Kept under the daily limit so a busy game night leaves room for interviews and columns an admin asks for."""
    env = os.environ if env is None else env
    try:
        limit = int(env.get("EDITORIAL_MAX_AUTO_PER_DAY") or "4")
    except ValueError:
        limit = 4
    return max(1, min(limit, max_per_day(env)))


def slugify(parts: list[str]) -> str:
    raw = "-".join(re.sub(r"[^a-z0-9]+", "-", (p or "").lower()).strip("-") for p in parts)
    raw = re.sub(r"-{2,}", "-", raw).strip("-")
    return (raw or "column")[:80].strip("-")


def parse_model_json(text: str) -> dict | None:
    if not text:
        return None
    blob = text.strip()
    if blob.startswith("```"):
        blob = re.sub(r"^```(?:json)?\s*", "", blob)
        blob = re.sub(r"\s*```$", "", blob)
    try:
        data = json.loads(blob)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", blob, re.S)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
    if not isinstance(data, dict):
        return None
    paras = data.get("paragraphs") or data.get("blocks") or []
    clean = []
    for p in paras:
        if isinstance(p, str) and p.strip():
            clean.append({"kind": "fact", "text": p.strip()})
        elif isinstance(p, dict) and str(p.get("text") or "").strip():
            kind = "opinion" if str(p.get("kind") or "").lower() == "opinion" else "fact"
            clean.append({"kind": kind, "text": str(p["text"]).strip()})
    data["paragraphs"] = clean
    data["headline"] = str(data.get("headline") or "").strip()
    data["dek"] = str(data.get("dek") or data.get("summary") or "").strip()
    return data


def top_lines(box: list[dict]) -> str:
    """The best lines on each side, exactly as logged."""
    out = []
    for team in dict.fromkeys(p.get("team") for p in box):
        best = sorted((p for p in box if p.get("team") == team and p.get("note") != "Graded out"),
                      key=lambda p: -(p.get("game_score") or 0))[:3]
        if best:
            out.append(f"{team}: " + "; ".join(f"{p['gamertag']} {p['pts']} pts, {p['reb']} reb, {p['ast']} ast"
                                               for p in best) + ".")
    return " ".join(out)


def fallback_article(desk: str, facts: dict) -> dict:
    """Deterministic narration used when the provider is down. Still grounded in FACTS."""
    j = journalist(desk)
    sample = facts.get("sample_size") or ""
    if facts.get("angle") == "ivflight-trade":
        move = facts.get("move") or {}
        who = ", ".join(move.get("who") or [])
        headline = "Revisiting the IvFlight trade."
        dek = "From the posted transaction log."
        paras = [
            {"kind": "fact", "text": f"On {move.get('date')}, {move.get('team')} logged a {move.get('type')} involving {who}."},
            {"kind": "fact", "text": str(move.get("note") or "")},
            {"kind": "fact", "text": facts.get("ivflight_terms") or ""},
            {"kind": "fact", "text": sample},
        ]
    elif facts.get("angle") == "algorithm-repeat":
        headline = "Team Algorithm returns as Season 3 champion."
        dek = "JohnnyNoHands won Season 3 MVP and Finals MVP. Season 4 has no logged games."
        paras = [
            {"kind": "fact", "text": "Team Algorithm won Season 3. JohnnyNoHands is listed as Season 3 MVP and Finals MVP."},
            {"kind": "fact", "text": f"The Season 4 Algorithm sheet posts {facts.get('season4_used')} of {facts.get('season4_cap')} tokens and {facts.get('season4_roster_size')} players."},
            {"kind": "fact", "text": facts.get("roster_rule") or ""},
            {"kind": "fact", "text": sample},
        ]
    elif facts.get("angle") == "remaining-free-agents":
        tags = [r.get("gamertag") for r in facts.get("free_agents") or []]
        headline = f"{facts.get('count')} players remain on the free-agent list."
        dek = "Posted Discord free-agent role snapshot. No team interest is recorded here."
        paras = [
            {"kind": "fact", "text": "Verified gamertags on the list: " + (", ".join(t for t in tags if t) or "none") + "."},
            {"kind": "fact", "text": sample},
            {"kind": "fact", "text": "This list does not establish interest from any team."},
        ]
    elif facts.get("angle") == "roster-construction":
        bits = [f"{t['team']} {t['used']}/{t['cap']} tokens, {t['roster_size']} players" for t in facts.get("teams") or []]
        headline = "Season 4 sheets show how each roster is built."
        dek = f"Posted token totals: {facts.get('token_total_used')} used of {facts.get('token_total_cap')}."
        paras = [
            {"kind": "fact", "text": "; ".join(bits) + "."},
            {"kind": "fact", "text": facts.get("roster_rule") or ""},
            {"kind": "fact", "text": sample},
        ]
    elif facts.get("angle") == "fraud-watch":
        items = facts.get("items") or []
        headline = "Fraud Watch is open. Nobody gets a trophy for this."
        dek = facts.get("disclaimer") or "Opinion from logged stats. Not an official rating."
        paras = [{"kind": "fact", "text": str(x)} for x in items] or [{"kind": "fact", "text": "No Fraud Watch item cleared the sample this time."}]
        paras.append({"kind": "opinion", "text": "That is basketball trash talk from the ledger, not a badge."})
        paras.append({"kind": "fact", "text": sample})
    elif facts.get("angle") == "most-to-prove":
        names = [p["gamertag"] for p in facts.get("players") or []]
        headline = "The Season 4 names with the most to prove."
        dek = ("What they did in Season 3, and the deals they carry into Season 4." if facts.get("season3")
               else "Opinion from posted contracts and Season 3 awards. Season 4 has 0 games.")
        paras = [{"kind": "fact", "text": f"{p['facts']} {p.get('sample') or ''}".strip()} for p in facts.get("players") or []]
        paras.append({"kind": "opinion", "text": "Those are the ledger items. What they mean on the floor is still unplayed: " + ", ".join(names) + "."})
        paras.append({"kind": "fact", "text": sample})
    elif facts.get("kind") == "interview":
        headline = f"{facts['player']} takes questions from {j['name']}."
        if (facts.get("background") or {}).get("about") == "team":
            headline = f"{facts['player']} talks {facts['background']['team']} with {j['name']}."
        dek = f"{j['name']} asked. {facts['player']} answered in the league Discord."
        paras = []
        for qa in facts["interview"]:
            if not qa.get("question"):
                continue
            paras.append({"kind": "fact", "text": f"{j['name']}: {qa['question']}"})
            paras.append({"kind": "fact", "text": f"{facts['player']}: {interview_quote(qa['answer'])}"})
        paras.append({"kind": "fact", "text": sample})
    elif facts.get("kind") == "game":
        g = facts.get("game") or {}
        headline = g.get("recap") or f"{' vs '.join(g.get('teams') or [])} {g.get('score')}"
        dek = (g.get("label") or " vs ".join(g.get("teams") or []) or "Logged game") + (f" · {g['date']}" if g.get("date") else "")
        paras = [
            {"kind": "fact", "text": headline},
            {"kind": "fact", "text": top_lines(facts.get("box") or [])},
            {"kind": "fact", "text": sample},
        ]
    else:
        rows = facts.get("moves") or []
        first = rows[0] if rows else {}
        note = re.split(r"(?<=[.!?])\s", str(first.get("note") or "").strip())[0]
        headline = note if 0 < len(note) <= 160 else (
            f"{first.get('team')}: {first.get('type')} {', '.join(first.get('who') or [])}" if first else "Posted league development.")
        dek = "From the posted transaction log."
        line = "; ".join(
            f"{m.get('date')} {m.get('team')} {m.get('type')} {', '.join(m.get('who') or [])}"
            for m in rows
        ) or sample
        paras = [{"kind": "fact", "text": line}] + [{"kind": "fact", "text": str(m["note"])} for m in rows if m.get("note")] + [{"kind": "fact", "text": sample}]
    paras = [p for p in paras if str(p.get("text") or "").strip()]
    if j["desk"] == "hater" and facts.get("angle"):
        paras.insert(-1, {"kind": "opinion", "text": "That is the sheet. The basketball argument starts there, not in guesswork."})
        if facts.get("angle") == "ivflight-trade":
            headline = "The IvFlight trade is on the books."
        elif facts.get("angle") == "most-to-prove":
            headline = "These names have the most to answer for in Season 4."
        elif facts.get("angle") == "algorithm-repeat":
            headline = "Algorithm has the banner. Season 4 has not tipped."
    if j["desk"] == "reporter" and facts.get("angle") == "algorithm-repeat":
        headline = "Algorithm are the Season 3 champions."
    return {"headline": headline[:160], "dek": dek[:400], "paragraphs": paras}


# The model reasons before it writes, so a column can take several minutes.
# Interviews carry far more facts than the offseason angles and ran past 180 seconds at the default (high) effort.
WRITER_TIMEOUT = 600
WRITER_EFFORT = "medium"
ARTICLE_EFFORT = "low"   # short notes, and code catches the mistakes; medium spent over five minutes on one draft
NO_COMMENTARY = "The AI writer didn't return usable commentary. Nothing was saved, so you can try again."


BAD_ARTICLE = "The AI writer's article kept getting quotes or facts wrong. Nothing was saved, so you can try again."


async def narrate_article(desk: str, facts: dict, http: httpx.AsyncClient | None, cfg: llm.AIConfig) -> dict:
    """The journalist writes the whole article, about an interview or an approved game or move. Code checks every quote, number and claim, and sends it back up to twice.

    wrong: untrue or unquotable, so that part can't run. stiff: true but reads like a stat sheet, so it's only worth another try."""
    system, user = prompt_for(desk, facts)
    ask, best = user, None
    async with contextlib.AsyncExitStack() as stack:
        client = http or await stack.enter_async_context(httpx.AsyncClient(timeout=WRITER_TIMEOUT))
        for _ in range(3):
            try:
                draft = parse_model_json(await llm.complete_text(client, cfg, system, ask, effort=ARTICLE_EFFORT, job="column"))
            except Exception:
                log.exception("article failed")
                break
            if not draft or not draft["paragraphs"]:
                continue
            parts = {"headline": draft["headline"], "dek": draft["dek"],
                     **{i: p["text"] for i, p in enumerate(draft["paragraphs"][:10], 1)}}
            parts = {k: re.sub(r"\s+", " ", re.sub("[“”]", '"', v)).strip() for k, v in parts.items()}
            wrong = {k: article_problems(v, facts, desk) for k, v in parts.items()}
            wrong = {k: v for k, v in wrong.items() if v}
            for k, most in (("headline", 120), ("dek", 400)):
                if not 0 < len(parts[k]) <= most:
                    wrong[k] = ["missing or too long"]
            quotes = sum(v.count('"') // 2 for k, v in parts.items() if isinstance(k, int) and k not in wrong)
            stiff = {k: style_problems(v, facts, 1 if isinstance(k, str) else 3) for k, v in parts.items()}
            for k in [k for k, v in parts.items() if LEDGER.search(without_quotes(v, facts))][1:]:
                stiff[k] = [*stiff[k], "the budget and roster size already came up, once is enough"]
            stiff = {k: v for k, v in stiff.items() if v}
            short_of_quotes = quotes < min(2, len(facts["interview"]))
            score = (len(wrong) + short_of_quotes, len(stiff))
            if best is None or score < best[0]:
                best = score, parts, wrong, quotes
            if score == (0, 0):
                break
            log.info("article sent back: %s", {**stiff, **wrong} or "too few quotes")
            notes = [f"- {k if isinstance(k, str) else f'paragraph {k}'}: {'; '.join([*wrong.get(k, []), *stiff.get(k, [])])}" for k in parts if k in wrong or k in stiff]
            if short_of_quotes:
                notes.append("- Use at least two of the player's quotes.")
            ask = (user + "\n\nYOUR LAST DRAFT\n" + json.dumps({"headline": parts["headline"], "dek": parts["dek"], "paragraphs": [v for k, v in parts.items() if isinstance(k, int)]}, ensure_ascii=False)
                   + "\n\nFIX THESE AND RETURN THE WHOLE ARTICLE AGAIN\n" + "\n".join(notes))
    if best is None:
        raise ValueError(NO_COMMENTARY)
    _, parts, wrong, quotes = best
    good = [v for k, v in parts.items() if isinstance(k, int) and k not in wrong]
    # Losing a paragraph is fine. Losing the lead or most of the story isn't.
    if 1 in wrong or len(good) < 3 or quotes < min(2, len(facts["interview"])):
        log.warning("article dropped: %s", wrong)
        raise ValueError(BAD_ARTICLE)
    plain = facts.get("plain") or fallback_article(desk, facts)
    article = {"headline": plain["headline"] if "headline" in wrong else parts["headline"], "dek": plain["dek"] if "dek" in wrong else parts["dek"],
               "paragraphs": [{"kind": "fact", "text": t} for t in [*good, facts["sample_size"]]]}
    errors = validate_article(article, facts, desk)
    if errors:
        log.warning("article dropped: %s", errors)
        raise ValueError(BAD_ARTICLE)
    return {**article, "desk": desk, "journalist_id": journalist(desk)["id"]}


async def narrate(desk: str, facts: dict, http: httpx.AsyncClient | None = None, cfg: llm.AIConfig | None = None,
                  require_ai: bool = False) -> dict:
    """require_ai: raise instead of returning a facts-only column when the AI writer is on but gave nothing usable."""
    cfg = cfg or llm.claude_config()
    draft = None
    if cfg.enabled and (facts.get("kind") == "interview" or facts.get("notes")):
        return await narrate_article(desk, facts, http, cfg)
    if cfg.enabled:
        system, user = prompt_for(desk, facts)
        own = http is None
        client = http
        try:
            client = client or httpx.AsyncClient(timeout=WRITER_TIMEOUT)
            raw = await llm.complete_text(client, cfg, system, user, effort=WRITER_EFFORT, job="column")
            draft = parse_model_json(raw)
        except Exception:
            log.exception("editorial complete failed")
            draft = None
        finally:
            if own and client is not None:
                await client.aclose()
    verified = fallback_article(desk, facts)
    draft_paragraphs = len(draft["paragraphs"]) if draft else 0
    if draft:
        # Keep the verified claims and title exactly as computed. The model may add
        # interpretation, never substitute a factual paragraph or quote.
        _, tags = flatten_allowed(facts)
        seasons = {str(facts.get("season") or "").removeprefix("s"),
                   *re.findall(r"\bseason (\d+)\b", json.dumps(facts), flags=re.I)}
        def safe_opinion(text):
            # Do not let commentary smuggle new statistical claims. Gamertags
            # containing digits are still allowed; all opinions require review.
            for tag in sorted(tags, key=len, reverse=True):
                text = re.sub(re.escape(tag), "", text, flags=re.I)
            # Naming a season that FACTS names is not a statistical claim.
            text = re.sub(r"\bseason (\d+)\b", lambda m: "" if m[1] in seasons else m[0], text, flags=re.I)
            return not re.search(r'\d|["“”]', text)
        # Check each paragraph alone, so one bad line doesn't cost the whole column.
        opinions = [{"kind": "opinion", "text": p["text"]} for p in draft["paragraphs"]
                    if p["kind"] == "opinion" and safe_opinion(p["text"])
                    and not validate_article({**verified, "paragraphs": verified["paragraphs"] + [p]}, facts, desk)][:5]
        # The stock opinion lines only stand in for a missing writer.
        kept = [p for p in verified["paragraphs"] if p["kind"] == "fact"] if opinions else verified["paragraphs"]
        draft = {**verified, "paragraphs": kept + opinions}
    else:
        opinions = []
        draft = verified
    if draft_paragraphs and not opinions:
        log.warning("editorial: none of the %d paragraphs the writer sent were usable (%s)", draft_paragraphs, desk)
    if require_ai and cfg.enabled and not opinions:
        raise ValueError(NO_COMMENTARY)
    errors = validate_article(draft, facts, desk)
    if errors:
        log.warning("editorial grounding failed (%s): %s", desk, errors)
        retry = fallback_article(desk, facts)
        retry_errors = validate_article(retry, facts, desk)
        if retry_errors:
            raise ValueError("grounding failed: " + "; ".join(retry_errors))
        draft = retry
        draft["grounding_repaired"] = True
    draft["desk"] = desk
    draft["journalist_id"] = journalist(desk)["id"]
    return draft


def article_row(desk: str, facts: dict, draft: dict, status: str = "review") -> dict:
    j = journalist(desk)
    season = facts.get("season") or "s4"
    slug = slugify(["ed", season, j["id"], facts.get("angle") or facts.get("kind"), facts.get("hash", "")[:10]])
    body = "\n\n".join(p["text"] for p in draft["paragraphs"])
    return {
        "article_id": str(uuid.uuid4()),
        "slug": slug,
        "journalist_id": j["id"],
        "season": season,
        "desk": j["desk"],
        "headline": draft["headline"],
        "dek": draft["dek"],
        "body": body,
        "paragraphs": draft["paragraphs"],
        "related_players": facts.get("related_players") or [],
        "related_teams": facts.get("related_teams") or (facts.get("game") or {}).get("teams") or [],
        "related_games": [str(k) for k in [((facts.get("game") or {}).get("key"))] if k],
        "source_event_ids": facts.get("event_ids") or [],
        "league_revision": facts.get("league_revision"),
        "sample_size_note": facts.get("sample_size") or "",
        "category": {"insider": "transaction", "analyst": "record", "hater": "transaction", "historian": "record", "reporter": "game"}.get(j["desk"], "transaction"),
        "grounding": facts,
        "fact_hash": facts["hash"],
        "status": status,
        "auto_generated": True,
    }


class EditorialStore:
    def __init__(self, dsn: str | None = None):
        self.db = PostgresState(dsn if dsn is not None else os.environ.get("PACT_DATABASE_URL", ""))

    async def setting(self, key: str, default=None):
        try:
            async with self.db.connection() as conn:
                cur = await conn.execute(
                    "SELECT value FROM pact_private.editorial_settings WHERE key=%s", (key,))
                row = await cur.fetchone()
                return row[0] if row else default
        except Exception:
            log.exception("editorial setting read failed")
            return default

    async def count_today(self) -> int:
        """Columns drafted today, not counting interviews."""
        async with self.db.connection() as conn:
            cur = await conn.execute(
                "SELECT count(*) FROM pact_private.editorial_articles "
                "WHERE created_at >= date_trunc('day', now() AT TIME ZONE 'America/New_York') "
                "AT TIME ZONE 'America/New_York' "
                "AND coalesce(grounding->'event_ids'->>0, '') NOT LIKE 'interview:%'")
            return int((await cur.fetchone())[0])

    async def automatic_today(self) -> int:
        """Drafts nobody asked for: the ones an approved game or move started."""
        async with self.db.connection() as conn:
            cur = await conn.execute(
                "SELECT count(*) FROM pact_private.editorial_articles "
                "WHERE created_at >= date_trunc('day', now() AT TIME ZONE 'America/New_York') "
                "AT TIME ZONE 'America/New_York' AND EXISTS "
                "(SELECT 1 FROM unnest(source_event_ids) e WHERE e LIKE 'game:%' OR e LIKE 'move:%')")
            return int((await cur.fetchone())[0])

    async def find_article(self, journalist_id: str, fact_hash: str) -> dict | None:
        async with self.db.connection() as conn:
            cur = await conn.execute(
                "SELECT slug, headline, desk, status FROM pact_private.editorial_articles "
                "WHERE journalist_id=%s AND fact_hash=%s", (journalist_id, fact_hash))
            row = await cur.fetchone()
            return dict(zip(("slug", "headline", "desk", "status"), row)) if row else None

    async def insert_article(self, row: dict) -> str | None:
        """Insert a review draft. Returns slug, or None on duplicate/failure."""
        sql = """
            INSERT INTO pact_private.editorial_articles (
                article_id, slug, journalist_id, season, desk, headline, dek, body, paragraphs,
                related_players, related_teams, related_games, source_event_ids, league_revision,
                sample_size_note, grounding, fact_hash, status, auto_generated
            ) VALUES (
                %s::uuid, %s, %s, %s, %s, %s, %s, %s, %s::jsonb,
                %s, %s, %s, %s, %s,
                %s, %s::jsonb, %s, %s, %s
            )
            ON CONFLICT (journalist_id, fact_hash) DO NOTHING
            RETURNING slug
        """
        async with self.db.connection() as conn:
            cur = await conn.execute(
                sql,
                (
                    row["article_id"], row["slug"], row["journalist_id"], row["season"], row["desk"],
                    row["headline"], row["dek"], row["body"], Jsonb(row["paragraphs"]),
                    row["related_players"], row["related_teams"], row["related_games"],
                    row["source_event_ids"], row["league_revision"], row["sample_size_note"],
                    Jsonb(row["grounding"]), row["fact_hash"], row["status"], row["auto_generated"],
                ),
            )
            got = await cur.fetchone()
            return got[0] if got else None

    async def status_of(self, slug: str) -> str | None:
        async with self.db.connection() as conn:
            row = await (await conn.execute("SELECT status FROM pact_private.editorial_articles WHERE slug=%s", (slug,))).fetchone()
            return row[0] if row else None

    async def replace_draft(self, slug: str, row: dict) -> bool:
        """New text for a draft nobody has published. The slug stays, so links and the review desk keep working."""
        async with self.db.connection() as conn:
            cur = await conn.execute(
                "UPDATE pact_private.editorial_articles SET headline=%s, dek=%s, body=%s, paragraphs=%s::jsonb, sample_size_note=%s, "
                "grounding=%s::jsonb, fact_hash=%s, updated_at=now() WHERE slug=%s AND status IN ('draft','review') RETURNING slug",
                (row["headline"], row["dek"], row["body"], Jsonb(row["paragraphs"]), row["sample_size_note"],
                 Jsonb(row["grounding"]), row["fact_hash"], slug))
            return await cur.fetchone() is not None

    async def set_status(self, slug: str, status: str) -> bool:
        async with self.db.connection() as conn:
            if status == "published":
                cur = await conn.execute(
                    "UPDATE pact_private.editorial_articles SET status='published', updated_at=now(), "
                    "published_at=coalesce(published_at, now()), retracted_at=NULL "
                    "WHERE slug=%s AND status IN ('draft','review','published') RETURNING slug",
                    (slug,),
                )
            elif status == "retracted":
                cur = await conn.execute(
                    "UPDATE pact_private.editorial_articles SET status='retracted', updated_at=now(), "
                    "retracted_at=now() WHERE slug=%s AND status='published' RETURNING slug",
                    (slug,),
                )
            elif status == "review":
                cur = await conn.execute(
                    "UPDATE pact_private.editorial_articles SET status='review', updated_at=now() "
                    "WHERE slug=%s AND status IN ('draft','review') RETURNING slug",
                    (slug,),
                )
            else:
                return False
            return await cur.fetchone() is not None


def _bool_setting(value, default=False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, dict) and "enabled" in value:
        return value["enabled"] is True
    return str(value).strip().lower() in ("1", "true", "yes")


async def generate_for_facts(desk: str, facts: dict, store: EditorialStore | None = None, http=None, cfg=None,
                             require_ai: bool = False) -> dict:
    if desk not in journalists.DESKS:
        raise ValueError("Unknown journalist desk")
    if store is None:  # local preview helper only; never used by production entry points
        return article_row(desk, facts, await narrate(desk, facts, http=http, cfg=cfg))
    if not store.db.configured:
        raise ValueError("Editorial database is not configured")
    async with _GENERATION_LOCK:
        # One bot process generates drafts. Fail before using AI if the schema is unavailable.
        existing = await store.find_article(journalist(desk)["id"], facts["hash"])
        if existing:
            return dict(existing, stored=True, duplicate=True)
        # An admin approves every interview's questions, and a player is waiting on the column, so those have no limit.
        if facts.get("kind") != "interview" and await store.count_today() >= max_per_day():
            raise ValueError("Editorial daily draft limit reached")
        draft = await narrate(desk, facts, http=http, cfg=cfg, require_ai=require_ai)
        row = article_row(desk, facts, draft, status="review")
        slug = await store.insert_article(row)
        if not slug:
            existing = await store.find_article(row["journalist_id"], row["fact_hash"])
            if not existing:
                raise ValueError("Draft was not saved")
            return dict(existing, stored=True, duplicate=True)
        return dict(row, stored=True)


async def rewrite_draft(slug: str, desk: str, facts: dict, store: EditorialStore, cfg=None) -> dict | None:
    """Write a column again over its unpublished draft. None when an admin already published or retracted it."""
    # No generation lock: it adds no draft to count, so several can be rewritten side by side.
    if await store.status_of(slug) not in ("draft", "review"):
        return None
    row = article_row(desk, facts, await narrate(desk, facts, cfg=cfg, require_ai=True))
    return {**row, "slug": slug} if await store.replace_draft(slug, row) else None


async def maybe_after_event(kind: str, payload: dict, league=None) -> list[dict]:
    """Called after a confirmed save. Never raises. No-op unless auto-generate is on. Drafts wait for an admin.

    league: the bot's League. A story the AI can't write is skipped, never replaced with a stock column."""
    try:
        if not auto_generate_enabled() or league is None:
            return []
        store = EditorialStore()
        if not store.db.configured or not llm.claude_config().enabled:
            return []
        if not _bool_setting(await store.setting(SETTINGS_AUTO_GENERATE, False), False):
            return []
        out = []
        async with _EVENT_LOCK:  # several approvals in a row must each see the last one's draft in the count
            facts = event_facts(league, kind, payload)
            for desk in desks_for_event(kind)[: max_per_event()] if facts else ():
                if await store.automatic_today() >= max_automatic_per_day():
                    log.info("automatic column skipped: %d a day is the limit", max_automatic_per_day())
                    break
                try:
                    row = await generate_for_facts(desk, facts, store=store, require_ai=True)
                    log.info("automatic column %s: %s", "already there" if row.get("duplicate") else "ready for review", row.get("slug"))
                    out.append(row)
                except Exception:
                    log.exception("editorial draft failed (%s)", desk)
        return out
    except Exception:
        log.exception("editorial after-event failed")
        return []


def load_sample_articles() -> list[dict]:
    if not SAMPLE_PATH.is_file():
        return []
    return json.loads(SAMPLE_PATH.read_text())


async def draft_season4_samples(moves: list[dict], contracts4: list[dict], free_agents: list, http=None, cfg=None) -> list[dict]:
    mapping = {
        "algorithm-repeat": "historian",
        "ivflight-trade": "insider",
        "remaining-free-agents": "insider",
        "roster-construction": "analyst",
        "most-to-prove": "hater",
    }
    extra = [
        ("algorithm-repeat", "reporter"),
        ("ivflight-trade", "hater"),
    ]
    packets = {p["angle"]: p for p in season4_offseason_packets(moves, contracts4, free_agents)}
    rows = []
    for angle, desk in list(mapping.items()) + extra:
        facts = packets[angle]
        rows.append(await generate_for_facts(desk, facts, store=None, http=http, cfg=cfg))
    return rows
