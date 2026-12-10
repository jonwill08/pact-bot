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
