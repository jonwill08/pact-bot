"""Slash commands for the league, including the Season 4 player and trade commands."""
from __future__ import annotations

import re

import discord
from discord import app_commands

from .data import STATS, League
from .moves import ROSTER_MAX, ROSTER_MIN

ORANGE = 0xC79A00


def fmt(v, pct=False):
    if v is None:
        return "–"
    return f"{v:.1f}%" if pct else f"{v:.1f}"


def season_choice(league: League) -> list[app_commands.Choice[str]]:
    seasons = list(league.seasons())
    rec = str(league.recording or "")
    if rec and rec not in seasons:
        seasons.append(rec)
    if league.raw.get("contracts_s4") and "4" not in seasons:
        seasons.append("4")
    seasons = sorted(set(seasons), key=lambda s: int(s) if str(s).isdigit() else 0)
    return [app_commands.Choice(name=f"Season {s}", value=s) for s in seasons]


def stats_embed(league: League, name: str, season: str | None, site: str) -> discord.Embed:
    s = season or league.current
    reg = league.player_line(name, s)
    po = league.player_line(name, s, playoffs=True)
    if not reg and not po and season is None and not league.games(s) and s == league.current and len(league.seasons()) > 1:
        # No games yet this season: fall back to last season.
        prev = league.seasons()[-2]
        reg, po, s = league.player_line(name, prev), league.player_line(name, prev, True), prev
    e = discord.Embed(title=name, color=ORANGE)
    team = league.current_team(name)
    bits = [f"Season {s}"]
    if team:
        bits.append(f"Now on {team}")
    if d := league.draft_for(name):
        bits.append(d)
    e.description = " · ".join(bits)
    for label, line, po_flag in (("Regular season", reg, False), ("Playoffs", po, True)):
        if not line:
            continue
        r = lambda k: league.rank(name, k, s, po_flag)
        rk = lambda k: f" (#{r(k)[0]})" if r(k) else ""
        e.add_field(
            name=f"{label} · {line['gp']} GP · grade {line['grd']}",
            value=(f"**{fmt(line['pts'])}** pts{rk('pts')} · **{fmt(line['reb'])}** reb{rk('reb')} · "
                   f"**{fmt(line['ast'])}** ast{rk('ast')}\n"
                   f"{fmt(line['stl'])} stl · {fmt(line['blk'])} blk · {fmt(line['to'])} to\n"
                   f"FG {fmt(line['fg'], True)} · 3P {fmt(line['tp'], True)} · FT {fmt(line['ft'], True)}\n"
                   f"Matchups score {fmt(line['opp'])} PPG · net {line['net']:+.1f}"),
            inline=False)
    if not reg and not po:
        e.add_field(name="No stats yet", value="This player hasn't appeared in a box score.", inline=False)
    if aw := league.awards_for(name):
        e.add_field(name="Awards", value="\n".join(f"🏆 {a}" for a in aw), inline=False)
    if site:
        e.url = site
    e.set_footer(text="Ranks compare qualified players (5+ regular-season games, 2+ playoff games).")
    return e


