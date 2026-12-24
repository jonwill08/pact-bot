"""On-demand channel reading: the model pages back through a channel only when it needs more context.

Rules:
- The current channel is always readable. Other channels only if allowed: READ_CHANNELS (comma-separated
  names or ids, or "all"), or by default any channel whose name mentions transactions, trades, signings,
  free agency, box scores or scores.
- Never a channel the person asking can't see themselves.
- Per question: at most READ_BUDGET messages (default 300) and nothing older than READ_MAX_DAYS (default 30).
"""
from __future__ import annotations

import datetime as dt
import os
import re

import discord

from .batch import usable_image

DEFAULT_HINTS = ("transaction", "trade", "signing", "free-agen", "freeagen", "box", "score")


def channel_allowed(name: str, chan_id: int | str, current: bool, setting: str | None = None) -> bool:
    if current:
        return True
    setting = os.environ.get("READ_CHANNELS", "") if setting is None else setting
    items = [x.strip().lower().lstrip("#") for x in setting.split(",") if x.strip()]
    if "all" in items:
        return True
    if items:
        return (name or "").lower() in items or str(chan_id) in items
    n = (name or "").lower()
    return any(h in n for h in DEFAULT_HINTS)


def budget() -> int:
    return int(os.environ.get("READ_BUDGET", "300") or 300)


def max_days() -> int:
    return int(os.environ.get("READ_MAX_DAYS", "30") or 30)


def line(m: discord.Message, me: discord.ClientUser | None, tz, lab=None) -> str:
    """One compact transcript line: [id] Dec 09 9:14PM Name [gamertag]: text [2 images] [✅]"""
    lab = lab or (lambda u: u.display_name)
    who = "PactBot (you)" if me is not None and m.author == me else lab(m.author)
    text = m.content or ""
    for u in m.mentions:
        tag = "@PactBot" if me is not None and u == me else f"@{lab(u)}"
        text = text.replace(f"<@{u.id}>", tag).replace(f"<@!{u.id}>", tag)
    if not text and me is not None and m.author == me:  # its own cards, like a Game Night post
        text = " ".join(x for e in m.embeds for x in (getattr(e, "title", None), getattr(e, "description", None)) if x)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > 500:
        text = text[:500] + "…"
    extra = []
    shots = sum(1 for a in m.attachments if usable_image(a.content_type, a.width, a.height))
    gifs = len(m.attachments) - shots + sum(1 for e in m.embeds if (e.type or "") in ("gifv", "image", "video"))
    if shots:
        extra.append(f"[{shots} image{'s' if shots > 1 else ''}]")
    if gifs and not text:
        extra.append("[gif]")
    if m.reference and isinstance(m.reference.resolved, discord.Message):
        r = m.reference.resolved
        rt = re.sub(r"\s+", " ", r.content or "").strip()
        rt = (rt[:80] + "…") if len(rt) > 80 else (rt or "[image]" if r.attachments else rt)
        rwho = "PactBot (you)" if me is not None and r.author == me else lab(r.author)
        extra.insert(0, f"(replying to {rwho} [{r.id}]: \"{rt}\")")
    elif m.reference and m.reference.message_id:
        extra.insert(0, f"(replying to message {m.reference.message_id})")
    if any(str(r.emoji) in ("✅", "✔️", "☑️") for r in m.reactions):
        extra.append("[✅]")
    when = m.created_at.astimezone(tz).strftime("%b %d %I:%M%p").replace(" 0", " ")
    body = " ".join(x for x in [text] + extra if x)
    return f"[{m.id}] {when} {who}: {body or '(empty)'}"


async def find_channel(msg: discord.Message, name: str):
    """The channel the model asked for: blank/'here' = this one; otherwise by name (#optional) or id."""
    key = (name or "").strip().lower().lstrip("#")
    if not key or key in ("here", "this", "this channel", getattr(msg.channel, "name", "").lower()):
        return msg.channel
    guild = msg.guild
    if guild is None:
        return None
    for ch in list(guild.text_channels) + list(getattr(guild, "threads", [])):
        if ch.name.lower() == key or str(ch.id) == key:
            return ch
    for ch in guild.text_channels:  # loose match: "transactions" finds "pebl-transactions"
        if key in ch.name.lower():
            return ch
    return None


