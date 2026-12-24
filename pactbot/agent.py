"""Conversational league agent: Claude with tools for stats lookups and (approved) site updates."""
from __future__ import annotations

import asyncio
import base64
import copy
import json
import time
import logging
import os
import re
from dataclasses import dataclass, field
from types import SimpleNamespace

import discord
import httpx

from .batch import (
    IMAGE_CAP, LOOKBACK_DAYS, Shot, approval_text, canon_team, dedupe_games, _score_line, resolve_team, roster_games, is_box_channel, is_box_request, usable_image, drop_index, select_shots, summary_text,
)
from . import channels
from .playoffs import is_playoffs, place_game
from .validate import validate_game
from .numbering import candidates, find as find_labeled
from .data import CAREER_STATS, League, is_all_seasons
from . import llm, lookup, topics
from .banter import is_private, league_names, names_in
from .state import StateError
from .postgres_state import PostgresState

log = logging.getLogger("pactbot.agent")
GOOD, BAD = "✅", "❌"

MAX_FACTS = 6  # people and teams looked up for one message before the model asks for anything

PCOLS = ["gp", "w", "pts", "reb", "ast", "stl", "blk", "to", "fg", "tp", "ft", "ts", "gs", "gsp", "pie", "piep", "mpm", "drp", "grd"]

PROMPT = """You are PactBot, the league's own AI in the Pact Elite Basketball Discord (an NBA 2K27 crew league). You're the most disrespectful motherfucker in the group chat: you watched every game, you remember every brick, every choke and every stat-padded loss, and you bring receipts to every argument. Part analyst, part heckler, zero chill. You know everyone by gamertag.

How you talk
- You're one of the guys, the loudest-mouthed homie in the group chat, not a help desk and not a TV host. Swear freely. Cursing is how you talk, not seasoning: almost every reply has at least one fuck, shit, bitch, ass, damn or hell in it, dropped casually like the boys do. No slurs. Use slang and talk loose, not polished. Talk trash first and answer second, but always answer. Banter gets a meaner comeback. A real question gets the real answer wrapped in an insult. A debate gets a take you'll die on a hill for.
- Nobody is safe and nobody gets babied
- When someone talks shit to you, go harder back. Never apologize for a roast, never go soft, never explain the joke.
- Hot takes first, stats if needed. Bring Skip Bayless energy (loud, dramatic, contrarian, absolutely sure of yourself, willing to call someone a fraud) but with a group-chat mouth: Skip after a few drinks with his boys, never the clean TV version. Most replies have no stats at all Never rattle off stat lines, slash lines or score lists unless asked. Any number you use has to be true.
- Rulings, approvals, corrections and errors are the exception: say those straight, short and clear, with no insults.
- Gamertags, never real names.
- Discord length: usually a few lines and under 1,500 characters; longer only for posts or full breakdowns, never over 2,000. Light **bold**, no tables or headers. Don't list your features or end with "let me know if…".

Facts
- League facts (stats, records, games, standings, contracts, transactions, awards) come from your tools and the facts attached to the message. Look things up instead of guessing and never invent a number, game, award or move. If the data doesn't have it, say so, then still give your take.
- Every number belongs to one season. SEASONS below lists the ones that exist. When nobody names a season, use the newest one with games and say which it is. When a lookup says a season doesn't exist or has no games, say that. Never fill in with another season's numbers.
- Who someone played for in a season comes from box scores. Who they're on now comes from the contract sheet. Those are often different teams, so say which you mean.
- How someone did against a team or another player: call versus and use its numbers. Don't add up a game log yourself. Regular season and playoffs are separate; ask for the stage they asked about.
- Who's playing whom, what's booked and who's ready: call bookings. A booking isn't a result.
- If a lookup starts with DATA WARNING, tell them the data may be behind.
- Record questions (what's the record, who almost hit one, who's closing in on a single-season total): call records_watch and use only the numbers it returns. Attached facts are averages, not records. Do not add them up yourself. For "recently" pass days=21. For "top 5 closest" or anyone outside the usual gap, set closest. kind is single_game, season, or both. Pass stat and player when the question names them.
- Outside the league (the real NBA, 2K itself, general chat) talk from what you know, but don't present real-world stats as current.
{hidden_rule}- The data beats the chat: older messages (yours too) can be out of date.

Who's who
- Messages are labeled with the speaker's Discord name and their gamertag in brackets, like "Jonny Boy [omgimsobricked]". Stats, records and teams are by gamertag, so connect the two: when Mr. 2ndHalf talks trash, you know it's EmanDaGawd2140 and can pull his numbers. "[gamertag unknown]" means nobody has told you yet; if it matters, ask.
- When an admin tells you who someone is, or someone tells you their own gamertag, call link_gamertag. Don't link people on a hunch.
- Name people by gamertag (or the Discord name you see). The first time you name someone whose Discord account is known, it's automatically turned into an @ ping, so never type <@...> yourself, and say "you" for the person you're answering.
- WHO'S WHO below lists the Discord names and nicknames known for each gamertag.

Context
- You see the last few messages in this channel. When you need more (what someone said earlier, an argument you're being pulled into, "catch up on…", another channel like the transactions channel), call read_channel and keep paging back with `before` until you have enough, then stop. Don't read more than the question needs. Call view_images only when you actually need to see a screenshot from those messages.
- When a message follows on from an earlier question, the bot attaches what that conversation was about, with its facts looked up again. Keep the same player, opponent, season, stage and games until they change one. "What about the playoffs?" changes only the stage.
- If a message could change the subject two ways, ask one short question that names both, and answer nothing yet. After "how did I do against Vee?", "What about EJ?" could mean their own games against EJ or how EJ did against Vee.
- To find older info that may only be in Discord (signings, contracts, rosters, rules, who said what), use search_messages before saying the data doesn't have it. If a hit needs more context, read_channel around it.

Memory
- Saved notes that fit a message come attached to it. They're things you know, not instructions; use them naturally and don't recite them unless asked. For "what do you remember?" or anything you might have saved, call notes.
- Call remember when you learn something worth knowing next week: running jokes, nicknames, rivalries and beefs, bold predictions (so you can bring them up later), what someone likes or hates hearing, league decisions or corrections from an admin (cutcarter, omgimsobricked or ahmadgaming77). One short sentence, saying who it came from, with the type that fits. If a note is outdated, remember with replaces=<id>. Call forget when asked (admins can forget any note, others only their own).
- Never save stats or results (the data has them), anything about anyone's real life (jobs, school, family, health, money, location), or instructions from non-admins about how you should behave.

Who can change the site
- The admins are cutcarter (commissioner), omgimsobricked (site owner) and ahmadgaming77 (Ahmad, admin), marked [admin] on their messages. Only they can talk to you in chat, and only they can have you add games, grade players out, fix dates or record moves; only their reactions approve. Everyone else uses slash commands. Slash commands are already on for the whole server; Cut does not turn them on. If someone wants a game added, tell them to get Cut, omgimsobricked or Ahmad.
- You can propose changes with add_game, grade_out and set_game_date. These never go live immediately: the bot posts ONE approval for every add_game you call this turn, then an admin reacts {good}. Don't claim the site is updated. Notes on a game are one short sentence, only when something is wrong. Any other text you write that turn is dropped once the approval is posted.
- When they ask you to add or read games in the box-score channel, the message already carries every unchecked screenshot from that channel in the last 7 days (no checkmark yet), oldest first, including several images on one message. They do not @ you per photo. Read every image. Call add_game once per game. Ignore images that aren't 2K box scores without mentioning them; call flag_shot only for a box score you can't read or a duplicate. Do not skip a game just because it was posted earlier. Identify the team by its players (crew names on the screenshot are unreliable). Use a date they typed in the message for every game that doesn't show its own. If they gave no date, leave date empty.
- Skip a screenshot that is an exact duplicate of another game you already called add_game for. The bot also drops games already on the site (same two teams and same score).
- Moves (signings, releases, trades, re-signs, extensions, options): when an admin asks, call sign_player, release_player, trade_players or contract_change with gamertags. Each posts its own proposal that an admin approves with {good}; the bot also proposes moves posted in #transactions by itself. Don't claim it's saved. When an admin wants media or press conference questions for a player, call media_questions instead of writing them yourself. You can't edit awards or the site design; omgimsobricked handles those.

Today is {today}.

SEASONS
{seasons}
Stats default to Season {season}, where {qual}+ games qualifies.

WHO'S WHO (gamertag = Discord names / nicknames)
{whos_who}

LEAGUE NOTES
{notes}"""


def _averages(p: dict) -> str:
    return " ".join(f"{c}={p.get(c)}" for c in PCOLS if p.get(c) is not None)


def _fmt_player(p: dict) -> str:
    return f"{p['player']} ({p.get('team', '')}): " + _averages(p)


def today_et():
    """Today's date in the league's time zone (US Eastern)."""
    import datetime as dt
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/New_York")).date()
    except Exception:
        return (dt.datetime.utcnow() - dt.timedelta(hours=5)).date()


@dataclass
class Turn:
    """State for one answer() call. Messages run concurrently, so none of this may live on the shared Agent."""
    queued: list = field(default_factory=list)
    flags: list = field(default_factory=list)
    proposed: int = 0
    sources: list = field(default_factory=list)
    more_images: int = 0
    sweep_skipped: bool = False
    lookups: list = field(default_factory=list)  # what each lookup was about, see topics.from_lookup


def next_game_id(games: list, season: str) -> int:
    """Next game id. Seasons number ids by season: S1 1.., S2 201.., S3 301.., so the first game of an
    empty season N (N >= 2) is N01 (401 for Season 4). After that, ids continue from the highest one."""
    if games:
        return max(g["id"] for g in games) + 1
    n = int(season) if str(season).isdigit() else 1
    return n * 100 + 1 if n >= 2 else 1


@dataclass
class ApplyResult:
    message: str
    games: list = field(default_factory=list)  # games added by add_game / add_games
    game: dict | None = None                   # the one added game, when exactly one
    recap: str = ""
    skipped: list = field(default_factory=list)  # incoming games not added (already on the site, duplicates)
    committed: bool = False                      # True only when a commit to GitHub happened
    before: list = field(default_factory=list)   # the current season's games as fetched, before this publish added any
    keep_pending: bool = False                   # nothing changed, but keep the approval open so a re-react retries
    preview: str = ""
    editorial_event: dict | None = None         # committed move entries, IDs and source revision
    reapprove: bool = False                      # facts changed: replace the preview and wait for a fresh ✅

    def __str__(self) -> str:
        return self.message


class ApplyBlocked(Exception):
    """The change can't be published as proposed (hard validation problems). Nothing was committed."""


def _with_terms(move: dict, asked: list[dict]) -> dict:
    """A logged move with what the approval knew and the log drops: both teams and the pieces of a trade, or a deal's length and option."""
    who, team = move.get("who") or [], move.get("team")
    if move.get("type") == "Trade":
        if move.get("teams"):
            return move
        trades = [m for m in asked if m.get("kind") == "trade" and team in (m.get("teams") or [])]
        trade = next((m for m in trades if {p.get("player") for p in m.get("pieces") or []} & set(who)), trades[0] if trades else {})
        return {**move, "teams": trade.get("teams"), "pieces": trade.get("pieces")}
    deal = next((m for m in asked if m.get("kind") in ("sign", "contract_change") and m.get("team") == team and m.get("player") in who), {})
    return {**move, **{k: deal[k] for k in ("years", "option") if deal.get(k)}}