def setup(tree: app_commands.CommandTree, league: League, guild: discord.Object, site: str, identity=None) -> None:

    async def player_autocomplete(_: discord.Interaction, current: str):
        league.maybe_refresh()
        names = [n for n in league.all_players() if current.lower() in n.lower()]
        return [app_commands.Choice(name=n, value=n) for n in names[:25]]

    async def season_autocomplete(_: discord.Interaction, current: str):
        return [c for c in season_choice(league) if current in c.value][:25]

    @tree.command(name="stats", description="A player's stats, ranks, awards and draft slot", guild=guild)
    @app_commands.describe(player="Gamertag or Discord nickname", season="Season number (defaults to current)")
    @app_commands.autocomplete(player=player_autocomplete, season=season_autocomplete)
    async def stats(inter: discord.Interaction, player: str, season: str | None = None):
        league.maybe_refresh()
        name = league.resolve(player)
        if not name:
            await inter.response.send_message(f"Couldn't find a player called **{player}**.", ephemeral=True)
            return
        await inter.response.send_message(embed=stats_embed(league, name, season, site))

    @tree.command(name="standings", description="League standings", guild=guild)
    @app_commands.autocomplete(season=season_autocomplete)
    async def standings(inter: discord.Interaction, season: str | None = None):
        league.maybe_refresh()
        s = season or league.current
        rows = league.standings(s)
        lines = []
        for i, t in enumerate(rows, 1):
            if t["gp"]:
                diff = (t["pf"] - t["pa"]) / t["gp"]
                lines.append(f"`{i}.` **{t['team']}** {t['w']}–{t['l']} · {diff:+.1f}")
            else:
                lines.append(f"• **{t['team']}** 0–0")
        e = discord.Embed(title=f"{league.name} · Season {s} standings", description="\n".join(lines) or "No standings yet. Games are logged when two teams play; there is no published slate.", color=ORANGE, url=site or None)
        notes = ["Final order follows the commissioner's playoff seeding."] if league.season(s).get("seeds") else []
        if champ := league.season(s).get("champion"):
            notes.append(f"🏆 Champions: {champ}")
        if notes:
            e.set_footer(text="\n".join(notes))
        await inter.response.send_message(embed=e)

    @tree.command(name="leaders", description="Stat leaders (qualified players)", guild=guild)
    @app_commands.choices(stat=[app_commands.Choice(name=v[0], value=k) for k, v in STATS.items()])
    @app_commands.autocomplete(season=season_autocomplete)
    async def leaders(inter: discord.Interaction, stat: app_commands.Choice[str], season: str | None = None, playoffs: bool = False):
        league.maybe_refresh()
        s = season or league.current
        top = league.leaders(stat.value, s, playoffs)
        pct = stat.value in ("fg", "tp", "ft")
        desc = "\n".join(f"`{i}.` **{p['player']}** {fmt(p[stat.value], pct)} · {p['team']}" for i, p in enumerate(top, 1))
        e = discord.Embed(title=f"Season {s} {'playoff ' if playoffs else ''}leaders · {stat.name}",
                          description=desc or "No qualified players yet.", color=ORANGE, url=site or None)
        await inter.response.send_message(embed=e)

    async def game_autocomplete(inter: discord.Interaction, current: str):
        league.maybe_refresh()
        s = getattr(inter.namespace, "season", None) or league.current
        labels = [g["label"] for g in league.games(s) if current.lower() in g["label"].lower()]
        return [app_commands.Choice(name=l, value=l) for l in labels[:25]]

    @tree.command(name="boxscore", description="A game's box score", guild=guild)
    @app_commands.autocomplete(game=game_autocomplete, season=season_autocomplete)
    async def boxscore(inter: discord.Interaction, game: str, season: str | None = None):
        league.maybe_refresh()
        g = league.find_game(game, season)
        if not g:
            await inter.response.send_message(f"No game called **{game}**.", ephemeral=True)
            return
        a, b = g["sides"]
        e = discord.Embed(title=f"{g['label']}: {a['team']} {a['pts']}–{b['pts']} {b['team']}", color=ORANGE, url=site or None)
        for side in (a, b):
            rows = [f"**{p['p']}** {p['pts']}/{p['reb']}/{p['ast']} · {p['fg']} FG · {p['tp']} 3P" for p in side["players"]]
            e.add_field(name=side["team"], value="\n".join(rows), inline=False)
        await inter.response.send_message(embed=e)

    @tree.command(name="awards", description="Season awards", guild=guild)
    @app_commands.autocomplete(season=season_autocomplete)
    async def awards(inter: discord.Interaction, season: str | None = None):
        league.maybe_refresh()
        s = season or league.current
        aw = league.season(s).get("awards", [])
        if not aw and season is None and s == league.current and len(league.seasons()) > 1:
            s = league.seasons()[-2]
            aw = league.season(s).get("awards", [])
        e = discord.Embed(title=f"Season {s} awards", color=ORANGE, url=site or None)
        if not aw:
            e.description = "No posted awards for this season yet."
        for a in aw:
            e.add_field(name=a["award"], value=a.get("team") or ", ".join(a.get("players") or []) or "Not awarded yet", inline=False)
        await inter.response.send_message(embed=e)

    async def team_autocomplete(_: discord.Interaction, current: str):
        league.maybe_refresh()
        teams = list(league.season(league.roster_season).get("rosters") or {})
        return [app_commands.Choice(name=t, value=t) for t in teams if current.lower() in t.lower()][:25]

    @tree.command(name="roster", description="A team's current roster", guild=guild)
    @app_commands.autocomplete(team=team_autocomplete)
    async def roster(inter: discord.Interaction, team: str):
        league.maybe_refresh()
        now = league.season(league.roster_season)
        r = (now.get("rosters") or {}).get(team)
        if not r:
            await inter.response.send_message(f"No team called **{team}**.", ephemeral=True)
            return
        cap = (now.get("captains") or {}).get(team)
        lines = [f"{'👑 ' if p == cap else '• '}{p}" for p in r]
        await inter.response.send_message(embed=discord.Embed(title=f"{team} · Season {league.roster_season}", description="\n".join(lines), color=ORANGE, url=site or None))

    @tree.command(name="site", description="Link to the full stats site", guild=guild)
    async def site_cmd(inter: discord.Interaction):
        await inter.response.send_message(site or "No site link configured.")

    async def missing_player(inter: discord.Interaction, player: str):
        await inter.response.send_message(f"Couldn't find a player called **{player}**.", ephemeral=True)

    @tree.command(name="me", description="Your personal statistics", guild=guild)
    async def me(inter: discord.Interaction):
        league.maybe_refresh()
        found = None
        if identity is not None:
            await identity.load()
            found = identity.gamertag(inter.user)
        if not found:
            names = [n for n in (getattr(inter.user, "display_name", None), getattr(inter.user, "global_name", None), inter.user.name) if n]
            found = next((league.resolve(n) for n in names if league.resolve(n)), None)
        if not found:
            await inter.response.send_message("I couldn't match your Discord name to a gamertag. Use /stats with your gamertag.", ephemeral=True)
            return
        await inter.response.send_message(embed=stats_embed(league, found, None, site))

    @tree.command(name="compare", description="Compare two players", guild=guild)
    @app_commands.autocomplete(player_a=player_autocomplete, player_b=player_autocomplete)
    async def compare(inter: discord.Interaction, player_a: str, player_b: str):
        league.maybe_refresh()
        a, b = league.resolve(player_a), league.resolve(player_b)
        if not a:
            await missing_player(inter, player_a)
            return
        if not b:
            await missing_player(inter, player_b)
            return
        await inter.response.send_message(embed=compare_embed(league, a, b, site))

    async def team_autocomplete_any(_: discord.Interaction, current: str):
        league.maybe_refresh()
        teams = sorted({t for s in league.seasons() for t in league.season(s).get("rosters", {})})
        return [app_commands.Choice(name=t, value=t) for t in teams if current.lower() in t.lower()][:25]

    @tree.command(name="scout", description="Opponent scouting report", guild=guild)
    @app_commands.autocomplete(team=team_autocomplete_any)
    async def scout(inter: discord.Interaction, team: str):
        league.maybe_refresh()
        report = scout_report(league, team)
        if not report:
            await inter.response.send_message(f"No team called **{team}**.", ephemeral=True)
            return
        await inter.response.send_message(embed=discord.Embed(title=f"Scout · {report['team']}", description=report["text"], color=ORANGE, url=site or None))

    @tree.command(name="trade", description="Simulate a trade against the posted contract sheets", guild=guild)
    @app_commands.describe(team_a="First team", players_a="Players leaving the first team, comma-separated", team_b="Second team", players_b="Players leaving the second team, comma-separated")
    @app_commands.autocomplete(team_a=team_autocomplete_any, team_b=team_autocomplete_any)
    async def trade(inter: discord.Interaction, team_a: str, players_a: str, team_b: str, players_b: str):
        league.maybe_refresh()
        result = simulate_trade(league, team_a, players_a, team_b, players_b)
        await inter.response.send_message(embed=discord.Embed(title="Trade check", description=result, color=ORANGE, url=site or None))

    @tree.command(name="value", description="Contract value from posted years and recent production", guild=guild)
    @app_commands.autocomplete(player=player_autocomplete)
    async def value(inter: discord.Interaction, player: str):
        league.maybe_refresh()
        name = league.resolve(player)
        if not name:
            await missing_player(inter, player)
            return
        await inter.response.send_message(embed=discord.Embed(title=f"Value · {name}", description=contract_value(league, name), color=ORANGE, url=site or None))

    @tree.command(name="rivalry", description="Head-to-head history between two players", guild=guild)
    @app_commands.autocomplete(player_a=player_autocomplete, player_b=player_autocomplete)
    async def rivalry(inter: discord.Interaction, player_a: str, player_b: str):
        league.maybe_refresh()
        a, b = league.resolve(player_a), league.resolve(player_b)
        if not a:
            await missing_player(inter, player_a)
            return
        if not b:
            await missing_player(inter, player_b)
            return
        await inter.response.send_message(embed=discord.Embed(title=f"{a} vs {b}", description=rivalry_text(league, a, b), color=ORANGE, url=site or None))

    @tree.command(name="receipts", description="Fact-check a claimed stat line", guild=guild)
    @app_commands.describe(player="Gamertag", stat="pts, reb, ast, stl, blk, or gp", claimed="The number someone claimed")
    @app_commands.choices(stat=[app_commands.Choice(name=k, value=k) for k in ("pts", "reb", "ast", "stl", "blk", "gp")])
    @app_commands.autocomplete(player=player_autocomplete)
    async def receipts(inter: discord.Interaction, player: str, stat: app_commands.Choice[str], claimed: float):
        league.maybe_refresh()
        name = league.resolve(player)
        if not name:
            await missing_player(inter, player)
            return
        await inter.response.send_message(embed=discord.Embed(title=f"Receipts · {name}", description=receipt_text(league, name, stat.value, claimed), color=ORANGE, url=site or None))

    @tree.command(name="legacy", description="All-time rankings", guild=guild)
    @app_commands.choices(stat=[app_commands.Choice(name=v[0], value=k) for k, v in STATS.items() if k in ("pts", "reb", "ast", "stl", "blk")])
    async def legacy(inter: discord.Interaction, stat: app_commands.Choice[str] | None = None):
        league.maybe_refresh()
        key = stat.value if stat else "pts"
        label = stat.name if stat else "Points"
        rows = career_leaders(league, key)
        desc = "\n".join(f"`{i}.` **{name}** {total:.0f}" for i, (name, total) in enumerate(rows, 1))
        await inter.response.send_message(embed=discord.Embed(title=f"All-time {label}", description=desc or "No career totals yet.", color=ORANGE, url=site or None))

    @tree.command(name="mvp", description="Award race update", guild=guild)
    async def mvp(inter: discord.Interaction):
        league.maybe_refresh()
        await inter.response.send_message(embed=discord.Embed(title="Award race", description=award_race(league), color=ORANGE, url=site or None))

    from . import rankings as R
    from . import front_office as FO

    def news_link(season: str, section: str) -> str | None:
        if not site:
            return None
        return f"{site.rstrip('/')}/#s{season}-league-news/{section}"

    @tree.command(name="powerrankings", description="Pact Network reconstructed power rankings", guild=guild)
    @app_commands.autocomplete(season=season_autocomplete)
    async def powerrankings(inter: discord.Interaction, season: str | None = None):
        league.maybe_refresh()
        board = R.build_board(league, season)
        url = news_link(board["season"], "rankings")
        if not board["started"]:
            await inter.response.send_message(embed=discord.Embed(title="Power Rankings", description=board["reason"], color=ORANGE, url=url))
            return
        lines = []
        for row in board["rows"]:
            arrow = "–" if not row["move"] else ("▲" + str(row["move"]) if row["move"] > 0 else "▼" + str(-row["move"]))
            lines.append(f"`{row['rank']}.` **{row['team']}** {row['record']} · {row['rating']} Elo · {arrow}")
        e = discord.Embed(title=f"Season {board['season']} Power Rankings", description="\n".join(lines), color=ORANGE, url=url)
        e.set_footer(text=board["reason"] + " Unofficial. Not standings, awards, or Legacy.")
        await inter.response.send_message(embed=e)

    @tree.command(name="stock", description="Stock Up / Stock Down with sample rules", guild=guild)
    @app_commands.autocomplete(season=season_autocomplete)
    async def stock_cmd(inter: discord.Interaction, season: str | None = None):
        league.maybe_refresh()
        board = R.stock_board(league, season)
        url = news_link(board["season"], "analysis")
        if not board["ready"]:
            await inter.response.send_message(embed=discord.Embed(title="Stock Up / Stock Down", description=board["reason"], color=ORANGE, url=url))
            return
        bits = []
        if board["up"]:
            bits.append("**Stock Up**\n" + "\n".join(f"• {x}" for x in board["up"]))
        if board["down"]:
            bits.append("**Stock Down**\n" + "\n".join(f"• {x}" for x in board["down"]))
        desc = "\n\n".join(bits) or "No trends under the 3-vs-prior-3 sample rule."
        e = discord.Embed(title=f"Season {board['season']} Stock", description=desc, color=ORANGE, url=url)
        e.set_footer(text=board["reason"] + " A one-game change is not a trend.")
        await inter.response.send_message(embed=e)

    @tree.command(name="outlook", description="Championship outlook from posted seeds and Elo", guild=guild)
    @app_commands.autocomplete(season=season_autocomplete)
    async def outlook_cmd(inter: discord.Interaction, season: str | None = None):
        league.maybe_refresh()
        board = R.outlook(league, season)
        url = news_link(board["season"], "analysis")
        if not board["available"]:
            await inter.response.send_message(embed=discord.Embed(title="Championship outlook", description=board["reason"], color=ORANGE, url=url))
            return
        lines = [f"`#{r['seed']}` **{r['team']}** {r['pct']:.1f}%" for r in board["rows"]]
        e = discord.Embed(title=f"Season {board['season']} championship outlook", description="\n".join(lines), color=ORANGE, url=url)
        e.set_footer(text=board["reason"])
        await inter.response.send_message(embed=e)

    @tree.command(name="gmrankings", description="Unofficial GM Power Rankings for the eight captains", guild=guild)
    @app_commands.autocomplete(season=season_autocomplete)
    async def gmrankings(inter: discord.Interaction, season: str | None = None):
        league.maybe_refresh()
        board = FO.build_board(league, season)
        url = news_link(board["season"], "office")
        e = discord.Embed(title=f"Season {board['season']} Front Office", description=FO.rankings_text(board)[:3900], color=ORANGE, url=url)
        await inter.response.send_message(embed=e)

    @tree.command(name="frontoffice", description="Front Office report card for a team", guild=guild)
    @app_commands.autocomplete(team=team_autocomplete_any, season=season_autocomplete)
    async def frontoffice(inter: discord.Interaction, team: str, season: str | None = None):
        league.maybe_refresh()
        board = FO.build_board(league, season)
        card = FO.card_for_team(board, team)
        url = news_link(board["season"], "office")
        if not card:
            await inter.response.send_message(embed=discord.Embed(title="Front Office", description=board["reason"] if board.get("unavailable") else f"No posted captain desk for **{team}**.", color=ORANGE, url=url))
            return
        e = discord.Embed(title=f"Front Office · {card['team']}", description=FO.office_text(card, board)[:3900], color=ORANGE, url=url)
        await inter.response.send_message(embed=e)