async def read_channel(msg: discord.Message, me, args: dict, left: int, tz, lab=None) -> tuple[str, int]:
    """Returns (transcript text for the model, messages used)."""
    if left <= 0:
        return "Read budget for this question is used up. Answer with what you have.", 0
    ch = await find_channel(msg, args.get("channel", ""))
    if ch is None:
        return f"No channel called {args.get('channel')!r}.", 0
    current = ch.id == msg.channel.id
    if not channel_allowed(getattr(ch, "name", ""), ch.id, current):
        return (f"#{ch.name} isn't on my reading list. omgimsobricked can add it with the READ_CHANNELS setting.", 0)
    member = msg.author if isinstance(msg.author, discord.Member) else (msg.guild.get_member(msg.author.id) if msg.guild else None)
    if not current and member is not None and not ch.permissions_for(member).read_messages:
        return f"{msg.author.display_name} can't see #{ch.name}, so I won't read it for them.", 0
    limit = max(5, min(100, int(args.get("limit") or 50), left))
    before = None
    if str(args.get("before") or "").isdigit():
        before = discord.Object(id=int(args["before"]))
    elif current:
        before = msg
    cutoff = msg.created_at - dt.timedelta(days=max_days())
    rows: list[discord.Message] = []
    hit_age = False
    try:
        async for m in ch.history(limit=limit, before=before):
            if m.created_at < cutoff:
                hit_age = True
                break
            rows.append(m)
    except discord.Forbidden:
        return f"I don't have permission to read #{ch.name} (needs View Channel + Read Message History).", 0
    except discord.HTTPException as e:
        return f"Couldn't read #{ch.name} ({e.status}).", 0
    if not rows:
        return (f"#{ch.name}: nothing older " + ("within the " + str(max_days()) + "-day limit." if hit_age else "than that.")), 0
    rows.reverse()  # oldest first
    out = [f"#{ch.name}: {len(rows)} messages, oldest first."]
    out += [line(m, me, tz, lab) for m in rows]
    if hit_age:
        out.append(f"(Reached the {max_days()}-day limit.)")
    elif len(rows) >= limit:
        out.append(f"(Older messages exist: read_channel channel=\"{ch.name}\" before=\"{rows[0].id}\" for the next page.)")
    else:
        out.append("(That's the start of the channel.)")
    out.append(f"(Read budget left this question: {left - len(rows)} messages.)")
    return "\n".join(out), len(rows)


async def view_images(msg: discord.Message, args: dict, left: int) -> tuple[list[dict], int]:
    """Images from specific messages, as tool_result content blocks. Returns (blocks, images used)."""
    ch = await find_channel(msg, args.get("channel", ""))
    if ch is None:
        return [{"type": "text", "text": "No such channel."}], 0
    current = ch.id == msg.channel.id
    if not channel_allowed(getattr(ch, "name", ""), ch.id, current):
        return [{"type": "text", "text": f"#{ch.name} isn't on my reading list."}], 0
    ids = [str(x) for x in (args.get("message_ids") or [])][:6]
    blocks: list[dict] = []
    used = 0
    for i in ids:
        if not i.isdigit():
            continue
        try:
            m = await ch.fetch_message(int(i))
        except discord.HTTPException:
            blocks.append({"type": "text", "text": f"Message {i}: not found."})
            continue
        urls = [a.url for a in m.attachments if usable_image(a.content_type, a.width, a.height)]
        urls = urls[:max(0, left - used)]
        blocks.append({"type": "text", "text": f"Message {i} by {m.author.display_name}: {len(urls)} image(s)."})
        blocks += [{"type": "image", "source": {"type": "url", "url": u}} for u in urls]
        used += len(urls)
        if used >= left:
            blocks.append({"type": "text", "text": "Image limit for this question reached."})
            break
    return blocks or [{"type": "text", "text": "No images found."}], used


