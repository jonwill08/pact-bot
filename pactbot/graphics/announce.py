"""When a graphic may be posted. Never auto-publishes backfills or historical sweeps."""

from __future__ import annotations

import os

GRAPHICS_ANNOUNCE_DEFAULT = "0"
STATE_PATH = "graphics_announced.json"


def announce_enabled(env=None) -> bool:
    env = os.environ if env is None else env
    return (env.get("GRAPHICS_ANNOUNCE") or GRAPHICS_ANNOUNCE_DEFAULT).strip() == "1"


def is_backfill(change: dict | None) -> bool:
    change = change or {}
    args = change.get("args") or {}
    header = str(args.get("header") or change.get("header") or "")
    if header.strip().lower() == "backfill":
        return True
    if change.get("backfill") or args.get("backfill"):
        return True
    source = str(change.get("source") or args.get("source") or "").lower()
    return source in ("backfill", "historical", "sweep")


def announcement_key(kind: str, *parts: object) -> str:
    bits = [str(kind).strip().lower()]
    for p in parts:
        bits.append(str(p or "").strip().lower())
    return "|".join(bits)


def already_sent(state: dict | None, key: str) -> bool:
    keys = (state or {}).get("keys") or []
    return key in keys


def record_sent(state: dict | None, key: str) -> dict:
    prev = list((state or {}).get("keys") or [])
    if key not in prev:
        prev.append(key)
    return {"keys": prev[-2000:]}


def should_announce(change: dict | None, *, committed: bool, key: str, state: dict | None = None, env=None) -> bool:
    if not announce_enabled(env):
        return False
    if not committed:
        return False
    if is_backfill(change):
        return False
    if already_sent(state, key):
        return False
    return True
