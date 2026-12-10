"""Game numbering, the way the stats site does it (compute2.py).

Walk the games in FILE order. A game whose id is in playoff_ids is a playoff game: key "p<id>", label from
playoff_labels. Every other game bumps a counter: key "g<n>", label "Game <n>". Playoffs don't advance the counter.
"""


def label_games(games: list, meta: dict | None) -> list[dict]:
    meta = meta or {}
    po_ids = {str(i) for i in (meta.get("playoff_ids") or [])}
    po_labels = meta.get("playoff_labels") or {}
    out, n = [], 0
    for g in games:
        gid = g.get("id")
        if str(gid) in po_ids:
            key, label = f"p{gid}", po_labels.get(str(gid)) or "Playoffs"
        else:
            n += 1
            key, label = f"g{n}", f"Game {n}"
        out.append({"key": key, "label": label, "id": gid, "game": g})
    return out


def _score(g: dict) -> str:
    sides = g.get("sides") or []
    if len(sides) != 2:
        return ""
    a, b = sides
    return f"{a.get('team', '?')} {a.get('pts', '?')}-{b.get('pts', '?')} {b.get('team', '?')}"


def find(games: list, meta: dict | None, ref: str) -> list[dict]:
    """Entries matching a typed reference (label or key, any case). Empty = unknown, 2+ = ambiguous."""
    r = " ".join((ref or "").split()).lower()
    by_key = [e for e in label_games(games, meta) if e["key"] == r]
    if by_key:
        return by_key
    return [e for e in label_games(games, meta) if e["label"].lower() == r]


def candidates(entries: list[dict]) -> str:
    """'p238 (id 238, A 50-40 B), p240 (...)' for an ambiguity message."""
    parts = []
    for e in entries:
        s = _score(e["game"])
        parts.append(f"{e['key']} (id {e['id']}" + (f", {s}" if s else "") + ")")
    return ", ".join(parts)