async def reply_chain(msg: discord.Message, me, tz, lab=None, depth: int = 8) -> list[str]:
    """The messages this one replies to, walking up the chain (oldest first), one line each."""
    out: list[str] = []
    cur = msg
    seen = set()
    for _ in range(depth):
        ref = cur.reference
        if ref is None or not ref.message_id or ref.message_id in seen:
            break
        seen.add(ref.message_id)
        parent = ref.resolved if isinstance(ref.resolved, discord.Message) else None
        if parent is None:
            try:
                ch = msg.channel if (ref.channel_id in (None, msg.channel.id)) else msg.guild.get_channel(ref.channel_id)
                parent = await ch.fetch_message(ref.message_id) if ch else None
            except discord.HTTPException:
                parent = None
        if parent is None:
            out.append(f"[{ref.message_id}] (a message I can't open)")
            break
        out.append(line(parent, me, tz, lab))
        cur = parent
    out.reverse()
    return out


# ---------------- search ----------------
# Bots can't use Discord's message search, so search_messages scans channel history itself and filters.
# It looks further back than read_channel (SEARCH_MAX_DAYS, default 180) and fetches at most
# SEARCH_SCAN_CAP messages (default 3000) from Discord per question, shared across channels.
# History already fetched is kept in memory per channel, so repeat searches mostly hit the cache.

MAX_HITS = 15
CACHE_PER_CHANNEL = 20000
_HIST: dict = {}  # channel id -> _ChanHist


def search_days() -> int:
    return int(os.environ.get("SEARCH_MAX_DAYS", "180") or 180)


def search_cap() -> int:
    return int(os.environ.get("SEARCH_SCAN_CAP", "3000") or 3000)


class _ChanHist:
    def __init__(self):
        self.msgs: dict = {}            # id -> message
        self.newest: int | None = None  # newest id fetched (None = nothing fetched yet)
        self.oldest: int | None = None  # oldest id fetched
        self.oldest_at = None           # created_at of the oldest fetched message
        self.reached_start = False      # fetched back to the first message in the channel


def clear_cache() -> None:
    _HIST.clear()


def _hist(ch_id: int) -> _ChanHist:
    h = _HIST.get(ch_id)
    if h is None:
        h = _HIST[ch_id] = _ChanHist()
    return h


def parse_query(q: str) -> list[list[str]]:
    """'a b' -> all words; 'a | b' or 'a OR b' -> any group; "quoted phrase" stays one term."""
    groups = []
    for part in re.split(r"\s*\|\s*|\s+or\s+", (q or "").strip(), flags=re.I):
        terms = [(a or b).strip().lower() for a, b in re.findall(r'"([^"]+)"|(\S+)', part)]
        terms = [t for t in terms if t]
        if terms:
            groups.append(terms)
    return groups


def _visible_text(m, me, lab) -> str:
    text = m.content or ""
    for u in getattr(m, "mentions", []) or []:
        tag = "@PactBot" if me is not None and u == me else f"@{lab(u)}"
        text = text.replace(f"<@{u.id}>", tag).replace(f"<@!{u.id}>", tag)
    for e in getattr(m, "embeds", []) or []:
        for v in (getattr(e, "title", None), getattr(e, "description", None)):
            if v:
                text += " " + str(v)
        for f in getattr(e, "fields", []) or []:
            text += f" {getattr(f, 'name', '')} {getattr(f, 'value', '')}"
    for a in getattr(m, "attachments", []) or []:
        text += " " + (getattr(a, "filename", "") or "")
    return re.sub(r"\s+", " ", text).strip()


def _author_names(u, lab) -> str:
    names = [getattr(u, a, None) for a in ("display_name", "global_name", "name", "nick")]
    names.append(lab(u))
    return " ".join(n for n in names if isinstance(n, str)).lower()


def _attachments_note(m) -> str:
    atts = getattr(m, "attachments", []) or []
    shots = sum(1 for a in atts if usable_image(getattr(a, "content_type", None), getattr(a, "width", None), getattr(a, "height", None)))
    other = len(atts) - shots
    out = []
    if shots:
        out.append(f"[{shots} image{'s' if shots > 1 else ''}]")
    if other:
        out.append(f"[{other} attachment{'s' if other > 1 else ''}]")
    return " ".join(out)


def _snippet(text: str, terms: list[str], width: int = 220) -> str:
    if len(text) <= width:
        return text
    low = text.lower()
    pos = [low.find(t) for t in terms if low.find(t) >= 0]
    start = max(0, (min(pos) if pos else 0) - 60)
    end = min(len(text), start + width)
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def _can_see(msg, ch) -> bool:
    if ch.id == msg.channel.id:
        return True
    member = msg.author if isinstance(msg.author, discord.Member) else (msg.guild.get_member(msg.author.id) if msg.guild else None)
    try:
        return member is None or bool(ch.permissions_for(member).read_messages)
    except Exception:
        return True


