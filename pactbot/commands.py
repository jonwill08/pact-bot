"""Slash commands for the league: /stats, /standings, /leaders, /boxscore, /awards, /roster, /site."""
from __future__ import annotations

import discord
from discord import app_commands

from .data import STATS, League

ORANGE = 0xC79A00


def fmt(v, pct=False):
    if v is None:
        return "–"
    return f"{v:.1f}%" if pct else f"{v:.1f}"


def season_choice(league: League) -> list[app_commands.Choice[str]]:
    return [app_commands.Choice(name=f"Season {s}", value=s) for s in league.seasons()]


def stats_embed(league: League, name: str, season: str | None, site: str) -> discord.Embed:
    s = season or league.current
    reg = league.player_line(name, s)
    po = league.player_line(name, s, playoffs=True)
    if not reg and not po and s == league.current and len(league.seasons()) > 1:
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


def setup(tree: app_commands.CommandTree, league: League, guild: discord.Object, site: str) -> None:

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
        e = discord.Embed(title=f"{league.name} · Season {s} standings", description="\n".join(lines) or "No teams yet.", color=ORANGE, url=site or None)
        if champ := league.season(s).get("champion"):
            e.set_footer(text=f"🏆 Champions: {champ}")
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
        if not aw and s == league.current and len(league.seasons()) > 1:
            s = league.seasons()[-2]
            aw = league.season(s).get("awards", [])
        e = discord.Embed(title=f"Season {s} awards", color=ORANGE, url=site or None)
        for a in aw:
            e.add_field(name=a["award"], value=a.get("team") or ", ".join(a["players"]), inline=False)
        await inter.response.send_message(embed=e)

    async def team_autocomplete(_: discord.Interaction, current: str):
        league.maybe_refresh()
        teams = list(league.season().get("rosters", {}))
        return [app_commands.Choice(name=t, value=t) for t in teams if current.lower() in t.lower()][:25]

    @tree.command(name="roster", description="A team's current roster", guild=guild)
    @app_commands.autocomplete(team=team_autocomplete)
    async def roster(inter: discord.Interaction, team: str):
        league.maybe_refresh()
        r = league.season().get("rosters", {}).get(team)
        if not r:
            await inter.response.send_message(f"No team called **{team}**.", ephemeral=True)
            return
        cap = league.season().get("captains", {}).get(team)
        lines = [f"{'👑 ' if p == cap else '• '}{p}" for p in r]
        await inter.response.send_message(embed=discord.Embed(title=f"{team} · Season {league.current}", description="\n".join(lines), color=ORANGE, url=site or None))

    @tree.command(name="site", description="Link to the full stats site", guild=guild)
    async def site_cmd(inter: discord.Interaction):
        await inter.response.send_message(site or "No site link configured.")