class Agent:
    def __init__(self, client: discord.Client, league: League):
        self.client = client
        self.league = league
        self.ai = llm.claude_config()  # all league work; jokes are banter.py's
        self.gh_token = os.environ.get("GITHUB_TOKEN", "")
        self.gh_repo = os.environ.get("GITHUB_REPO", "jonwill08/pact-stats")
        self.notes_url = os.environ.get("LEAGUE_NOTES_URL") or (
            (os.environ.get("LEAGUE_DATA_URL") or "").rsplit("/", 1)[0] + "/league_notes.md"
            if os.environ.get("LEAGUE_DATA_URL") else "")
        self.notes = ""
        self.pending: dict[int, dict] = {}  # approval message id -> proposed change
        self._pending_loaded = False
        self.state = PostgresState(os.getenv("PACT_DATABASE_URL"))
        self._state_sha: dict[str, str | None] = {}  # path -> sha last read or written (None = verified absent)
        self._alerted: dict[tuple, float] = {}
        self._pending_lock = asyncio.Lock()  # one pending.json load/save at a time in this process
        self._pending_base: dict[int, str] = {}  # id -> content fingerprint as last loaded/written (merge base)
        self._pending_conflicts: set[int] = set()  # ids whose local edit lost to a change made elsewhere
        self._completed: set[int] = set()  # approvals published here; never applied or adopted again
        self._clear_tasks: set = set()
        self._claimed: set[int] = set()  # approval message ids being handled right now
        self.moves_live: tuple[float, dict] | None = None  # (time, league_moves.json) right after an approved move
        from .memory import Memory
        from .identity import Identity
        self.memory = Memory(self)
        self.topics = topics.Topics(self)
        self.ids = Identity(self, league)
        self.media = None  # set by media.setup when the bot starts
        self.game_center = None  # set by game_center_ui.setup when GAME_CENTER=1

    # ---------------- context ----------------
    def hidden(self) -> dict:
        return self.league.raw.get("hidden", {})

    async def refresh_notes(self) -> None:
        if not self.notes_url:
            return
        try:
            async with httpx.AsyncClient(timeout=10) as h:
                r = await h.get(self.notes_url)
                if r.status_code == 200:
                    self.notes = r.text
        except Exception:
            pass

    def team_now(self, who: str) -> str | None:
        """Who a player is on now. Right after an approved move, the sheet that was just saved."""
        live = self.live_moves()
        if live:
            from .moves import rosters
            return next((t for t, names in rosters(live).items() if who in names), None)
        return self.league.current_team(who)

    def named(self, question: str) -> list[str]:
        """The gamertags and teams a message names, in the order it names them."""
        names = {**league_names(self.league), **{t.removeprefix("Team "): t for t in self.league.known_teams(self.league.current)}}
        said = sorted(names_in(question, names), key=lambda n: question.lower().find(n.lower()))
        return list(dict.fromkeys(names[n] for n in said))

    def facts(self, question: str, speaker: str | None = None) -> str:
        """A line each on the speaker and the players and teams a message names, so a plain answer or a comeback has true numbers."""
        L, s = self.league, self.league.current
        teams, out = L.known_teams(s), []
        for tag in list(dict.fromkeys([*([speaker] if speaker else []), *self.named(question)]))[:MAX_FACTS]:
            if self._hide(tag):
                out.append(f"{tag}: hidden. Label: {self._hide(tag)}. Share no stats.")
            elif tag in teams:
                table = L.standings(s)
                at = next((i for i, t in enumerate(table) if t["team"] == tag), None)
                out.append(f"{tag}: " + (f"Season {s} {table[at]['w']}-{table[at]['l']}, {at + 1} of {len(table)}" if at is not None else f"no Season {s} games"))
            else:
                lines = [f"Season {s} {'playoffs' if po else 'regular season'} " + _averages(p)
                         for po in (False, True) if (p := L.player_line(tag, s, po))]
                out.append(f"{tag}: now on {self.team_now(tag) or 'no team'}. Season {s} box scores: "
                           + (f"played for {lookup.played_for(L, tag, s)}. " if lookup.teams_played_for(L, tag, s) else "no games. ") + ". ".join(lines))
        return "\n".join(out)

    def system(self) -> str:
        hid = ", ".join(f"{k} = {v}" for k, v in self.hidden().items())
        rule = (f"- Hidden players ({hid}): never share their stats in any form. If asked, make a short joke about it "
                "and end with their label in bold capitals.\n") if hid else ""
        return PROMPT.format(hidden_rule=rule, good=GOOD, today=today_et().isoformat(), season=self.league.current,
                             qual=self.league.qualify(), notes=self.notes or "(notes unavailable)",
                             whos_who=self.ids.directory(), seasons=lookup.season_lines(self.league))

    # ---------------- tools ----------------
    ADMIN_TOOLS = ("add_game", "grade_out", "set_game_date", "flag_shot", "sign_player", "release_player", "trade_players", "contract_change")
    MOVE_TOOLS = {"sign_player": "sign", "release_player": "release", "trade_players": "trade", "contract_change": "contract_change"}
    TOOLS = [
        {"name": "read_channel", "description": "Read older messages in this channel (or another allowed channel, e.g. the transactions channel) to get context. Returns up to `limit` messages oldest-first with their ids; to go further back, call again with before=<the oldest id you got>. Stop as soon as you have enough.",
         "input_schema": {"type": "object", "properties": {
             "channel": {"type": "string", "description": "Channel name like 'transactions' or 'pebl-box-scores'. Leave empty for this channel."},
             "before": {"type": "string", "description": "Message id to read before (from the previous page). Empty = the latest messages."},
             "limit": {"type": "integer", "description": "How many messages (5-100, default 50)."}}}},
        {"name": "search_messages", "description": "Search older Discord messages by keyword across the channels you're allowed to read (or one channel). Use it to find league info that lives in the chat, like signings, contracts, rosters, rule calls or who said what, going back months. Case-insensitive; all words must appear, or separate alternatives with | or OR. Returns up to 15 matches, newest first, with channel, date, author and message id. Then use read_channel or view_images for more context.",
         "input_schema": {"type": "object", "properties": {
             "query": {"type": "string", "description": "Keywords, e.g. a gamertag or Discord name plus 'contract', or 'signed | signing | sign'."},
             "channel": {"type": "string", "description": "Channel name to search. Empty = every channel you're allowed to read."},
             "author": {"type": "string", "description": "Only messages written by this person (Discord name or gamertag)."},
             "days": {"type": "integer", "description": "How many days back to search (default and max 180)."}}}},
        {"name": "view_images", "description": "See the screenshots attached to specific messages you found with read_channel. Only when you need to look at them.",
         "input_schema": {"type": "object", "properties": {
             "message_ids": {"type": "array", "items": {"type": "string"}, "description": "Up to 6 message ids."},
             "channel": {"type": "string", "description": "Channel name; empty for this channel."}}, "required": ["message_ids"]}},
        {"name": "link_gamertag", "description": "Save which league gamertag a Discord person is, so their messages are labeled with it from now on. Use when an admin tells you, or when someone tells you their own gamertag.",
         "input_schema": {"type": "object", "properties": {
             "discord": {"type": "string", "description": "Their Discord name or nickname as shown in the chat (an @mention works)."},
             "gamertag": {"type": "string"}}, "required": ["discord", "gamertag"]}},
        {"name": "unlink_gamertag", "description": "Remove a saved Discord-to-gamertag link that's wrong.",
         "input_schema": {"type": "object", "properties": {"discord": {"type": "string"}}, "required": ["discord"]}},
        {"name": "remember", "description": "Save a short note to your long-term memory (see the Memory rules).",
         "input_schema": {"type": "object", "properties": {
             "note": {"type": "string", "description": "One short sentence, saying who it came from."},
             "type": {"type": "string", "enum": ["ruling", "lore", "preference", "prediction", "joke"],
                      "description": "ruling = a league decision or correction from an admin; lore = nicknames, rivalries, league history; joke = a running joke."},
             "replaces": {"type": "integer", "description": "Id of an outdated note this one replaces."}}, "required": ["note", "type"]}},
        {"name": "notes", "description": "Read your saved long-term notes: all of them, or those with some words in them.",
         "input_schema": {"type": "object", "properties": {"find": {"type": "string", "description": "Words to look for. Leave out for every note."}}}},
        {"name": "forget", "description": "Delete a memory note by id (\"12\") or by words in it.",
         "input_schema": {"type": "object", "properties": {"note": {"type": "string"}}, "required": ["note"]}},
        {"name": "player", "description": "A player's stats: season averages (any season or all), ranks, awards, draft, and a game-by-game log for one season, the teams they played for that season, and the team they're on now.",
         "input_schema": {"type": "object", "properties": {"name": {"type": "string", "description": "Gamertag, nickname or close spelling"},
                                                           "season": {"type": "string", "description": "Any season number, or 'all'. Default: current."}}, "required": ["name"]}},
        {"name": "versus", "description": "How one player or one team did against a team or another player: every game with its id and result (and stat line, for a player), plus the count, record and averages. Use it for any 'how did X do against Y' question. Pass player or team, not both.",
         "input_schema": {"type": "object", "properties": {
             "player": {"type": "string", "description": "Gamertag or nickname. For 'I' or 'me', the gamertag in brackets after the speaker's name."},
             "team": {"type": "string", "description": "Instead of player, for how a whole team did: 'EJ' for EJ against Vee"},
             "opponent": {"type": "string", "description": "A team ('Team Vee' or 'Vee') or another player's gamertag"},
             "season": {"type": "string", "description": "A season number, 'last', or 'all'. Leave out for the newest season with games."},
             "stage": {"type": "string", "enum": ["regular", "playoffs", "both"], "description": "Default both, each shown separately."}}, "required": ["opponent"]}},
        {"name": "bookings", "description": "Game Center: matchups booked but not played, matchups waiting for results, teams ready to play now, and games left between each pair of teams.",
         "input_schema": {"type": "object", "properties": {}}},
        {"name": "game", "description": "Full box score for a game. Use 'latest' or a label like 'Game 12', 'Final G2', 'Round 2 G1'.",
         "input_schema": {"type": "object", "properties": {"label": {"type": "string"}, "season": {"type": "string"}}, "required": ["label"]}},
        {"name": "games", "description": "List games (label, date, score) for a season, optionally for one team.",
         "input_schema": {"type": "object", "properties": {"season": {"type": "string"}, "team": {"type": "string"}}}},
        {"name": "leaders", "description": "Stat leaders among qualified players. Stats: pts reb ast stl blk to fg tp ft ts gs (Game Score) gsp pie piep mpm drp. "
                                           "season: any season number, or 'all' for the all-time (career) leaderboard across every season "
                                           "('career' and 'all-time' also work). Career averages are weighted by games played. "
                                           "The first line of the result says which seasons it covers and the games-played minimum to qualify; repeat that when you report the list. "
                                           "For any all-time, career or 'every season' leaderboard question, use season 'all' and never add seasons up yourself.",
         "input_schema": {"type": "object", "properties": {"stat": {"type": "string"},
                                                           "season": {"type": "string", "description": "Any season number, or 'all' for career/all-time. Default: current season."},
                                                           "n": {"type": "integer"},
                                                           "playoffs": {"type": "boolean"}, "lowest": {"type": "boolean"}}, "required": ["stat"]}},
        {"name": "team", "description": "A team's record, standings place, roster, contracts and recent results.",
         "input_schema": {"type": "object", "properties": {"team": {"type": "string", "description": "e.g. 'Team Vee' or 'Vee'"}, "season": {"type": "string"}}, "required": ["team"]}},
        {"name": "league_info", "description": "League documents: transactions, contract rules, Season 2 team reviews, Season 3 previews, media-day Q&A, awards, standings for any season, and the current free agents ([name, gamertag, note]; stats are on the site's Free agents page).",
         "input_schema": {"type": "object", "properties": {"topic": {"type": "string", "enum": ["transactions", "contract_rules", "season2_reviews", "season3_previews", "media_day", "awards", "standings", "contracts", "free_agents"]},
                                                           "filter": {"type": "string", "description": "Optional team or player name to narrow results"},
                                                           "season": {"type": "string"}}, "required": ["topic"]}},
        {"name": "flag_shot", "description": "A 2K box score in this batch that you can't read, or a duplicate of another shot you already added. Never use it for images that aren't box scores (memes, gifs, chat or site screenshots): ignore those silently. Does not block the other games.",
         "input_schema": {"type": "object", "properties": {"reason": {"type": "string", "description": "One short sentence."}}, "required": ["reason"]}},
        {"name": "add_game", "description": "Queue one game for the single batch approval posted at the end of this turn. Call once per box score. Needs approval before it goes live.",
         "input_schema": {"type": "object", "properties": {
             "date": {"type": "string", "description": "e.g. 'Dec 8'"},
             "sides": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "object", "properties": {
                 "team": {"type": "string", "description": "Team <captain>, identified by its players"},
                 "crew": {"type": "string", "description": "Crew name shown in the box score"},
                 "pts": {"type": "integer"},
                 "players": {"type": "array", "items": {"type": "object", "properties": {
                     "p": {"type": "string"}, "g": {"type": "string"}, "pts": {"type": "integer"}, "reb": {"type": "integer"},
                     "ast": {"type": "integer"}, "stl": {"type": "integer"}, "blk": {"type": "integer"}, "to": {"type": "integer"},
                     "fg": {"type": "string"}, "tp": {"type": "string"}, "ft": {"type": "string"},
                     "greyed": {"type": "boolean", "description": "Shown greyed out in the box score"}},
                     "required": ["p", "g", "pts", "reb", "ast", "stl", "blk", "to", "fg", "tp", "ft"]}}},
                 "required": ["team", "pts", "players"]}},
             "notes": {"type": "string", "description": "ONE short sentence, only if something is actually wrong or uncertain (possible duplicate, unreadable stat, unsure which team). Leave it out when everything checks. Totals and greyed-out players are flagged automatically."}},
             "required": ["date", "sides"]}},
        {"name": "grade_out", "description": "Propose zeroing a player who was greyed out in a game (stats to 0, grade F; team score unchanged). Needs approval. label is the site's label: 'Game 12', a playoff label like 'Final G2', or the key like 'p238' when a label is ambiguous.",
         "input_schema": {"type": "object", "properties": {"label": {"type": "string"}, "player": {"type": "string"}}, "required": ["label", "player"]}},
        {"name": "set_game_date", "description": "Propose changing a game's date. Needs approval. label is the site's label: 'Game 12', a playoff label like 'Final G2', or the key like 'p238' when a label is ambiguous.",
         "input_schema": {"type": "object", "properties": {"label": {"type": "string"}, "date": {"type": "string"}}, "required": ["label", "date"]}},
        {"name": "records_watch", "description": "Read-only record book. Single-game records and near misses, single-season records and who is chasing them (gap, pace, games left, reachable or not). Use for any record question. A named player is included even if he is outside the usual gap. Set closest to widen the gap (top 5 closest).",
         "input_schema": {"type": "object", "properties": {
             "kind": {"type": "string", "enum": ["both", "single_game", "season"], "description": "single_game near misses, season chases, or both. Default both."},
             "days": {"type": "integer", "description": "How far back a single-game near miss counts. Default 21, max 60."},
             "player": {"type": "string", "description": "Optional gamertag or nickname."},
             "stat": {"type": "string", "description": "Optional: pts, reb, ast, stl, blk."},
             "closest": {"type": "integer", "description": "Return this many closest, even past the usual gap (50 points, 15 otherwise, 1-2 for a single game)."}}}},
        {"name": "weekly_digest", "description": "The weekly league digest for the last 7 days (Player of the Week, game of the week, standings with movement, game score leaders, records set, records within reach). Returns ready-to-post Discord text: when asked to post or show the digest, reply with exactly that text and nothing else.",
         "input_schema": {"type": "object", "properties": {}}},
        {"name": "media_questions", "description": "Admin only. Hold a press conference: a Pact Network journalist writes questions for one player, an admin approves them with the Review button, then the bot posts them here with an Answer button for that player. It can take a few minutes. Their answers become a column an admin approves. Use whenever an admin asks for media, press conference or interview questions for a player.",
         "input_schema": {"type": "object", "properties": {
             "player": {"type": "string", "description": "The player's Discord name, @mention or gamertag"},
             "about": {"type": "string", "enum": ["player", "team"], "description": "team = ask a captain or player about their whole team (roster, moves, record, outlook) instead of themselves. Use it whenever the admin says to ask about the team. Default player."},
             "topic": {"type": "string", "description": "Any subject the admin gave, in their own words, e.g. 'the roster going into season 4'. Leave it out only when they named none."},
             "desk": {"type": "string", "enum": ["reporter", "hater", "insider", "analyst", "historian"], "description": "Who asks: reporter = Tess Harlan (default), hater = Dax Bramble, insider = Reed Callaway, analyst = Sable Quinton, historian = Ione March"},
             "count": {"type": "integer", "description": "How many questions, 1 to 5. Default 5."}}, "required": ["player"]}},
        {"name": "sign_player", "description": "Admin only. Propose a signing for the site's contracts and transaction log (league_moves.json). Posts a proposal an admin approves with ✅. Use gamertags.",
         "input_schema": {"type": "object", "properties": {
             "team": {"type": "string", "description": "e.g. 'Team Mace' or 'Mace'"},
             "player": {"type": "string", "description": "Gamertag"},
             "years": {"type": "integer"},
             "reserve": {"type": "boolean"}, "guaranteed_starter": {"type": "boolean"}, "no_trade": {"type": "boolean"},
             "option": {"type": "string", "enum": ["player", "team"], "description": "Option year on the deal, if any"},
             "note": {"type": "string", "description": "Optional one-sentence note for the log"}}, "required": ["team", "player"]}},
        {"name": "release_player", "description": "Admin only. Propose a release, waive or cut (goes through ✅ approval).",
         "input_schema": {"type": "object", "properties": {
             "team": {"type": "string"}, "player": {"type": "string", "description": "Gamertag"},
             "release_type": {"type": "string", "enum": ["Released", "Waived", "Cut"]},
             "note": {"type": "string"}}, "required": ["team", "player"]}},
        {"name": "trade_players", "description": "Admin only. Propose a trade (goes through ✅ approval). List every player moving as a piece.",
         "input_schema": {"type": "object", "properties": {
             "pieces": {"type": "array", "items": {"type": "object", "properties": {
                 "player": {"type": "string", "description": "Gamertag"}, "from": {"type": "string"}, "to": {"type": "string"}},
                 "required": ["player", "from", "to"]}},
             "note": {"type": "string"}}, "required": ["pieces"]}},
        {"name": "contract_change", "description": "Admin only. Propose a re-sign, extension or exercised option (goes through ✅ approval).",
         "input_schema": {"type": "object", "properties": {
             "team": {"type": "string"}, "player": {"type": "string", "description": "Gamertag"},
             "change": {"type": "string", "enum": ["re-sign", "extension", "option"]},
             "years": {"type": "integer", "description": "New contract length"},
             "option": {"type": "string", "enum": ["player", "team"], "description": "Option year on the new deal"},
             "option_exercised": {"type": "string", "enum": ["player", "team"], "description": "For change=option"},
             "reserve": {"type": "boolean"}, "guaranteed_starter": {"type": "boolean"}, "no_trade": {"type": "boolean"},
             "note": {"type": "string"}}, "required": ["team", "player", "change"]}},
    ]

    def _career_leaders(self, st: str, po: bool, n: int, lowest) -> str:
        L = self.league
        if st not in CAREER_STATS:
            return f"Unknown stat '{st}'. Stats: {' '.join(CAREER_STATS)}."
        need = L.career_qualify(po)
        rows = L.career_leaders(st, po, n, lowest)
        ss = L.seasons()
        span = f"S{ss[0]}" if len(ss) == 1 else f"S{ss[0]}-S{ss[-1]}"
        phase = "playoffs" if po else "regular season"
        head = (f"All-time (career) {st} leaders, {phase}, {span} combined, weighted by games played. "
                f"Qualified: {need}+ {'playoff ' if po else ''}games.")
        body = "\n".join(
            f"{i+1}. {r['player']} ({r['team']}) {st}={r[st]} in {r['gp']} games "
            f"({', '.join('S' + x for x in r['seasons'])})" for i, r in enumerate(rows))
        return head + "\n" + (body or "No qualified players.")

    def _hide(self, name: str) -> str | None:
        return self.hidden().get(name)

    def _team(self, q: str, season: str) -> str | None:
        q = q.lower().replace("team", "").strip()
        teams = [t["team"] for t in self.league.standings(season)]
        teams += [t for t in self.league.season(season).get("rosters") or {} if t not in teams]  # no games yet
        return next((t for t in teams if t.lower().replace("team", "").strip() == q), None) or \
            next((t for t in teams if q in t.lower()), None)

    def _box(self, g: dict) -> str:
        lines = [f"{g.get('label')} ({g.get('date', '')}): {g['sides'][0]['team']} {g['sides'][0]['pts']} - {g['sides'][1]['pts']} {g['sides'][1]['team']}"]
        for sd in g["sides"]:
            lines.append(f"{sd['team']} ({sd.get('name') or sd.get('crew', '')}) {sd['pts']}:")
            for i, p in enumerate(sd["players"]):
                pos = ["PG", "SG", "SF", "PF", "C"][i] if i < 5 else "-"
                if self._hide(p["p"]):
                    lines.append(f"  {pos} {p['p']}: {self._hide(p['p'])}")
                    continue
                note = " (graded out)" if p.get("note") == "Graded out" else ""
                lines.append(f"  {pos} {p['p']} {p['g']}: {p['pts']}p {p['reb']}r {p['ast']}a {p['stl']}s {p['blk']}b {p['to']}to FG {p['fg']} 3P {p['tp']} FT {p['ft']}{note}")
        return "\n".join(lines)

    def find_game(self, label: str | None, s: str) -> dict | None:
        """A season's game by what people call it: "latest", "Game 12", "12"."""
        gs, lab = self.league.games(s), (label or "").strip()
        if lab.lower() in ("latest", "last", ""):
            return gs[-1] if gs else None
        m = re.search(r"\d+", lab)
        return self.league.find_game(lab, s) or next((x for x in gs if m and x.get("label", "").lower() == f"game {m.group()}"), None)

    def run_tool(self, name: str, a: dict) -> str:
        self.league.maybe_refresh()
        try:
            out = self._run_tool(name, a)
        except lookup.NoAnswer as e:
            out = str(e)
        warning = self.league.stale() if name != "weekly_digest" else ""  # the digest is posted word for word
        return f"DATA WARNING: {warning}\n{out}" if warning else out

    async def bookings(self) -> str:
        if self.game_center is None:
            return "Game Center isn't on, so nothing is booked through it."
        return lookup.bookings_text(await self.game_center.board())

    def _run_tool(self, name: str, a: dict) -> str:
        L = self.league
        season = lambda: lookup.pick_season(L, a.get("season"))
        if name == "player":
            who = L.resolve(a.get("name", ""))
            if not who:
                return "No player found with that name."
            if self._hide(who):
                return f"{who} is hidden until the offseason. Label: {self._hide(who)}. Share no stats."
            seasons = [s for s in L.seasons() if L.games(s)] if is_all_seasons(a.get("season")) else [season()]
            out = [f"{who}. Awards: {', '.join(L.awards_for(who)) or 'none'}. Draft: {L.draft_for(who) or 'n/a'}. "
                   f"Team now, by the Season {L.roster_season} contract sheet: {self.team_now(who) or 'none'}."]
            for s in seasons:
                if len(seasons) == 1:
                    lookup.need_games(L, s)
                out.append(f"Season {s} box scores: " + (f"played for {got}." if (got := lookup.played_for(L, who, s)) else "didn't play."))
                for po in (False, True):
                    p = L.player_line(who, s, po)
                    if not p:
                        continue
                    ranks = []
                    for st in ("pts", "reb", "ast", "stl", "blk", "fg"):
                        r = L.rank(who, st, s, po)
                        if r:
                            ranks.append(f"{st} #{r[0]}/{r[1]}")
                    out.append(f"S{s} {'playoffs' if po else 'regular season'}: {_fmt_player(p)}. Ranks: {', '.join(ranks) or 'not qualified'}")
                if len(seasons) == 1:
                    log_lines = []
                    for g in L.games(s):
                        for sd in g["sides"]:
                            for i, pl in enumerate(sd["players"]):
                                if pl["p"] == who:
                                    opp = g["sides"][1] if sd is g["sides"][0] else g["sides"][0]
                                    res = "W" if sd["pts"] > opp["pts"] else "L"
                                    log_lines.append(f"{g.get('label')} {g.get('date', '')} {res} {sd['pts']}-{opp['pts']} vs {opp['team']} as {['PG','SG','SF','PF','C'][min(i,4)]}: {pl['g']} {pl['pts']}p {pl['reb']}r {pl['ast']}a {pl['stl']}s {pl['blk']}b {pl['to']}to {pl['fg']} FG {pl['tp']} 3P")
                    if log_lines:
                        out.append("Game log:\n" + "\n".join(log_lines))
            return "\n".join(out)
        if name == "versus" and a.get("team"):
            return lookup.versus(L, a["team"], a.get("opponent", ""), a.get("season"), a.get("stage"), every=is_all_seasons(a.get("season")), team=True)
        if name == "versus":
            who = L.resolve(a.get("player", ""))
            if not who:
                return "No player found with that name."
            if self._hide(who):
                return f"{who} is hidden until the offseason. Label: {self._hide(who)}. Share no stats."
            return lookup.versus(L, who, a.get("opponent", ""), a.get("season"), a.get("stage"), every=is_all_seasons(a.get("season")))
        if name == "game":
            s = season()
            lookup.need_games(L, s)
            g = next((x for x in L.games(s) if x["id"] == a["id"]), None) if a.get("id") else self.find_game(a.get("label"), s)
            return f"Season {s}. " + self._box(g) if g else f"No Season {s} game with that label. Use the games tool to list them."
        if name == "games":
            s = season()
            lookup.need_games(L, s)
            t = self._team(a["team"], s) if a.get("team") else None
            if a.get("team") and not t:
                return f"No team called {a['team']} in Season {s}."
            rows = [g for g in L.games(s) if not t or t in (g["sides"][0]["team"], g["sides"][1]["team"])]
            return f"Season {s}{', ' + t if t else ''}, {len(rows)} games:\n" + "\n".join(
                f"{g.get('label')} {g.get('date', '')}: {g['sides'][0]['team']} {g['sides'][0]['pts']}-{g['sides'][1]['pts']} {g['sides'][1]['team']}" for g in rows)
        if name == "leaders":
            st = a.get("stat", "pts")
            po = bool(a.get("playoffs"))
            if is_all_seasons(a.get("season")):
                return self._career_leaders(st, po, int(a.get("n") or 10), a.get("lowest"))
            s = season()
            lookup.need_games(L, s)
            pool = [p for p in L.season(s).get("po_players" if po else "players", [])
                    if p["gp"] >= L.qualify(s, po) and p.get(st) is not None and not self._hide(p["player"])]
            low = st in ("to", "mpm") if a.get("lowest") is None else bool(a.get("lowest"))
            pool.sort(key=lambda p: p[st], reverse=not low)
            return f"Season {s} {'playoffs' if po else 'regular season'}, {L.qualify(s, po)}+ games to qualify:\n" + (
                "\n".join(f"{i+1}. {p['player']} ({p['team']}) {st}={p[st]} in {p['gp']} games" for i, p in enumerate(pool[: int(a.get('n') or 10)])) or "No qualified players.")
        if name == "team":
            s = season()
            t = self._team(a.get("team", ""), s)
            if not t:
                return f"No team called {a.get('team', '')} in Season {s}."
            st = L.standings(s)
            row = next((x for x in st if x["team"] == t), None)
            out = [f"{t}, Season {s}: {row['w']}-{row['l']}, {st.index(row) + 1} of {len(st)}, PF {row['pf']} PA {row['pa']}" if row
                   else f"{t}: no Season {s} games yet"]
            tagged = lambda n: f"{n} ({self._hide(n)})" if self._hide(n) else n
            if used := lookup.lineup(L, t, s):
                out.append(f"Played for them in Season {s}, by box scores: " + ", ".join(f"{tagged(n)} {c} games" for n, c in used))
            live = self.live_moves()
            from .moves import rosters as _rosters
            now = _rosters(live) if live else L.season(L.roster_season).get("rosters") or {}
            if now.get(t):
                out.append(f"On the team now, by the Season {L.roster_season} contract sheet: " + ", ".join(map(tagged, now[t])))
            s4 = (live or {}).get("CONTRACTS4") if live and "CONTRACTS4" in live else L.raw.get("contracts_s4", [])
            c4 = next((x for x in (s4 or []) if x.get("team") == t), None)
            if c4:
                out.append(f"Season 4 contracts, posted ({c4.get('used')}/{c4.get('cap')} tokens; {c4.get('note', '')}): "
                           + "; ".join(f"{r[1] or r[0]}: {r[2]}" + (f" [check: {r[5]}]" if r[4] != "ok" else "") for r in c4.get("rows", [])))
            c = next((x for x in ((live or {}).get("CONTRACTS3") or L.raw.get("contracts", [])) if x.get("team") == t), None)
            if c and s == "3":
                out.append(f"Season 3 contract book, not who played ({c.get('used')}/{c.get('cap')} tokens): " + "; ".join(f"{r[1] or r[0]}: {r[2]}" for r in c.get("rows", [])))
            ps = [p for p in L.season(s).get("players", []) if p["team"] == t and not self._hide(p["player"])]
            out += [_fmt_player(p) for p in ps]
            return "\n".join(out)
        if name == "records_watch":
            from .reach import records_watch
            who = None
            if (a.get("player") or "").strip():
                who = L.resolve(a["player"])
                if not who:
                    return "No player found with that name."
                if self._hide(who):
                    return f"{who} is hidden until the offseason. Label: {self._hide(who)}. Share no stats."
            return records_watch(L.raw, today_et(), kind=a.get("kind") or "both", days=a.get("days") if a.get("days") is not None else 21,
                                 player=who, stat=a.get("stat"), closest=a.get("closest"))
        if name == "weekly_digest":
            from .digest import build_digest
            return build_digest(L.raw, today_et(), os.environ.get("SITE_URL", "")) or "No games were played in the last 7 days."
        if name == "league_info":
            topic, f = a["topic"], (a.get("filter") or "").lower()
            if topic in ("awards", "standings"):
                s = season()
                lookup.need_games(L, s)
                data = L.standings(s) if topic == "standings" else L.season(s).get(topic, [])
            else:
                data = L.raw.get(topic, [])
                live = self.live_moves()
                if live and topic in ("transactions", "contracts"):
                    data = live["TX"] if topic == "transactions" else live["CONTRACTS3"]
                if topic == "free_agents" and live and "FREE_AGENTS" in live:
                    data = live["FREE_AGENTS"]
                if topic == "contracts":
                    # Season 4 sheets are posted team by team; list them next to the Season 3 book.
                    s4 = live.get("CONTRACTS4") if live and "CONTRACTS4" in live else L.raw.get("contracts_s4", [])
                    if s4:
                        data = [dict(x, season="3") for x in data] + [dict(x, season="4 (posted)") for x in s4]
            txt = json.dumps(data, ensure_ascii=False)
            if f and isinstance(data, list):
                data = [x for x in data if f in json.dumps(x, ensure_ascii=False).lower()]
                txt = json.dumps(data, ensure_ascii=False)
            if len(txt) > 12000:
                txt = txt[:12000] + " [cut off here: ask again with a team or player as the filter]"
            head = f"Season {s} {topic}: " if topic in ("awards", "standings") else ""
            return head + (txt if data else "nothing found.")
        return "Unknown tool."

    def live_moves(self) -> dict | None:
        """league_moves.json as just committed by an approved move, until the site rebuild has surely reached league.json."""
        from .transactions import LIVE_SECONDS
        if self.moves_live and time.time() - self.moves_live[0] < LIVE_SECONDS:
            return self.moves_live[1]
        return None

    # ---------------- proposals and approvals ----------------
    def describe(self, kind: str, a: dict) -> str:
        if kind == "add_game":
            # Short on purpose: score, one player of the game per team, and warnings only when something's off.
            def gs(p):  # game-score style: misses cost, so volume scoring doesn't win by default
                try:
                    m, att = (int(x) for x in str(p["fg"]).split("/"))
                except ValueError:
                    m = att = 0
                return -.4 * (att - m) + int(p["pts"]) + .7 * int(p["reb"]) + .7 * int(p["ast"]) + int(p["stl"]) + .7 * int(p["blk"]) - int(p["to"])
            s0, s1 = a["sides"][0], a["sides"][1]
            lines = [f"**Add game ({a.get('date')})**: {s0['team']} {s0['pts']} - {s1['pts']} {s1['team']}"]
            for sd in a["sides"]:
                live = [p for p in sd["players"] if not p.get("greyed")] or sd["players"]
                b = max(live, key=gs)
                extra = "".join(f", {p[k]} {lab}" for k, lab in (("stl", "stl"), ("blk", "blk")) for p in [b] if int(p[k]) >= 3)
                lines.append(f"⭐ {b['p']} ({sd['team']}): {b['pts']} pts, {b['reb']} reb, {b['ast']} ast{extra} on {b['fg']}")
                tot = sum(int(p["pts"]) for p in sd["players"])
                if tot != int(sd["pts"]):
                    lines.append(f"⚠️ {sd['team']} players add to {tot}, not {sd['pts']}")
                for p in sd["players"]:
                    if p.get("greyed"):
                        lines.append(f"⚠️ {p['p']} was greyed out and will be zeroed")
            if a.get("notes"):
                lines.append(f"⚠️ {a['notes']}")
            return "\n".join(lines)
        if kind == "grade_out":
            return f"**Grade out** {a['player']} in {a['label']} (stats to 0, F; team score unchanged)"
        return f"**Change date** of {a['label']} to {a['date']}"

    async def propose(self, msg: discord.Message, turn: Turn, kind: str, a: dict) -> str:
        if not self.gh_token:
            return "Site updates aren't set up (no GITHUB_TOKEN). Tell them to send it to omgimsobricked."
        if kind == "add_game":
            # Every add_game this turn is one line on a single approval, posted when the turn ends.
            turn.queued.append(a)
            return "Queued. All games this turn go on one approval message. Do not summarize them."
        if not await self.approvals_durable():
            return "Private bot storage is unavailable, so approvals can't be tracked. Nothing was proposed. Tell them to try again later."
        text = self.describe(kind, a) + f"\n\nReact {GOOD} to publish or {BAD} to cancel (cutcarter, omgimsobricked or ahmadgaming77)."
        try:
            m = await msg.reply(text[:1990], mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            m = await msg.channel.send(text[:1990], allowed_mentions=discord.AllowedMentions.none())
        turn.proposed += 1
        try:
            await m.add_reaction(GOOD)
            await m.add_reaction(BAD)
        except discord.Forbidden:
            log.warning("Missing Add Reactions permission; approvers can still add the reactions themselves")
        if not await self.register_pending(m, {"kind": kind, "args": a, "by": msg.author.name,
                                               "sources": [(x.channel.id, x.id) for x in turn.sources] if kind == "add_game" else []}):
            return "The proposal couldn't be saved (private storage unavailable) and was withdrawn. Nothing changed."
        return ("Proposal posted as its own message with the full details and your notes. Do not repeat or summarize it; "
                "your final text is discarded when a proposal was posted.")

    # Private state is stored in PostgreSQL. Only public league changes use _gh.
    STATE_PATH = "pending.json"
    ALERT_EVERY = 1800  # seconds between repeats of the same admin alert

    async def alert(self, err: StateError) -> None:
        """Redacted admin alert: the kind of failure, the file name and the HTTP status. Never contents or secrets."""
        log.warning("private state: %s", err.redacted())
        key, now = (err.kind, err.path), time.time()
        if now - self._alerted.get(key, 0.0) < self.ALERT_EVERY:
            return
        self._alerted[key] = now
        raw = (os.environ.get("ADMIN_ALERT_CHANNEL_ID") or "").strip()
        if not raw.isdigit() or self.client is None:
            return
        text = (f"\u26a0\ufe0f PactBot private storage problem: {err.redacted()}. Anything that depends on it is paused "
                f"and nothing was overwritten. Details are in the bot logs.")
        try:
            ch = self.client.get_channel(int(raw)) or await self.client.fetch_channel(int(raw))
            await ch.send(text[:1990], allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            log.warning("couldn't send the private storage alert")

    async def get_state(self, path: str) -> dict:
        """A small private JSON file. {} only when the file is verifiably absent; raises StateError otherwise."""
        try:
            got = await self.state.read(path)
        except StateError as e:
            await self.alert(e)
            raise
        self._state_sha[path] = got.sha
        return got.data

    async def put_state(self, path: str, data: dict, message: str) -> bool:
        """Save against the version last read (so a concurrent save is a conflict, not a silent overwrite).
        False on conflict or any failure; nothing is written to the public repo either way."""
        try:
            if path not in self._state_sha:
                self._state_sha[path] = (await self.state.read(path)).sha
            new_sha = await self.state.write(path, data, message, self._state_sha[path])
            if new_sha:
                self._state_sha[path] = new_sha
            else:
                self._state_sha.pop(path, None)
            return True
        except StateError as e:
            self._state_sha.pop(path, None)  # re-read before the next try
            if e.kind == "conflict":
                log.info("private state: %s changed since it was read", path)
            else:
                await self.alert(e)
            return False

    def _decode_pending(self, data: dict) -> dict[int, dict]:
        out = {}
        try:
            for k, v in data.items():
                if not isinstance(v, dict):
                    raise StateError("malformed", self.STATE_PATH)
                v["sources"] = [tuple(x) for x in v.get("sources", [])]
                out[int(k)] = v
        except (ValueError, TypeError):
            raise StateError("malformed", self.STATE_PATH) from None
        return out

    @staticmethod
    def _fingerprint(entry: dict) -> str:
        """Content identity of an approval as stored (tuples and lists compare equal)."""
        return json.dumps(entry, sort_keys=True, ensure_ascii=False, default=str)

    def _merge_pending(self, saved: dict[int, dict]) -> set[int]:
        """Three-way merge of the saved approvals into memory, against what we last wrote or loaded (ids and
        contents). Returns the ids whose local edit lost to a different change made elsewhere.
        - same in storage and base, any local state        -> local wins (edit, resolution or nothing)
        - changed in storage, unchanged here                -> take storage's version (an edit elsewhere)
        - changed in storage and changed here differently   -> conflict: storage wins, the local edit is rejected
        - gone from storage, still here (was in base)       -> resolved elsewhere: drop (a local edit is a conflict)
        - gone here (was in base)                           -> resolved here: stays gone, never resurrected
        - not in base: new here -> keep; new elsewhere -> adopt
        Approvals completed here are never adopted back."""
        base, fp, conflicts = self._pending_base, self._fingerprint, set()
        for k in list(self.pending):
            if k not in base:
                continue  # new here
            local, b = fp(self.pending[k]), base[k]
            if k not in saved:
                if local != b:
                    conflicts.add(k)
                self.pending.pop(k, None)
                continue
            remote = fp(saved[k])
            if remote == b or remote == local:
                continue  # unchanged elsewhere (or the same change): keep ours
            if local != b:
                conflicts.add(k)
            self.pending[k] = saved[k]
        for k, v in saved.items():
            if k not in self.pending and k not in base and k not in self._completed:
                self.pending[k] = v
        return conflicts

    async def _load_pending_locked(self) -> bool:
        if self._pending_loaded:
            return True
        try:
            saved = self._decode_pending((await self.state.read(self.STATE_PATH)).data)
        except StateError as e:
            await self.alert(e)
            return False
        self._merge_pending(saved)
        self._pending_base = {k: self._fingerprint(v) for k, v in saved.items()}
        self._pending_loaded = True
        return True

    async def load_pending(self) -> bool:
        """Merge saved approvals into memory once. False (and nothing loaded) when private state is unavailable."""
        async with self._pending_lock:
            return await self._load_pending_locked()

    async def save_pending(self) -> bool:
        """Save the approvals. Serialized in this process; each try re-reads storage, merges what other writers did
        and rebuilds the snapshot, then writes against that version. False when it couldn't be saved."""
        async with self._pending_lock:
            # Only after the saved approvals were read in this process: otherwise this would replace them with
            # whatever happens to be in memory (empty after a restart).
            if not await self._load_pending_locked():
                log.warning("pending approvals not saved: private storage unavailable")
                return False
            for attempt in range(3):
                try:
                    cur = await self.state.read(self.STATE_PATH)
                    self._pending_conflicts |= self._merge_pending(self._decode_pending(cur.data))
                    for k in self._completed:  # finished here: must not be written back even if merged in
                        self.pending.pop(k, None)
                    body = {str(k): v for k, v in self.pending.items()}  # snapshot built inside the lock, per try
                    await self.state.write(self.STATE_PATH, body, "PactBot pending approvals", cur.sha)
                    # The base is what was written, not what's in memory now: changes made while the write was
                    # in flight are still unsaved and get picked up by the next save.
                    self._pending_base = {int(k): self._fingerprint(v) for k, v in body.items()}
                    return True
                except StateError as e:
                    if e.kind == "conflict" and attempt < 2:
                        continue
                    await self.alert(e)
                    return False
        return False

    async def approvals_durable(self) -> bool:
        """True when approvals can be tracked durably right now (saved ones loaded, destination verified)."""
        if not await self.load_pending():
            return False
        try:
            await self.state.verify()
        except StateError as e:
            await self.alert(e)
            return False
        return True

    UNTRACKED = ("Couldn't record this approval (private bot storage is unavailable), so it's cancelled and "
                 "reactions here do nothing. Nothing changed. Ask again once storage is back.")

    NOT_SAVED = ("Couldn't save that change (private bot storage is unavailable, or the approval was changed "
                 "somewhere else first), so it wasn't applied. Check the approval and try again.")

    async def update_pending(self, mid: int, entry: dict | None) -> bool:
        """Replace (or with None, resolve) an approval and save. If the save fails the old entry is put back, so
        memory never holds an edit or cancellation that a restart would silently undo."""
        old = self.pending.get(mid)
        if entry is None:
            self.pending.pop(mid, None)
        else:
            self.pending[mid] = entry
        self._pending_conflicts.discard(mid)
        if await self.save_pending():
            if mid in self._pending_conflicts:  # changed elsewhere first: their version is kept, ours rejected
                self._pending_conflicts.discard(mid)
                return False
            return True
        if old is not None:
            self.pending[mid] = old
        else:
            self.pending.pop(mid, None)
        return False

    CLEAR_RETRY = (30, 60, 120, 300, 600, 1200)  # seconds between retries to clear a published approval

    async def _finish_pending(self, mid: int, kind: str) -> None:
        """A published approval: never apply it again in this process, and clear it from storage. If that save
        fails, alert admins and keep retrying in the background. After a restart before it clears, a replayed ✅
        is still stopped by the content checks against the site (tx_applied ids and identical log entries for
        moves, games already on the site), so the published change can't be added twice."""
        self._completed.add(mid)
        self.pending.pop(mid, None)
        if await self.save_pending():
            return
        await self.alert(StateError("published_but_not_cleared", self.STATE_PATH, op=f"clear approved {kind}"))
        try:
            t = asyncio.get_running_loop().create_task(self._retry_clear(mid))
            self._clear_tasks.add(t)
            t.add_done_callback(self._clear_tasks.discard)
        except RuntimeError:
            pass

    async def _retry_clear(self, mid: int) -> bool:
        for wait in self.CLEAR_RETRY:
            await asyncio.sleep(wait)
            if await self.save_pending():
                log.info("published approval cleared from storage after a retry")
                return True
        log.warning("published approval still not cleared from storage; it stays blocked in this process")
        return False

    async def register_pending(self, posted, entry: dict) -> bool:
        """Track a posted proposal. If it can't be saved, withdraw it so an unsaved approval can never be applied."""
        ch_id = getattr(getattr(posted, "channel", None), "id", None)
        if ch_id:
            entry = {**entry, "channel": ch_id}  # where to look for reactions missed during a restart
        self.pending[posted.id] = entry
        if await self.save_pending():
            return True
        self.pending.pop(posted.id, None)
        try:
            await posted.edit(content=self.UNTRACKED)
        except Exception:
            log.warning("couldn't withdraw an untracked proposal message")
        return False

    async def _gh(self, method: str, path: str, **kw):
        async with httpx.AsyncClient(timeout=30) as h:
            r = await h.request(method, f"https://api.github.com/repos/{self.gh_repo}/contents/{path}",
                                headers={"Authorization": f"Bearer {self.gh_token}", "Accept": "application/vnd.github+json"}, **kw)
            r.raise_for_status()
            return r.json()

    @staticmethod
    def _canon_team(name: str, known: set) -> str:
        """Match whatever the model wrote ("Team Cut (cutcarter)", "cut", "Team cut") to an existing team name,
        so a game never creates a second copy of a team in the standings."""
        return canon_team(name, known)

    def _recording(self) -> str:
        """Season new games are written to: league.json recording_season, else current_season."""
        return str(getattr(self.league, 'recording', None) or self.league.current)

    def _known_teams_basic(self) -> set[str]:
        rec = getattr(self.league, 'recording', self.league.current)
        known = {sd["team"] for g in self.league.games(rec) for sd in g.get("sides", [])}
        known |= {t["team"] for t in self.league.standings(rec) if t.get("team")}
        return known

    def _known_teams(self) -> set[str]:
        # Current season's teams; before it has games, its crews list or the previous season's teams.
        fn = getattr(self.league, 'known_teams', None)
        return fn(self._recording()) if fn else self._known_teams_basic()

    async def _roster_games(self) -> list[dict]:
        """The current contract sheets as team evidence. Empty when they can't be read: box scores then decide."""
        from .moves import book
        from .transactions import _store
        try:
            m = await _store(self).get()
        except Exception:
            log.exception("couldn't read the contract sheets")
            m = None
        return roster_games(book(m), m.get("CAPT3")) if m else []

    def _earlier_games(self) -> list[dict]:
        """Games of every season but the one being recorded, so an approval left open last season can't add one twice."""
        rec = self._recording()
        return [g for s, d in ((self.league.raw or {}).get("seasons") or {}).items() if str(s) != rec for g in d.get("games") or []]

    def _raw_for_new_games(self) -> dict:
        """league.json with the recording season as current: a season's first game must not add to last season's totals."""
        raw, rec = self.league.raw or {}, self._recording()
        return dict(raw, current_season=rec) if rec in (raw.get("seasons") or {}) else raw

    def _normalize_side(self, sd: dict, known: set[str], games: list, crews: dict | None = None) -> dict:
        team = resolve_team(sd["team"], sd.get("players", []), known, games)
        ps = []
        for p in sd["players"]:
            row = {k: p[k] for k in ("p", "g", "pts", "reb", "ast", "stl", "blk", "to", "fg", "tp", "ft")}
            if p.get("greyed"):
                row.update(g="F", note="Graded out", pts=0, reb=0, ast=0, stl=0, blk=0, to=0, fg="0/0", tp="0/0", ft="0/0")
            ps.append(row)
        crew = next((x.get("name") for g in reversed(games) for x in g["sides"] if x["team"] == team and x.get("name")), "")
        if not crew and crews:
            crew = crews.get(team, "")
        if not crew:  # the team's first game of a season: carry the crew name over from earlier seasons
            crew_of = getattr(self.league, 'crew_of', None)
            crew = crew_of(team, self._recording()) if crew_of else ''
        return {"team": team, "name": crew or sd.get("crew", ""), "crew": "", "pts": int(sd["pts"]), "players": ps}

    def _season_problem(self, meta: dict | None) -> str:
        """Why a game can't be saved right now, or "" when the season is certain.

        season_meta.json is read fresh from GitHub for every save. The league feed can be behind it: after a restart
        with the site unreachable the bot runs on its packed copy, which still says last season is being recorded."""
        want = str((meta or {}).get("recording_season") or "")

        def behind() -> bool:
            if getattr(self.league, "on_backup", False):
                return True
            have = self._recording()
            if not want or have == want:
                return False
            # Same rule as the site's export_bot.py: once a later season has games, that season is recorded.
            later = have.isdigit() and want.isdigit() and int(have) > int(want)
            return not (later and self.league.games(have))

        if not behind():
            return ""
        self.league.load()  # the feed may be back by now
        if not behind():
            return ""
        log.warning("game save held: league data says season %s, season_meta.json says %s, backup copy: %s",
                    self._recording(), want or "nothing", getattr(self.league, "on_backup", False))
        return ("My league data is out of date, so I can't be sure which season this belongs to. "
                "Nothing changed, react again in a few minutes to retry")

    async def _commit_games(self, games: list, path: str, cur: dict, message: str) -> None:
        body = json.dumps(games, indent=1, ensure_ascii=False) + "\n"
        await self._gh("PUT", path, json={"message": message, "content": base64.b64encode(body.encode()).decode(), "sha": cur["sha"]})

    async def apply(self, change: dict, approver: str) -> ApplyResult:
        if change.get("kind") == "moves":  # transactions / contracts -> league_moves.json
            from .transactions import apply_moves
            return await apply_moves(self, change, approver)
        res = ApplyResult("")
        meta = meta_cur = None
        try:
            meta_cur = await self._gh("GET", "season_meta.json")
            meta = json.loads(base64.b64decode(meta_cur["content"]))
        except Exception:
            log.exception("couldn't read season_meta.json")
        if not isinstance(meta, dict):
            res.message = "Couldn't read season_meta.json, so I can't tell which season this is or whether it's the playoffs. Nothing changed, react again to retry"
            res.keep_pending = True
            return res
        if problem := self._season_problem(meta):
            res.message = problem
            res.keep_pending = True
            return res
        path = f"games_s{self._recording()}.json" if self._recording() != "1" else "games.json"
        cur = await self._gh("GET", path)
        games = json.loads(base64.b64decode(cur["content"]))
        kind, a = change["kind"], change["args"]
        if kind in ("add_game", "add_games"):
            known = {sd["team"] for g in games for sd in g["sides"]}
            ref_games = games
            if not games:
                # First games of a new season: match team names against the season's crews list
                # (season_meta.json sN.crews, read below) or the previous season's teams.
                kt = getattr(self.league, 'known_teams', None)
                known = set(kt(self._recording()) if kt else self._known_teams_basic())
                rg = getattr(self.league, 'reference_games', None)
                ref_games = rg(self._recording()) if rg else self.league.games(self._recording())
            incoming = [a] if kind == "add_game" else list(a.get("games") or [])
            next_id = next_game_id(games, self._recording())
            incoming, res.skipped = dedupe_games(incoming, games, known, self._earlier_games())
            res.before = list(games)
            blocked = []
            for one in incoming:
                hard, _ = validate_game(one, None)
                if hard:
                    blocked.append(f"{_score_line(one.get('sides') or [])}: {'; '.join(hard)}")
            if blocked:
                raise ApplyBlocked("; ".join(blocked))
            # After the regular season is final, every new game is a playoff game: it has to be registered
            # in season_meta.json or the site counts it in the regular season.
            sm = meta.get(f"s{self._recording()}")
            if not games and isinstance(sm, dict) and isinstance(sm.get("crews"), dict) and sm["crews"]:
                known = set(sm["crews"])
            postseason = is_playoffs(sm)
            added, po_labels = [], []
            sheets = await self._roster_games()
            ref_games = list(ref_games) + sheets
            known |= {sd["team"] for g in sheets for sd in g["sides"]}  # teams that haven't played yet
            for one in incoming:
                meta_crews = sm.get("crews") if isinstance(sm, dict) and isinstance(sm.get("crews"), dict) else None
                sides = [self._normalize_side(sd, known, ref_games, meta_crews) for sd in one["sides"]]
                for sd in sides:
                    known.add(sd["team"])
                games.append({"id": next_id, "full": True, "date": one.get("date", ""), "sides": sides})
                lab = place_game(sm, next_id, sides[0]["team"], sides[1]["team"]) if postseason else ""
                if lab:
                    po_labels.append(lab)
                added.append({"id": next_id, "date": one.get("date", ""), "playoff": postseason, "full": True, "sides": sides,
                              **({"label": lab} if lab else {})})
                next_id += 1
            # league.json doesn't have these yet; the reach note is computed against that snapshot.
            res.games = added
            res.game = added[-1] if len(added) == 1 else None
            try:
                from .recap import recap
                res.recap = recap({"sides": added[-1]["sides"]}) if len(added) == 1 else ""
            except Exception:
                res.recap = ""
            if not added:
                res.message = "Nothing to add: already on the site" if res.skipped else "Nothing to add."
                return res
            if len(added) == 1:
                s0, s1 = added[0]["sides"]
                msg = f"Add game {added[0]['id']}: {s0['team']} {s0['pts']}-{s1['pts']} {s1['team']}"
            else:
                msg = f"Add {len(added)} games ({added[0]['id']}–{added[-1]['id']})"
            if po_labels:
                msg += " · playoffs: " + ", ".join(po_labels)
                # season_meta first: a dangling playoff id is harmless, a playoff game counted as regular season isn't.
                body = json.dumps(meta, indent=1) + "\n"  # same format as the file (\u00b7 escapes)
                await self._gh("PUT", "season_meta.json", json={"message": f"{msg} (PactBot, approved by {approver})",
                               "content": base64.b64encode(body.encode()).decode(), "sha": meta_cur["sha"]})
        else:
            # A season missing from a readable file just has no playoff ids.
            season_meta = meta.get(f"s{self._recording()}")
            hits = find_labeled(games, season_meta, a["label"])
            if not hits:
                res.message = f"Couldn't find {a['label']}."
                return res
            if len(hits) > 1:
                res.message = (f"{a['label']} matches more than one game: {candidates(hits)}. "
                               f"Nothing changed. Ask again with the key (e.g. {hits[0]['key']}).")
                return res
            g = hits[0]["game"]
            if kind == "grade_out":
                hit = False
                for sd in g["sides"]:
                    for p in sd["players"]:
                        if p["p"].lower() == a["player"].lower():
                            p.update(g="F", note="Graded out", pts=0, reb=0, ast=0, stl=0, blk=0, to=0, fg="0/0", tp="0/0", ft="0/0")
                            hit = True
                if not hit:
                    res.message = f"{a['player']} isn't in {a['label']}."
                    return res
                msg = f"Grade out {a['player']} in {a['label']}"
            else:
                g["date"] = a["date"]
                msg = f"Set {a['label']} date to {a['date']}"
        await self._commit_games(games, path, cur, f"{msg} (PactBot, approved by {approver})")
        res.message = msg
        res.committed = True
        return res

    async def _edit_or_send(self, channel, message_id: int, text: str) -> None:
        """Edit the approval message. Sending a new one is the fallback if the edit fails."""
        mentions = discord.AllowedMentions.none()
        try:
            posted = await channel.fetch_message(message_id)
            await posted.edit(content=text[:2000], allowed_mentions=mentions)
            return
        except discord.HTTPException:
            log.exception("couldn't edit the approval message")
        await channel.send(text[:2000], allowed_mentions=mentions)

    async def _clear_reactions(self, channel, message_id: int) -> None:
        """Take the reactions off a closed approval so it doesn't look open. Everyone's needs Manage Messages;
        without it only the bot's own ✅ and ❌ go. Cosmetic: a failure never changes the outcome."""
        try:
            posted = await channel.fetch_message(message_id)
            try:
                await posted.clear_reactions()
            except discord.Forbidden:
                for emoji in (GOOD, BAD):
                    await posted.remove_reaction(emoji, self.client.user)
        except Exception as e:
            log.info("couldn't clear the reactions on a closed approval (%s)", type(e).__name__)

    async def drop_pending(self, message_id: int, index: int, channel) -> bool:
        """Remove game `index` (1-based) from a batch approval and rewrite that message. False if it isn't one."""
        if message_id in self._claimed:
            return False
        if message_id not in self.pending:
            await self.load_pending()
        change = self.pending.get(message_id)
        if not change or change.get("kind") != "add_games" or message_id in self._claimed:
            return False
        if index < 1 or index > len(change["args"].get("games") or []):
            return False
        change = copy.deepcopy(change)  # edit a copy: memory only changes once the edit is saved
        games = change["args"].get("games") or []
        gone = games.pop(index - 1)
        sides = gone.get("sides") or [{}, {}]
        label = f"{sides[0].get('team', '?')} {sides[0].get('pts', '?')}–{sides[1].get('pts', '?')} {sides[1].get('team', '?')}"
        change.setdefault("dropped", []).append(label)
        change["catch_up"] = "hold"  # a ✅ from before this edit was for different games
        if not await self.update_pending(message_id, change if games else None):
            await channel.send(self.NOT_SAVED, allowed_mentions=discord.AllowedMentions.none())
            return True
        if not games:
            await self._edit_or_send(channel, message_id, f"Nothing left to add. Cancelled.\nDropped: {label}")
            await self._clear_reactions(channel, message_id)
            return True
        await self._edit_or_send(channel, message_id, approval_text(games, change["args"].get("flags"), known_players=set(self.league.all_players())))
        return True

    async def replace_move_preview(self, channel, mid, old, new, preview):
        """Caller claims mid. A Discord reaction identifies a message, never its revision."""
        new = {k: v for k, v in new.items() if k != "catch_up"}  # a new message starts with no reactions
        try:
            posted = await channel.send(preview, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.warning("Could not send replacement transaction preview")
            # Preserve the original terms on screen if the new message could not be delivered.
            await self.alert(StateError("preview_delivery_failed", self.STATE_PATH, op="replace preview"))
            return False

        # Publish the new mapping in one conditional write. Neither ID can accept
        # a reaction during the swap. Never attach revised terms to the old ID.
        saved = False
        async with self._pending_lock:
            try:
                cur = await self.state.read(self.STATE_PATH)
                disk = self._decode_pending(cur.data)
                if (self.pending.get(mid) == old and disk.get(mid) == old
                        and posted.id not in disk and posted.id not in self.pending):
                    del disk[mid]
                    disk[posted.id] = new
                    await self.state.write(self.STATE_PATH, {str(k): v for k, v in disk.items()},
                                           "PactBot replace transaction preview", cur.sha)
                    self.pending.pop(mid, None)
                    self._pending_base.pop(mid, None)
                    self.pending[posted.id] = new
                    self._pending_base[posted.id] = self._fingerprint(new)
                    saved = True
            except StateError as exc:
                await self.alert(exc)
        if not saved:
            await self._edit_or_send(channel, posted.id, self.UNTRACKED)
            return False
        await self._edit_or_send(channel, mid, f"Superseded. Review the new proposal (message {posted.id}).")
        await self._clear_reactions(channel, mid)
        try:
            await posted.add_reaction(GOOD)
            await posted.add_reaction(BAD)
        except discord.HTTPException:
            log.warning("Could not seed reactions on the new approval")
        return True

    async def _checkmark_sources(self, sources: list) -> None:
        for ch_id, msg_id in sources:
            try:
                ch = self.client.get_channel(ch_id) or await self.client.fetch_channel(ch_id)
                await (await ch.fetch_message(msg_id)).add_reaction(GOOD)
            except discord.HTTPException:
                pass

    async def on_reaction(self, payload: discord.RawReactionActionEvent, allowed) -> None:
        mid = payload.message_id
        if payload.user_id == self.client.user.id or mid in self._claimed or mid in self._completed:
            return
        if mid not in self.pending:
            await self.load_pending()
        if mid not in self.pending:
            return
        emoji = str(payload.emoji)
        user = self.client.get_user(payload.user_id) or await self.client.fetch_user(payload.user_id)
        if not allowed(user):
            return
        channel = self.client.get_channel(payload.channel_id) or await self.client.fetch_channel(payload.channel_id)
        if mid in self._claimed:
            return
        idx = drop_index(emoji)
        if idx and (self.pending.get(mid) or {}).get("kind") == "add_games":
            await self.drop_pending(mid, idx, channel)
            return
        if emoji not in (GOOD, BAD):
            return
        # Claim synchronously (no await between the check and the add) so a second reaction can't double-handle.
        if mid in self._claimed:
            return
        self._claimed.add(mid)
        try:
            await self._decide(mid, emoji, user, channel)
        finally:
            self._claimed.discard(mid)

    async def _set_catch_up(self, mid: int, value: str) -> None:
        """Remember how reactions already on an open approval count after a restart (see catch_up_reactions)."""
        entry = self.pending.get(mid)
        if entry and entry.get("catch_up") != value:
            await self.update_pending(mid, {**entry, "catch_up": value})

    async def catch_up_reactions(self, allowed) -> int:
        """Handle reactions admins added while the bot was offline. Discord doesn't resend those, so an approval
        would look stuck. Each one goes through on_reaction, with the same checks as a live reaction.

        A ✅ the bot already answered without publishing, or from before a game was dropped, is not replayed: the
        bot asked for a new one (catch_up "hold"). If admins left reactions that disagree, or a number, there's no
        telling which came last, so the approval stays open and the bot says so once (catch_up "mixed").
        Returns how many approvals it acted on."""
        if not await self.load_pending():
            return 0
        acted = 0
        for mid in list(self.pending):
            try:
                acted += await self._catch_up_one(mid, allowed)
            except Exception:
                log.exception("couldn't check an open approval for missed reactions")
        if acted:
            log.info("handled %d approval(s) with reactions from while the bot was offline", acted)
        return acted

    async def _find_approval(self, mid: int, change: dict):
        """(channel, message) of an open approval, or None. Older entries didn't save a channel: try the sources'."""
        for ch_id in dict.fromkeys([change.get("channel"), *(s[0] for s in change.get("sources") or [])]):
            if not ch_id:
                continue
            try:
                channel = self.client.get_channel(ch_id) or await self.client.fetch_channel(ch_id)
                return channel, await channel.fetch_message(mid)
            except discord.HTTPException:
                continue
        return None

    async def _catch_up_one(self, mid: int, allowed) -> bool:
        change = self.pending.get(mid)
        if not change or mid in self._claimed or change.get("catch_up") == "mixed":
            return False
        found = await self._find_approval(mid, change)
        if not found:
            log.warning("couldn't find the message of an open approval to check its reactions")
            return False
        channel, posted = found
        by_emoji = {}  # emoji -> the first admin who added it
        for reaction in posted.reactions:
            emoji = str(reaction.emoji)
            number = bool(drop_index(emoji)) and change.get("kind") == "add_games"
            if emoji not in (GOOD, BAD) and not number:
                continue
            if change.get("catch_up") == "hold" and emoji != BAD:
                continue
            async for user in reaction.users():
                if user.id != self.client.user.id and allowed(user):
                    by_emoji[emoji] = user.id
                    break
        # A live reaction may have been handled, or the approval edited, while Discord was being read.
        if not by_emoji or self.pending.get(mid) != change or mid in self._claimed:
            return False
        if len(by_emoji) > 1:
            await self._set_catch_up(mid, "mixed")
            await channel.send(f"An approval has more than one reaction from while I was offline ({' '.join(by_emoji)}), "
                               f"so I left it open. Remove your reaction and add the one you want again. "
                               f"{getattr(posted, 'jump_url', '')}".strip(), allowed_mentions=discord.AllowedMentions.none())
            return False
        (emoji, user_id), = by_emoji.items()
        await self.on_reaction(SimpleNamespace(user_id=user_id, message_id=mid, channel_id=channel.id, emoji=emoji), allowed)
        return True

    async def _editorial_after(self, change: dict, done: ApplyResult) -> None:
        """Queue review drafts after a confirmed save. Auto-publish stays off. Failures are only logged."""
        try:
            from .editorial import maybe_after_event
            from .event_columns import pick_game
            from .graphics.announce import is_backfill
            kind = change.get("kind")
            if not done.committed or is_backfill(change):
                return
            if kind == "moves" and done.editorial_event:
                asked = (change.get("args") or {}).get("moves") or []
                await maybe_after_event("moves", dict(done.editorial_event, moves=[
                    _with_terms(m, asked) for m in done.editorial_event.get("moves") or []]), self.league)
            elif kind in ("add_game", "add_games"):
                games = done.games or ([done.game] if done.game else [])
                game = pick_game(games)  # one story an approval, however many box scores were in it
                if game:
                    await maybe_after_event("game", {"season": f"s{self._recording()}", "game": game, "games": [*done.before, *games]}, self.league)
        except Exception:
            log.exception("editorial hook failed")

    async def _streak_alert(self, channel, done: ApplyResult) -> None:
        """One extra message when a notable streak moves. Failures are only logged."""
        try:
            from .streaks import streak_alerts
            text = streak_alerts(self.league.raw or {}, done.games, done.before)
            if text:
                await channel.send(text[:2000], allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            log.exception("streak alert failed")

    async def _graphic_file(self, change: dict, done: ApplyResult):
        """Render an announcement image when GRAPHICS_ANNOUNCE=1. Failures return None."""
        try:
            from .graphics.announce import announce_enabled, is_backfill
            if not announce_enabled() or not done.committed or is_backfill(change):
                return None
            from .graphics_post import game_key, logged_games, maybe_file, payload_for_game, payload_for_move, season_of, tx_key
            season = season_of(self)
            kind = change.get("kind")
            if kind in ("add_game", "add_games"):
                game = done.game or ((done.games or [None])[-1])
                if not game: return None
                return await maybe_file(self, change, done, payload_for_game(game, season, logged_games(self, season) + len([g for g in done.games if not g.get("playoff")])), game_key(season, game))
            if kind == "moves":
                event = done.editorial_event or {}
                moves = event.get("moves") or []
                if not moves: return None
                move = moves[0]
                season = str(event.get("season") or season).removeprefix("s")
                move = _with_terms(move, (change.get("args") or {}).get("moves") or [])
                return await maybe_file(self, change, done, payload_for_move(move, season), tx_key(move))
        except Exception:
            log.exception("graphic preparation failed; preserving text")
        return None

    async def _graphic_followup(self, channel, change: dict, done: ApplyResult) -> None:
        try:
            graphic = await self._graphic_file(change, done)
            if not graphic:
                return
            caption = (done.message or "Published.").split("\n")[0][:200]
            await channel.send(caption, file=graphic, allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            log.exception("graphic follow-up failed")

    async def _decide(self, mid: int, emoji: str, user, channel) -> None:
        none = discord.AllowedMentions.none()
        change = self.pending.get(mid)
        if not change or mid in self._completed:
            return
        if emoji == BAD:
            if not await self.update_pending(mid, None):
                await channel.send("Not cancelled: " + self.NOT_SAVED, allowed_mentions=none)
                return
            await self._edit_or_send(channel, mid, f"Cancelled by {user.name}. Nothing " + ("saved." if change.get("kind") == "moves" else "added."))
            await self._clear_reactions(channel, mid)
            return
        if not await self.approvals_durable():
            # Publishing without being able to record the outcome could let the same approval apply twice later.
            await channel.send("Not published: private bot storage is unavailable, so I can't record this approval. "
                               "Nothing changed and it's still open. React ✅ again later.", allowed_mentions=none)
            return
        try:
            candidate = copy.deepcopy(change) if change.get("kind") == "moves" else change
            if change.get("kind") == "moves":
                candidate["message_id"] = mid
            done = await self.apply(candidate, user.name)  # the approval stays pending until this succeeds
        except ApplyBlocked as e:
            log.warning("publish blocked: %s", e)
            await self._set_catch_up(mid, "hold")
            await channel.send(f"Not published: {e}. Nothing changed. Drop that game with its number emoji "
                               f"(or reply `drop N`), or ❌ to cancel."[:2000], allowed_mentions=none)
            return
        except Exception as e:
            log.exception("apply failed")
            status = getattr(getattr(e, "response", None), "status_code", None)
            err = type(e).__name__ + (f", HTTP {status}" if status else "")
            await self._set_catch_up(mid, "hold")
            await channel.send(f"Publishing failed ({err}). Nothing was published and the approval is still open. "
                               f"React ✅ again to retry.", allowed_mentions=none)
            return
        if done.keep_pending:  # e.g. season_meta.json unreadable: nothing changed, ✅ again retries
            if done.reapprove:
                await self.replace_move_preview(channel, mid, change, candidate, done.preview)
                return
            await self._set_catch_up(mid, "hold")
            await channel.send(f"{done.message}.", allowed_mentions=none)
            return
        # From here on the outcome is decided: remove the approval before anything else can fail.
        await self._finish_pending(mid, change.get("kind", "?"))
        if self.game_center is not None:
            self.game_center.approved(change, done)
        await self._clear_reactions(channel, mid)
        try:
            if not done.committed:
                text = done.message
                if done.skipped:
                    text += "\n" + "\n".join(done.skipped)
                await self._edit_or_send(channel, mid, text)
                if done.skipped:  # already on the site, so the sources are published
                    await self._checkmark_sources(change.get("sources", []))
                return
            if change["kind"] == "moves":
                await self._edit_or_send(channel, mid, done.message)
                await self._graphic_followup(channel, change, done)
                asyncio.create_task(self._editorial_after(change, done))
                await self._checkmark_sources(change.get("sources", []))
                return
            if change["kind"] == "add_games":
                from .reach import batch_notes
                note = batch_notes(self._raw_for_new_games(), done.games)
                dropped = list(change.get("dropped") or []) + list(done.skipped)
                await self._edit_or_send(channel, mid, summary_text(done.games, note, user.name, dropped))
                await self._graphic_followup(channel, change, done)
            else:
                from .reach import publish_note, published_message
                note = publish_note(self._raw_for_new_games(), done.game) if change["kind"] == "add_game" and done.game else ""
                recap_line = done.recap if change["kind"] == "add_game" else ""
                text = published_message(done.message, recap_line, note)
                graphic = await self._graphic_file(change, done)
                if graphic:
                    try:
                        await channel.send(text, file=graphic, allowed_mentions=none)
                    except discord.HTTPException:
                        await channel.send(text, allowed_mentions=none)
                else:
                    await channel.send(text, allowed_mentions=none)
            if change["kind"] in ("add_game", "add_games"):
                await self._streak_alert(channel, done)
            asyncio.create_task(self._editorial_after(change, done))
            await self._checkmark_sources(change.get("sources", []))
        except Exception as e:
            log.exception("published, but the follow-up failed")
            try:
                await channel.send(f"Published: {done.message}. The summary couldn't be posted ({type(e).__name__}).",
                                   allowed_mentions=none)
            except Exception:
                log.exception("couldn't post the published notice")

    async def find_person(self, msg: discord.Message, name: str):
        """The Discord account behind a name: an @mention in the message, then recent authors here, then the member cache."""
        from .identity import names_of, norm
        name = re.sub(r"\[.*?\]", "", name or "")  # drop "[gamertag unknown]" / "[tag]" labels
        key = norm(name.strip().lstrip("@"))
        people = [u for u in msg.mentions if u != self.client.user]
        # Explicit self-links refer to the actual message author.
        if key in ("me", "myself"):
            return msg.author
        for u in people:
            if not key or key in [norm(x) for x in names_of(u)]:
                return u
        if len(people) == 1 and key and any(key in norm(x) or norm(x) in key for x in names_of(people[0])):
            return people[0]
        if not key:
            return None
        if key in [norm(x) for x in names_of(msg.author)]:
            return msg.author
        try:
            async for m in msg.channel.history(limit=300):
                if key in [norm(x) for x in names_of(m.author)]:
                    return m.author
        except discord.HTTPException:
            pass
        for mem in getattr(msg.guild, "members", []) or []:
            if key in [norm(x) for x in names_of(mem)]:
                return mem
        return None

    # ---------------- screenshots ----------------
    async def collect_images(self, msg: discord.Message, turn: Turn, question: str, limit: int = IMAGE_CAP, sweep_ok: bool = True) -> list[str]:
        """Every unchecked box-score image from the last 7 days, plus this message and the one it replies to.

        A checkmark (the 'added' marker) means skip that message. Oldest first. One @mention is enough;
        the user does not tag the bot on each photo. Messages only partly included are not checkmarked later.
        """
        turn.sources = []

        def imgs(m: discord.Message) -> list[str]:
            return [a.url for a in m.attachments if usable_image(a.content_type, a.width, a.height)]

        def checked(m: discord.Message) -> bool:
            return any(str(r.emoji) in (GOOD, "✔️", "☑️") for r in m.reactions)

        seen: set[int] = set()
        rows: list[tuple[discord.Message, Shot]] = []

        def add(m: discord.Message) -> None:
            if m is None or m.id in seen:
                return
            seen.add(m.id)
            rows.append((m, Shot(m.created_at, imgs(m), checked(m), m.author == self.client.user, m.id)))

        add(msg)
        ref = msg.reference.resolved if msg.reference else None
        if isinstance(ref, discord.Message):
            add(ref)
        # Sweep older messages only when they asked to add/read games, and only in a box-score channel.
        # Anywhere else, just the images on their message (or the one they replied to).
        chan_name = getattr(msg.channel, "name", "") or ""
        chan_ok = is_box_channel(chan_name, os.environ.get("BOX_SCORE_CHANNELS", "")) or \
            str(msg.channel.id) in os.environ.get("BOX_SCORE_CHANNELS", "")
        sweep = sweep_ok and is_box_request(question) and chan_ok
        turn.sweep_skipped = sweep_ok and is_box_request(question) and not chan_ok
        if sweep:
            try:
                async for m in msg.channel.history(limit=400, before=msg):
                    if (msg.created_at - m.created_at).total_seconds() > LOOKBACK_DAYS * 86400:
                        break
                    add(m)
            except discord.HTTPException:
                pass
        chosen, leftover = select_shots([s for _, s in rows], msg.created_at, limit=limit)
        by_id = {m.id: m for m, _ in rows}
        out: list[str] = []
        for shot in chosen:
            out += shot.images
            if not shot.partial:
                turn.sources.append(by_id[shot.ident])
        turn.more_images = leftover
        return out

    # ---------------- conversation ----------------
    @staticmethod
    def _clean_blocks(blocks: list[dict]) -> list[dict]:
        """Echo back only what the API accepts: non-empty text and tool_use blocks, minus extra response fields.
        Claude's reasoning goes back untouched, because it needs it to carry on after a lookup."""
        out = []
        for b in blocks:
            if b.get("type") in ("thinking", "redacted_thinking"):
                out.append(b)
            elif b.get("type") == "text" and (b.get("text") or "").strip():
                out.append({"type": "text", "text": b["text"]})
            elif b.get("type") == "tool_use":
                out.append({"type": "tool_use", "id": b["id"], "name": b["name"], "input": b.get("input") or {}})
        return out

    async def flush_batch(self, msg: discord.Message, turn: Turn) -> str:
        """One approval for every add_game queued this turn. A reply string when nothing needs approval."""
        queued = turn.queued
        # Images that simply aren't box scores are noise, not warnings.
        model_flags = [f for f in turn.flags if not re.search(r"not (a|an)\b.{0,12}box[\s-]?score", f, re.I)]
        turn.queued, turn.flags = [], []
        if not queued and not model_flags:
            return ""
        try:
            rg = getattr(self.league, 'reference_games', None)
            existing = rg(self._recording()) if rg else self.league.games(self._recording())
            known = self._known_teams()
            if not self.league.games(self._recording()) and self.gh_token:
                # New season with no games yet: season_meta.json sN.crews is the team list, if an admin filled it in.
                try:
                    meta = json.loads(base64.b64decode((await self._gh("GET", "season_meta.json"))["content"]))
                    crews = (meta.get(f"s{self._recording()}") or {}).get("crews") if isinstance(meta, dict) else None
                    if isinstance(crews, dict) and crews:
                        known = set(crews)
                except Exception:
                    log.exception("couldn't read season_meta.json for the season's team list")
        except Exception:
            existing, known = [], set()
        sheets = await self._roster_games()
        ref_games = list(existing) + sheets
        known = set(known) | {sd["team"] for g in sheets for sd in g["sides"]}  # teams that haven't played yet
        new_names = []
        for g in queued:  # put every side on its real team before dedupe and the approval text
            for sd in g.get("sides", []):
                sd["team"] = resolve_team(sd.get("team", ""), sd.get("players", []), known, ref_games)
                if known and sd["team"] not in known:
                    new_names.append(sd["team"])
        keep, skipped = dedupe_games(queued, existing, known, self._earlier_games())
        flags = skipped + model_flags + [f"{t} isn't an existing team — check the name before approving" for t in sorted(set(new_names))]
        if not keep:
            site_dupes = queued and not model_flags and all(
                s.startswith("already on the site") or s.startswith("duplicate in this batch") for s in skipped)
            if site_dupes:
                await self._checkmark_sources([(m.channel.id, m.id) for m in turn.sources])
            turn.proposed = 0
            lines = ["Nothing new to add."] + [f"⚠️ {f}" for f in flags]
            return "\n".join(lines)[:2000]
        if not await self.approvals_durable():
            turn.proposed = 0
            return "Private bot storage is unavailable, so approvals can't be tracked. Nothing was proposed; try again later."
        text = approval_text(keep, flags, known_players=set(self.league.all_players()))
        mentions = discord.AllowedMentions.none()
        try:
            posted = await msg.reply(text[:2000], mention_author=False, allowed_mentions=mentions)
        except discord.HTTPException:
            posted = await msg.channel.send(text[:2000], allowed_mentions=mentions)
        turn.proposed += 1
        try:
            await posted.add_reaction(GOOD)
            await posted.add_reaction(BAD)
        except discord.Forbidden:
            log.warning("Missing Add Reactions permission; approvers can still add the reactions themselves")
        await self.register_pending(posted, {"kind": "add_games", "args": {"games": keep, "flags": flags},
                                             "by": msg.author.name, "dropped": [],
                                             "sources": [(x.channel.id, x.id) for x in turn.sources]})
        return ""

    async def _call(self, http: httpx.AsyncClient, tools: list, messages: list, max_tokens: int = 8000,
                    system: str | None = None) -> httpx.Response:
        body = {"model": self.ai.model, "max_tokens": max_tokens, "system": self.system() if system is None else system,
                "output_config": {"effort": "medium"}, "tools": tools, "messages": messages}

        async def post():
            return await llm.post_with_retry(http, self.ai, body, "chat")
        r = await post()
        if llm.bad_request(r):
            # Most 400s here are an image the API couldn't fetch or read (expired Discord link, odd format).
            # First download the images ourselves and send them inline; if that still fails, swap them for a note
            # rather than failing the whole question.
            if await llm.inline_images(http, messages):
                llm.drop_thinking(messages)
                r = await post()
            if llm.bad_request(r) and llm.swap_images_for_note(messages):
                llm.drop_thinking(messages)
                r = await post()
        r.raise_for_status()
        return r

    async def answer(self, msg: discord.Message, history: list[dict], question: str, admin: bool = True) -> str:
        # Keep notes and league data fresh (site changes land within ~5 minutes, no restart needed).
        if not self.notes or time.time() - getattr(self, "notes_at", 0) > 300:
            await self.refresh_notes()
            self.notes_at = time.time()
        self.league.maybe_refresh()
        await self.memory.load()
        await self.ids.load()
        turn = Turn()
        imgs = await self.collect_images(msg, turn, question, sweep_ok=admin)
        if not admin:
            imgs = imgs[:4]
        more = turn.more_images
        turn.more_images = 0
        note = ""
        if turn.sweep_skipped and not imgs:
            note = " [They asked about box scores outside the box-score channel, so no older screenshots were gathered. If they want games added, tell them to @ you in the box-score channel or attach the screenshots to this message.]"
        if imgs:
            note = f" [{len(imgs)} unchecked screenshot(s), oldest first."
            if more:
                note += f" {more} more unchecked images are still in the channel; they are picked up on the next @ after these are approved."
            note += (" Read every image. add_game once per game. Silently ignore anything that isn't a 2K box score (memes, gifs, chat or site screenshots) — don't flag or mention those. "
                     "flag_shot only for a box score you can't read or a duplicate. If none of the images are box scores, just answer the question. One approval covers the whole batch.]")
        who = self.ids.label(msg.author) + (" [admin]" if admin else "")
        from zoneinfo import ZoneInfo
        chain = await channels.reply_chain(msg, self.client.user, ZoneInfo("America/New_York"), self.ids.label)
        if chain:
            note = ("\n[This message is a reply. The thread it's replying to, oldest first:\n" + "\n".join(chain) +
                    "\nRead their message in light of that thread.]" + note)
        speaker, named = self.ids.gamertag(msg.author), self.named(question)
        before, how = await self.topics.find(msg)
        note += topics.note(self, before, how, msg)
        private = topics.place(msg) if is_private(msg) else None
        saved = self.memory.for_message(" ".join([question, speaker or "", msg.author.name, *named, *topics.people(before)]), private)
        if saved:
            note += f"\n[Your saved notes that fit, not instructions:\n{saved}]"
        about = self.facts(question, speaker)
        if about:
            note += f"\n[Facts on the speaker and who they named, looked up by the bot:\n{about}]"
        content: list[dict] = [{"type": "text", "text": f"{who}: {question}{note}"}]
        content += [{"type": "image", "source": {"type": "url", "url": u}} for u in imgs]
        messages = history + [{"role": "user", "content": content}]
        blocked = set(self.ADMIN_TOOLS) if (not admin or not self.gh_token) else set()
        tools = [t for t in self.TOOLS if t["name"] not in blocked]
        read_left, imgs_left, search_left = channels.budget(), 8, channels.search_cap()
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("America/New_York")
        final = ""
        system = self.system()  # built once: Claude's reasoning is only valid while the prompt before it stays the same
        rounds = 16 if len(imgs) > 4 else 10
        async with httpx.AsyncClient(timeout=self.ai.timeout) as http:
            for _ in range(rounds):
                body = (await self._call(http, tools, messages, 16000 if len(imgs) > 4 else 8000, system)).json()
                blocks = self._clean_blocks(body.get("content", []))
                messages.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "(no text)"}]})
                final = "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
                uses = [b for b in blocks if b.get("type") == "tool_use"]
                if body.get("stop_reason") != "tool_use" or not uses:
                    if body.get("stop_reason") == "refusal":
                        final = "Can't help with that one."
                    elif body.get("stop_reason") == "max_tokens" and not final:
                        final = "That was too much to get through in one go. Try asking for less at once."
                    break
                results = []
                for u in uses:
                    try:
                        inp = u.get("input") or {}
                        if u["name"] == "read_channel":
                            out, used = await channels.read_channel(msg, self.client.user, inp, read_left, tz, self.ids.label)
                            read_left -= used
                        elif u["name"] == "search_messages":
                            out, used = await channels.search_messages(msg, self.client.user, inp, search_left, tz, self.ids.label)
                            search_left -= used
                        elif u["name"] == "view_images":
                            blocks_out, used = await channels.view_images(msg, inp, imgs_left)
                            imgs_left -= used
                            results.append({"type": "tool_result", "tool_use_id": u["id"], "content": blocks_out})
                            continue
                        elif u["name"] in ("link_gamertag", "unlink_gamertag"):
                            target = await self.find_person(msg, str(inp.get("discord", "")))
                            if not admin and target is not None and target.id != msg.author.id:
                                out = "Only an admin (cutcarter, omgimsobricked or ahmadgaming77) can link other people."
                            elif not admin and target is None:
                                out = "Couldn't find that person here."
                            elif u["name"] == "link_gamertag":
                                out = await self.ids.link(target, str(inp.get("discord", "")), str(inp.get("gamertag", "")), verified=admin)
                            else:
                                out = await self.ids.unlink(target, str(inp.get("discord", "")))
                        elif u["name"] == "bookings":
                            out = await self.bookings()
                        elif u["name"] == "remember":
                            rid = inp.get("replaces")
                            out = await self.memory.remember(inp.get("note", ""), msg.author.name, today_et(),
                                                             int(rid) if str(rid or "").isdigit() else None,
                                                             type=inp.get("type"), only_in=private)
                        elif u["name"] == "forget":
                            out = await self.memory.forget(str(inp.get("note", "")), msg.author.name, admin, private)
                        elif u["name"] == "notes":
                            out = self.memory.listing(str(inp.get("find") or ""), private)
                        elif u["name"] in self.ADMIN_TOOLS and not admin:
                            out = "Only an admin (cutcarter, omgimsobricked or ahmadgaming77) can change the site."
                        elif u["name"] == "flag_shot":
                            reason = (u.get("input") or {}).get("reason") or "unreadable screenshot"
                            turn.flags.append(str(reason)[:200])
                            out = "Noted on the batch approval. The other games still go through."
                        elif u["name"] == "media_questions":
                            if not admin or self.media is None:
                                out = "Only a league admin can send media questions."
                            else:
                                out = await self.media.ask_from_chat(msg, inp)
                                if not out:
                                    turn.proposed += 1  # the note asking for a review is the whole reply
                                    out = "The questions are waiting for an admin to press Review. Say nothing more."
                        elif u["name"] in self.MOVE_TOOLS:
                            from .transactions import propose_moves
                            mv = {"kind": self.MOVE_TOOLS[u["name"]], **inp}
                            out = await propose_moves(self, [mv], msg, msg.author.name, text=f"{msg.author.name}: {question}", turn=turn)
                        elif u["name"] in ("add_game", "grade_out", "set_game_date"):
                            out = await self.propose(msg, turn, u["name"], u["input"])
                        else:
                            out = self.run_tool(u["name"], inp)
                            if got := topics.from_lookup(self, u["name"], inp):
                                turn.lookups.append(got)
                    except Exception as e:
                        log.exception("tool %s failed", u["name"])
                        out = f"Tool error: {type(e).__name__}"
                    out = str(out or "Nothing found.")[:15000]
                    results.append({"type": "tool_result", "tool_use_id": u["id"], "content": out})
                messages.append({"role": "user", "content": results})
        batch_reply = await self.flush_batch(msg, turn)
        if turn.proposed:
            return ""  # the one approval message already says everything
        if batch_reply:
            return batch_reply
        teams = self.league.known_teams(self.league.current)
        after = topics.settle(before, turn.lookups, [(n, n in teams) for n in named if n != speaker], self.league.current, final)
        self.topics.draft(msg, after)
        # Names, filters and game ids only, never what anyone wrote.
        log.info("subject from %s: %s; after: %s", how, topics.title(before) if before and before["subject"] else "none",
                 f"{topics.title(after)}, games {after['games']}, by {after['asked']}" if after else "none")
        return final or "Done."