def _allowed_here(msg, ch) -> bool:
    current = ch.id == msg.channel.id
    if channel_allowed(getattr(ch, "name", ""), ch.id, current):
        return True
    parent = getattr(ch, "parent", None)  # a thread inside an allowed channel
    return parent is not None and channel_allowed(getattr(parent, "name", ""), parent.id, False)


async def _search_channels(msg, name: str) -> tuple[list, str | None]:
    """Channels to search, or an error for the model."""
    key = (name or "").strip().lower().lstrip("#")
    if key and key not in ("all", "everywhere", "any"):
        ch = await find_channel(msg, name)
        if ch is None:
            return [], f"No channel called {name!r}."
        if not _allowed_here(msg, ch):
            return [], f"#{ch.name} isn't on my reading list, so I won't search it."
        if not _can_see(msg, ch):
            return [], f"{msg.author.display_name} can't see #{ch.name}, so I won't search it for them."
        return [ch], None
    out, seen = [], set()
    guild = msg.guild
    cands = [msg.channel]
    if guild is not None:
        cands += list(guild.text_channels) + list(getattr(guild, "threads", []))
    for ch in cands:
        if ch.id in seen or not hasattr(ch, "history"):
            continue
        seen.add(ch.id)
        if _allowed_here(msg, ch) and _can_see(msg, ch):
            out.append(ch)
    return out, None


def _remember(h: _ChanHist, m) -> None:
    h.msgs[m.id] = m
    if h.newest is None or m.id > h.newest:
        h.newest = m.id
    if h.oldest is None or m.id < h.oldest:
        h.oldest, h.oldest_at = m.id, m.created_at


def _trim(h: _ChanHist) -> None:
    if len(h.msgs) > CACHE_PER_CHANNEL:
        keep = sorted(h.msgs)[-CACHE_PER_CHANNEL:]
        h.msgs = {k: h.msgs[k] for k in keep}
        h.oldest = keep[0]
        h.oldest_at = h.msgs[keep[0]].created_at
        h.reached_start = False


def _covered(h: _ChanHist, cutoff) -> bool:
    return h.reached_start or (h.oldest_at is not None and h.oldest_at < cutoff)


async def _catch_up(ch, h: _ChanHist, n: int) -> tuple[int, str | None]:
    """Fetch messages posted since the last search (oldest first from the cached newest, so no gaps)."""
    try:
        got = [m async for m in ch.history(limit=n, after=discord.Object(id=h.newest), oldest_first=True)]
    except discord.Forbidden:
        return 0, f"no permission to read #{ch.name}"
    except discord.HTTPException as e:
        return 0, f"couldn't read #{ch.name} ({e.status})"
    for m in got:
        h.msgs[m.id] = m
        if m.id > h.newest:
            h.newest = m.id
    return len(got), None


async def _fetch_older(ch, h: _ChanHist, n: int) -> tuple[int, str | None]:
    before = discord.Object(id=h.oldest) if h.oldest is not None else None
    got = []
    try:
        async for m in ch.history(limit=n, before=before):
            got.append(m)
    except discord.Forbidden:
        return 0, f"no permission to read #{ch.name}"
    except discord.HTTPException as e:
        return 0, f"couldn't read #{ch.name} ({e.status})"
    for m in got:
        _remember(h, m)
    if len(got) < n:
        h.reached_start = True
    _trim(h)
    return len(got), None


