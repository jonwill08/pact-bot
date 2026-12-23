"""The few stories worth asking a player or captain about, in plain words and most important first.

A journalist writing press questions gets these instead of the full data sheet. Handed the sheet, the writer picked
whatever stood out, like the one game the champions lost on their way to the title."""
from __future__ import annotations

import re

from . import moves as M
from .editorial_facts import deal_history, season3_lines, team_of
from .recap import short

BIG_SCORER = 12   # points a game
BIG_CHANGE = 3    # points a game
ENOUGH = 5        # games before an average means anything


def _names(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _awards(row: dict | None) -> str:
    """At most two, the biggest first. A long list reads like a plaque."""
    big = ("MVP", "Finals MVP", "DPOY")
    return _names(sorted((row or {}).get("awards") or [], key=lambda a: big.index(a) if a in big else len(big))[:2])


def _was_mvp(league, tag: str) -> bool:
    return any(a.split(" ", 1)[1] == "MVP" for a in league.awards_for(tag))


def _last_season(league) -> str | None:
    """The newest season that has a champion, else the newest before the one being recorded with games in it."""
    done = [s for s in league.seasons() if league.season(s).get("champion")]
    older = [s for s in league.seasons() if s != league.recording and league.games(s)]
    return (done or older or [None])[-1]


def _last_team(league, season: str, tag: str) -> str | None:
    """Who a player finished that season with. Someone traded midway shows up on two rosters."""
    return next((sd["team"] for g in reversed(league.games(season)) for sd in g["sides"] if any(p["p"] == tag for p in sd["players"])), None)


def _meetings(league, season: str, team: str, other: str) -> tuple[int, int]:
    won = lost = 0
    for g in league.games(season):
        pts = {sd["team"]: sd["pts"] for sd in g["sides"]}
        if set(pts) == {team, other}:
            won, lost = won + (pts[team] > pts[other]), lost + (pts[team] < pts[other])
    return won, lost


def _finish(league, season: str, team: str) -> tuple[str, str, str | None]:
    """(what happened, the question it leaves, the team that decided it)."""
    d, t = league.season(season), short(team)
    mine = [x for x in d.get("series") or [] if team in (x["a"], x["b"])]
    row = next((r for r in d.get("standings") or [] if r["team"] == team), None)
    record = f" after going {row['w']}-{row['l']} in the regular season" if row else ""
    other = None
    if mine:
        last = mine[-1]
        other, us, them = (last["b"], last["wa"], last["wb"]) if last["a"] == team else (last["a"], last["wb"], last["wa"])
        stage = str(last.get("round") or "").split(" · ")[0]
    if d.get("champion") == team:
        over = f", beating {short(other)} in the Final" if other else ""
        return (f"{t} are the defending champions. They won the Season {season} title{over}.",
                "can they do it again now that every team is coming for them", other)
    if not mine:
        return ((f"{t} went {row['w']}-{row['l']} in Season {season} and didn't play in the playoffs." if row else ""),
                "what has to be different this time", None)
    if stage.lower().startswith("final"):
        close = "one win short of the title" if them - us == 1 else "in the Final"
        return f"{t} lost Season {season} {close}, to {short(other)}.", "what gets them over the line this time", other
    where = stage if re.search(r"\d", stage) else f"the {stage}"
    return (f"{t} went out to {short(other)} in {where} of the Season {season} playoffs{record}.",
            "what has to be different for them to go further", other)


def _roster(league, team: str) -> dict[str, tuple[list, str]]:
    """Everyone on the Season sheet now: name -> (row, how the deal came about)."""
    sheet = next((t for t in league.raw.get("contracts_s4") or [] if t.get("team") == team), {})
    return {re.sub(r"\s*\([^)]*\d[^)]*\)", "", str(r[1] or r[0])): (r, deal_history(r, league.raw, team))
            for r in sheet.get("rows") or [] if len(r) > 3 and M.active(r)}


def team_stories(league, background: dict) -> list[dict]:
    """background: team_background's sheet for the same person."""
    team, me = background["team"], background["player"]
    t, prev, hidden = short(team), _last_season(league), set(league.raw.get("hidden") or {})
    if prev is None:
        return []
    out: list[dict] = []

    def add(kind: str, facts: str, asks: str) -> None:
        if facts:
            out.append({"kind": kind, "facts": facts, "asks": asks})

    now = league.season(league.recording)
    if league.recording != prev and now.get("games"):
        row = next((r for r in now.get("standings") or [] if r["team"] == team), None)
        if row and row["w"] + row["l"]:
            add("start", f"Season {league.recording} is under way and {t} are {row['w']}-{row['l']}.", "what the start says about this group")
    facts, asks, other = _finish(league, prev, team)
    add("finish", facts, asks)
    champions = league.season(prev).get("champion") == team

    lines = {n: r for n, r in season3_lines(league.season(prev)).items() if n not in hidden}
    captain = (league.season(prev).get("captains") or {}).get(team)
    roster = _roster(league, team)
    before = [n for n in (league.season(prev).get("rosters") or {}).get(team) or [] if _last_team(league, prev, n) in (None, team)]

    def scoring(n: str, for_team: bool = True) -> str:
        r = lines.get(n) or {}
        s = r.get("regular_season") or {}
        if (s.get("games") or 0) < ENOUGH or s.get("points") is None:
            return ""
        return f"{s['points']} points a game" + (f" for {short(_last_team(league, prev, n) or r['team'])}" if for_team else "")

    def points(n: str) -> float:
        return float(((lines.get(n) or {}).get("regular_season") or {}).get("points") or 0) if scoring(n) else 0

    def awards(n: str) -> list[str]:
        return (lines.get(n) or {}).get("awards") or []

    def weight(n: str) -> float:
        return points(n) + (100 if _was_mvp(league, n) and n not in hidden else 0)

    def notable(n: str) -> bool:
        return n not in hidden and (points(n) >= BIG_SCORER or bool(awards(n)) or _was_mvp(league, n))

    def honors(n: str) -> str:
        """' and won ...' for last season, or the MVP they won before it."""
        return f" and won {_awards(lines[n])}" if awards(n) else " and won MVP before that" if _was_mvp(league, n) else ""

    back = [n for n, (_, how) in roster.items() if n in before or how in ("carried", "option", "re-signed", "back") and _last_team(league, prev, n) in (None, team)]
    new = [n for n in roster if n not in back and (_last_team(league, prev, n) or roster[n][1] == "")]
    gone = [n for n in before if n not in roster and n not in (me, captain)] if roster else []
    if roster:
        bits = [f"{_names(back)} {'is' if len(back) == 1 else 'are'} back from last season" if back else "nobody but the captain is back from last season"]
        bits.append(f"{_names(new)} {'is' if len(new) == 1 else 'are'} new" if new else "nobody is new")
        if gone:
            bits.append(f"{_names(gone)} {'is' if len(gone) == 1 else 'are'} gone")
        add("group", f"{t}'s roster: " + "; ".join(bits) + ".",
            ("why keep a winning group together, and where does it still have to get better" if champions and not new else
             "how quickly do the new players and the old ones become one team" if new else "why this same group will do better"))

    arrivals = sorted((n for n in new if notable(n)), key=weight, reverse=True)
    if arrivals:
        n = arrivals[0]
        did = f"averaged {scoring(n)}" if scoring(n) else "played last season"
        add("arrival", f"{n} is new to {t}. Last season they {did}{honors(n)}.", f"how {n} changes the way {t} play and whose job changes with it")
    losses = sorted((n for n in gone if notable(n)), key=weight, reverse=True)
    if losses:
        n = losses[0]
        where = team_of(league, n)
        went = f" and is now on {short(where)}" if where and where != team and n in _roster(league, where) else ""
        did = f", who averaged {scoring(n, False)} last season{honors(n)}," if scoring(n) else ""
        add("loss", f"{n}{did} is gone{went}.", f"who does {n}'s job now")

    stars = sorted((n for n in roster if n != me and scoring(n)), key=weight, reverse=True)[:2]
    if len(stars) == 2:
        add("stars", ". ".join(f"{n} averaged {scoring(n)} last season{honors(n)}" for n in stars) + ".",
            "whose team it is when a game is close, and how everybody else gets theirs")

    out += _fit([s for s in (background.get("how_they_play") or {}).get("with_and_without") or [] if {s["player"], s["teammate"]} <= set(roster)])
    if other:
        won, lost = _meetings(league, prev, team, other)
        met = f"{t} and {short(other)} played {won + lost} times last season, playoffs included, and {t} won {won}." if won + lost else ""
        add("rival", met, f"what {short(other)} will do differently after losing the Final to them" if champions else f"what it takes to get past {short(other)}")

    ending = [n for n in stars if M.years_of(roster[n][0]) == 1 and "option" not in str(roster[n][0][2])]
    tokens, spots = background.get("season4_tokens") or {}, background.get("roster_spots") or {}
    if ending:
        add("business", f"This is the last season on {ending[0]}'s contract.", f"what this season means for {ending[0]}'s future with {t}")
    elif tokens.get("left") and spots.get("open"):
        add("business", f"{t} still have an open roster spot and {tokens['left']} of their {tokens['cap']} contract tokens left to spend.", "what kind of player is missing")
    return out


def _fit(splits: list[dict]) -> list[dict]:
    if not splits:
        return []
    s = splits[0]
    a, b = s["player"], s["teammate"]
    noticed = f"{a} scored more when {b} played too" if s["better"] == "with" else f"{a} scored more when {b} didn't play"
    return [{"kind": "fit", "facts": f"{noticed}. {re.sub(r' .team [0-9-]+.', '', s['fact'])} Nobody knows why.",
             "asks": f"why {noticed}, and how the two of them should share the floor"}]


def player_stories(league, background: dict) -> list[dict]:
    """background: player_background's sheet."""
    me, team, prev = background["player"], background.get("team"), _last_season(league)
    if prev is None:
        return []
    out: list[dict] = []

    def add(kind: str, facts: str, asks: str) -> None:
        if facts:
            out.append({"kind": kind, "facts": facts, "asks": asks})

    was = _last_team(league, prev, me)
    champions = bool(was) and league.season(prev).get("champion") == was
    hidden = me in (league.raw.get("hidden") or {})
    row = None if hidden else season3_lines(league.season(prev)).get(me)
    if was:
        facts, asks, _ = _finish(league, prev, was)
        add("finish", f"{me} played for {short(was)} last season. {facts}", asks if champions or was == team else "what they took from that season")
    if row and row["awards"]:
        add("awards", f"{me} won {_awards(row)} last season.", "what is left to prove, and who they think is coming for it")
    if team and was and team != was:
        add("move", f"{me} is on {short(team)} now after finishing last season with {short(was)}.", f"what {short(team)} get that {short(was)} had, and what it's like to face the old team")
    seasons = [s for s in background.get("seasons") or [] if (s["regular_season"].get("games") or 0) >= ENOUGH and s["regular_season"].get("points") is not None]
    if len(seasons) > 1:
        a, b = seasons[-2], seasons[-1]
        x, y = a["regular_season"]["points"], b["regular_season"]["points"]
        if abs(x - y) >= BIG_CHANGE:
            add("change", f"{me} went from {x} points a game in {a['season']} to {y} in {b['season']}.", "what changed in their game or their job")
    if row and isinstance(row["playoffs"], dict) and (row["playoffs"].get("games") or 0) >= 4 and (row["regular_season"].get("games") or 0) >= ENOUGH:
        x, y = row["regular_season"].get("points"), row["playoffs"].get("points")
        if x is not None and y is not None and abs(x - y) >= BIG_CHANGE:
            add("playoffs", f"{me} averaged {x} points in the regular season and {y} in the playoffs last season.", "what was different when it counted")
    how = background.get("how_they_play") or {}
    out += _fit(how.get("with_and_without") or [])
    shots = next((s for s in how.get("shots") or [] if s.startswith(f"{me} took ")), None)
    if shots:
        add("shots", f"{shots} last season.", "what kind of shot they want more or less of, and what they're working on")
    roster = _roster(league, team) if team else {}
    mates = [n for n in roster if n != me]
    if mates:
        add("teammates", f"{me} plays with {_names(mates)} this season.", "who makes their game easier, and what their job is on this team")
    if me in roster and M.years_of(roster[me][0]) == 1 and "option" not in str(roster[me][0][2]):
        add("business", f"This is the last season on {me}'s contract.", "what they're playing for this season")
    return out


def stories(league, background: dict) -> list[dict]:
    """Never empty, so there's always something true to ask about."""
    made = (team_stories if background.get("about") == "team" else player_stories)(league, background)
    return made or [{"kind": "open", "facts": f"{background['player']} is getting ready for Season {league.recording}. Nothing else is known about them.",
                     "asks": "what they expect from themselves and from the league this season"}]