def _season_for_stats(league: League) -> str:
    season = league.current
    if league.season(season).get("players"):
        return season
    seasons = league.seasons()
    return seasons[-2] if len(seasons) > 1 else season


def compare_embed(league: League, a: str, b: str, site: str) -> discord.Embed:
    season = _season_for_stats(league)
    e = discord.Embed(title=f"{a} vs {b}", description=f"Season {season} regular season", color=ORANGE, url=site or None)
    for name in (a, b):
        line = league.player_line(name, season)
        if not line:
            e.add_field(name=name, value="No stats yet.", inline=True)
            continue
        e.add_field(
            name=name,
            value=(f"{line['gp']} GP\n{fmt(line['pts'])} pts · {fmt(line['reb'])} reb · {fmt(line['ast'])} ast\n"
                   f"FG {fmt(line['fg'], True)} · grade {line['grd']}"),
            inline=True,
        )
    return e


def scout_report(league: League, team: str) -> dict | None:
    season = _season_for_stats(league)
    upcoming = league.seasons()[-1]
    sheet = _sheet(league, team) if league.raw.get("contracts_s4") and not league.season(upcoming).get("players") else None
    if sheet:
        match = sheet["team"]
        players = [row[1] for row in sheet.get("rows", []) if _active(row) and row[1]]
    else:
        rosters = league.season(season).get("rosters") or league.season().get("rosters") or {}
        match = next((name for name in rosters if name.lower() == team.lower()), None)
        if not match:
            return None
        players = rosters[match]
    rows = []
    for player in players:
        line = league.player_line(player, season)
        if line:
            rows.append(line)
    rows.sort(key=lambda p: p.get("pts") or 0, reverse=True)
    if not rows:
        text = "No box scores for this roster yet."
    else:
        text = "\n".join(f"**{p['player']}** {fmt(p['pts'])} pts · {fmt(p['reb'])} reb · {fmt(p['ast'])} ast · grade {p['grd']}" for p in rows[:6])
    return {"team": match, "text": text}