async def search_messages(msg, me, args: dict, left: int, tz, lab=None) -> tuple[str, int]:
    """Search Discord history for keywords. Returns (text for the model, messages fetched from Discord)."""
    lab = lab or (lambda u: getattr(u, "display_name", "?"))
    query = str(args.get("query") or "").strip()
    groups = parse_query(query)
    author = str(args.get("author") or "").strip().lstrip("@").lower()
    if not groups and not author:
        return "Give me something to search for (query keywords, or an author).", 0
    chans, err = await _search_channels(msg, str(args.get("channel") or ""))
    if err:
        return err, 0
    if not chans:
        return "No channels I'm allowed to search.", 0
    days = search_days()
    try:
        if args.get("days") not in (None, ""):
            days = max(1, min(days, int(float(args["days"]))))
    except (TypeError, ValueError):
        pass
    cutoff = msg.created_at - dt.timedelta(days=days)
    budget = max(0, left)
    fetched_total = 0
    notes: list[str] = []
    failed: set = set()

    # 1) catch up on messages posted since the last search
    for ch in chans:
        h = _hist(ch.id)
        if h.newest is None or budget <= 0:
            continue
        n, e = await _catch_up(ch, h, min(budget, 1000))
        fetched_total += n
        budget -= n
        if e:
            notes.append(e)
            failed.add(ch.id)

    # 2) page further back, round-robin across channels so one busy channel can't eat the whole scan
    open_ = {ch.id for ch in chans if ch.id not in failed and not _covered(_hist(ch.id), cutoff)}
    while budget > 0 and open_:
        for ch in chans:
            if ch.id not in open_ or budget <= 0:
                continue
            h = _hist(ch.id)
            n, e = await _fetch_older(ch, h, min(100, budget))
            fetched_total += n
            budget -= n
            if e:
                notes.append(e)
                failed.add(ch.id)
                open_.discard(ch.id)
            elif _covered(h, cutoff):
                open_.discard(ch.id)

    # 3) filter
    hits = []
    checked = 0
    incomplete = []
    oldest_seen = None
    for ch in chans:
        h = _hist(ch.id)
        in_range = [m for m in h.msgs.values() if m.created_at >= cutoff and m.id != msg.id]
        checked += len(in_range)
        if ch.id not in failed and not _covered(h, cutoff):
            incomplete.append(ch)
            if h.oldest_at is not None:
                oldest_seen = h.oldest_at if oldest_seen is None else min(oldest_seen, h.oldest_at)
        for m in in_range:
            text = _visible_text(m, me, lab)
            who = _author_names(m.author, lab)
            if author and author not in who:
                continue
            hay = (text + " " + who).lower()
            if groups and not any(all(t in hay for t in g) for g in groups):
                continue
            hits.append((m.created_at, m.id, ch, m, text))
    hits.sort(key=lambda x: (x[0], x[1]), reverse=True)

    names = ", ".join(f"#{getattr(c, 'name', '?')}" for c in chans)
    what = f'"{query}"' if query else ""
    if author:
        what += (" by " if what else "messages by ") + f'"{args.get("author")}"'
    head = f"Search {what} in {names}, last {days} days: "
    out = []
    if hits:
        out.append(head + f"{len(hits)} match{'es' if len(hits) != 1 else ''}, newest first" +
                   (f" (showing the {MAX_HITS} newest; narrow the query, channel or days for the rest)" if len(hits) > MAX_HITS else "") + ".")
        all_terms = [t for g in groups for t in g]
        for _, _, ch, m, text in hits[:MAX_HITS]:
            label = "PactBot (you)" if me is not None and m.author == me else lab(m.author)
            when = m.created_at.astimezone(tz).strftime("%b %d %Y %I:%M%p").replace(" 0", " ")
            body = _snippet(text, all_terms) or "(no text)"
            extra = _attachments_note(m)
            out.append(f"[#{ch.name} {m.id}] {when} ET {label}: {body}" + (f" {extra}" if extra else ""))
        if any(_attachments_note(m) for *_, m, _ in hits[:MAX_HITS]):
            out.append("(Images: view_images with the message id and its channel.)")
        out.append("(Context around a hit: read_channel with that channel and before=<an id slightly newer than the hit>; the hit is then on that page.)")
    else:
        out.append(head + "no matches.")
    out.append(f"(Checked {checked} messages; fetched {fetched_total} from Discord this call.)")
    if incomplete:
        inc = ", ".join(f"#{c.name}" for c in incomplete)
        back = f" Only got back to {oldest_seen.astimezone(tz).strftime('%b %d %Y')} there." if oldest_seen else " Nothing fetched there yet."
        why = "the scan limit for this question was reached" if budget <= 0 else "the scan stopped"
        out.append(f"(Scan cap: not fully searched back {days} days in {inc} because {why}.{back} "
                   "Older messages there could still match. A later search continues further back from the cache.)")
    if notes:
        out.append("(" + "; ".join(dict.fromkeys(notes)) + ")")
    return "\n".join(out), fetched_total