def _books(league: League) -> list:
    return league.raw.get("contracts_s4") or league.raw.get("contracts") or []


def _sheet(league: League, team: str) -> dict | None:
    return next((book for book in _books(league) if str(book.get("team", "")).lower() == team.lower()), None)


def _years(text: str | None) -> int | None:
    if not text:
        return None
    left = re.search(r"\((\d+)\s*left\)", text, re.I)
    if left:
        return int(left.group(1))
    match = re.search(r"(\d+)\s*yrs?", text, re.I)
    return int(match.group(1)) if match else None


def _remaining(row: list) -> int | None:
    posted = row[3] if len(row) > 3 else None
    return _years(posted) or _years(row[2] if len(row) > 2 else None)


def _active(row: list) -> bool:
    deal = str(row[2] if len(row) > 2 else "")
    if re.match(r"(traded|released|expired)\b", deal, re.I):
        return False
    return bool(row[1] or row[0]) and _remaining(row) is not None


def _label(row: list) -> str:
    return row[1] or row[0]


def _names(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


def _find_row(league: League, rows: list, query: str) -> list | None:
    wanted = {query.lower()}
    resolved = league.resolve(query)
    if resolved:
        wanted.add(resolved.lower())
    for row in rows:
        labels = [str(part).lower() for part in (row[0], row[1]) if part]
        if wanted & set(labels):
            return row
    return None


def simulate_trade(league: League, team_a: str, players_a: str, team_b: str, players_b: str) -> str:
    sheet_a, sheet_b = _sheet(league, team_a), _sheet(league, team_b)
    if not sheet_a or not sheet_b:
        return "Both teams need a posted contract sheet."
    active_a = [row for row in sheet_a.get("rows", []) if _active(row)]
    active_b = [row for row in sheet_b.get("rows", []) if _active(row)]
    outgoing_a, outgoing_b, problems = [], [], []
    for query in _names(players_a):
        row = _find_row(league, active_a, query)
        if not row:
            problems.append(f"{query} is not on {sheet_a['team']}.")
        else:
            outgoing_a.append(row)
    for query in _names(players_b):
        row = _find_row(league, active_b, query)
        if not row:
            problems.append(f"{query} is not on {sheet_b['team']}.")
        else:
            outgoing_b.append(row)
    if problems:
        return "\n".join(problems)
    if not outgoing_a and not outgoing_b:
        return "Name at least one player to trade."
    next_a = [row for row in active_a if row not in outgoing_a] + outgoing_b
    next_b = [row for row in active_b if row not in outgoing_b] + outgoing_a
    notes = []
    for row in outgoing_a + outgoing_b:
        if re.search(r"\bNTC\b", str(row[2]), re.I):
            notes.append(f"{_label(row)} has a no-trade clause.")
    for team, roster, cap in (
        (sheet_a["team"], next_a, sheet_a.get("cap")),
        (sheet_b["team"], next_b, sheet_b.get("cap")),
    ):
        if not ROSTER_MIN <= len(roster) <= ROSTER_MAX:
            notes.append(f"{team} would have {len(roster)} players besides the captain. Rosters must stay between {ROSTER_MIN} and {ROSTER_MAX}.")
        used = sum(_remaining(row) or 0 for row in roster)
        if cap is not None and used > cap:
            notes.append(f"{team} would use {used} of {cap} tokens.")
    if not notes:
        notes.append("Roster size and token totals fit the posted sheets. Option and starter limits still need a commissioner check.")
    return "\n".join(notes)


def contract_value(league: League, name: str) -> str:
    from . import front_office as FO
    board = FO.build_board(league, None)
    if board.get("unavailable") and board["season"] == "4" and FO.database_moves_enabled():
        return "Contract value unavailable. " + board["reason"]
    hit = FO.player_value(board, name)
    sheet = next((book for book in _books(league) for row in book.get("rows", []) if _active(row) and name in (row[0], row[1])), None)
    row = next((row for row in (sheet or {}).get("rows", []) if _active(row) and name in (row[0], row[1])), None)
    season = _season_for_stats(league)
    line = league.player_line(name, season)
    if hit:
        window = "prior-season Game Score" if hit["window"] == "prior" else f"Season {board['season']} Game Score"
        bits = [f"{hit['team']} · qualified value {hit['perYear']:.2f} {window} per remaining year ({hit['years']} yr, {hit['gp']} GP)."]
        bits.append("Unknown players, unresolved years, and bench refunds are not graded.")
        if line:
            bits.append(f"Season {season} line: {fmt(line.get('pts'))} pts, {fmt(line.get('reb'))} reb, {fmt(line.get('ast'))} ast.")
        return "\n".join(bits)
    if not row:
        deal = "No posted Season 4 contract."
    else:
        deal = f"{sheet['team']} · {row[2]}"
    if not line:
        return f"{deal}\nNo qualified value. Need a verified gamertag, posted years, and {FO.VALUE_MIN_GP}+ games in the production window."
    return f"{deal}\nSeason {season}: {fmt(line['pts'])} pts, {fmt(line['reb'])} reb, {fmt(line['ast'])} ast, grade {line['grd']}.\nUnofficial Front Office value was not graded."


def rivalry_text(league: League, a: str, b: str) -> str:
    wins = {a: 0, b: 0}
    games = 0
    for season in league.seasons():
        for game in league.games(season):
            sides = game.get("sides") or []
            if len(sides) != 2:
                continue
            names = [{p["p"] for p in side.get("players", [])} for side in sides]
            if a in names[0] and b in names[1]:
                left, right = 0, 1
            elif a in names[1] and b in names[0]:
                left, right = 1, 0
            else:
                continue
            games += 1
            if sides[left].get("pts", 0) > sides[right].get("pts", 0):
                wins[a] += 1
            elif sides[right].get("pts", 0) > sides[left].get("pts", 0):
                wins[b] += 1
    if not games:
        return "They have not appeared on opposite sides of a recorded game."
    return f"{games} games on opposite sides.\n**{a}** {wins[a]} · **{b}** {wins[b]}."


def receipt_text(league: League, name: str, stat: str, claimed: float) -> str:
    season = _season_for_stats(league)
    line = league.player_line(name, season)
    if not line or line.get(stat) is None:
        return f"No Season {season} {stat} line for {name}."
    actual = line[stat]
    if abs(actual - claimed) < 0.05:
        return f"Season {season} {stat} is **{fmt(actual)}**. That claim matches."
    return f"Season {season} {stat} is **{fmt(actual)}**, not {claimed:g}."


def career_leaders(league: League, stat: str, n: int = 10) -> list[tuple[str, float]]:
    totals: dict[str, float] = {}
    for season in league.seasons():
        for line in league.season(season).get("players", []):
            if line.get(stat) is None or not line.get("gp"):
                continue
            totals[line["player"]] = totals.get(line["player"], 0) + line[stat] * line["gp"]
    return sorted(totals.items(), key=lambda item: item[1], reverse=True)[:n]


def award_race(league: League) -> str:
    season = league.current
    awards = league.season(season).get("awards") or []
    if awards:
        return "\n".join(f"**{a['award']}**: {a.get('team') or ', '.join(a.get('players') or [])}" for a in awards)
    season = _season_for_stats(league)
    need = league.qualify(season)
    pool = [p for p in league.season(season).get("players", []) if p.get("gp", 0) >= need and p.get("gs") is not None]
    leaders = sorted(pool, key=lambda p: p["gs"], reverse=True)[:5]
    if not leaders:
        return "No qualified players yet, and this season's awards are not posted."
    lines = [f"Season {season} awards are not posted. Game Score leaders:"]
    lines += [f"`{i}.` **{p['player']}** {fmt(p['gs'])} · {p['team']}" for i, p in enumerate(leaders, 1)]
    return "\n".join(lines)


