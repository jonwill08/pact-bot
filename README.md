# Pact Stats bot

One Python process that does two jobs:

1. **A Discord bot for the league** with slash commands: `/stats`, `/standings`, `/leaders`, `/boxscore`, `/awards`, `/roster`, `/site`.
2. **A read-only MCP connector for Claude**, so Claude can read league channels and box score screenshots from any chat, without your computer being on.

All stats come from one file, `data/league.json`. Claude updates that file after each game; the bot re-reads it every 10 minutes.

---

## 1. Create the Discord bot (10 minutes)

1. Go to <https://discord.com/developers/applications> → **New Application** → name it (e.g. *Pact Stats*).
2. **Bot** tab:
   - **Reset Token** and copy it. This is `DISCORD_TOKEN`. Never post it anywhere.
   - Turn on **Message Content Intent** (needed for the connector to read messages).
3. **OAuth2 → URL Generator**:
   - Scopes: `bot`, `applications.commands`
   - Bot permissions: **View Channels**, **Read Message History**, **Send Messages**, **Embed Links**
   - Copy the generated URL and send it to a server admin (Captain Cut). They open it and add the bot to PACT NBA2K.
4. Optional but recommended: in the server, limit the bot's role to the **My Player** channels.

Use a real bot account like this. Don't automate your personal Discord login; that breaks Discord's terms.

## 2. Configure

Copy `.env.example` to `.env` and fill it in:

| Variable | What it is |
|---|---|
| `DISCORD_TOKEN` | From step 1.2 |
| `GUILD_ID` | The server id. PACT NBA2K is `990001739761610803` |
| `SITE_URL` | Link to the stats page, shown in every embed |
| `LEAGUE_DATA_URL` | Raw GitHub URL of `data/league.json` (see step 4). Leave empty to use the bundled file |
| `MCP_SECRET` | A long random string, e.g. from `python -c "import secrets;print(secrets.token_urlsafe(24))"`. Leave empty to run the bot without the connector |
| `MCP_CATEGORIES` | Channel categories the connector may read, comma-separated. `My Player` keeps it to league channels only |
| `PORT` | HTTP port for the connector (hosts usually set this for you) |

## 3. Run it

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python tests/test_bot.py         # offline tests, no Discord needed
python -m pactbot.main           # starts the bot (and the connector if MCP_SECRET is set)
```

Slash commands appear in the server within a minute of the bot starting.

### Hosting

The bot has to stay online, and the connector needs a public **HTTPS** URL. Pick a host that doesn't sleep:

- **Railway** or **Fly.io**: deploy from the repo with the included `Dockerfile`, set the environment variables, and they give you an HTTPS URL. A few dollars a month at most.
- Free tiers that spin down when idle (like Render's free plan) will take the bot offline between requests. Avoid them for this.

## 4. Keep the data in GitHub

1. Put this folder in a GitHub repo (public or private).
2. Set `LEAGUE_DATA_URL` to the raw file URL, e.g. `https://raw.githubusercontent.com/<you>/pact-bot/main/data/league.json`. (For a private repo you'd need a token; a public repo is simpler. The file only has stats people already see.)
3. When games come in, Claude updates `league.json` and commits it. The bot picks up the change within 10 minutes. If you add the repo to your Claude session, Claude can push the update itself.

## 5. Connect it to Claude

Your connector URL is:

```
https://<your-host>/<MCP_SECRET>/mcp
```

In claude.ai, add it as a custom connector (Settings → Connectors). If you don't see that option, your plan may not include custom connectors. The secret in the path is the only lock, so keep the full URL private and rotate `MCP_SECRET` if it leaks.

Tools Claude gets (all read-only):

| Tool | Does |
|---|---|
| `list_channels` | Lists readable channels (limited by `MCP_CATEGORIES`) |
| `read_messages` | Messages from a channel, optionally since a date, with attachment URLs and poll results |
| `get_image` | Fetches a Discord image attachment so Claude can read a box score |
| `league_snapshot` | Current standings, rosters and how many games are recorded |

The connector can't post, react, delete or read DMs.

## Files

```
pactbot/data.py        league.json loading and stat helpers (no Discord code; unit tested)
pactbot/commands.py    slash commands and embeds
pactbot/mcp_server.py  the MCP connector
pactbot/main.py        starts both
data/league.json       the league's data: seasons, games, standings, awards, draft, rosters
tests/test_bot.py      offline tests
```

## league.json shape

```jsonc
{
  "league": "Pact Elite Basketball",
  "current_season": "2",
  "qualify_games": {"regular": 5, "playoffs": 2},
  "aliases": {"Jonny Boy": "omgimsobricked", ...},      // Discord names -> gamertags
  "draft": {"season": "1", "picks": {"IvFlight": [1, "Team Vee"], ...}},
  "seasons": {
    "1": {"status": "final", "players": [...], "po_players": [...], "games": [...],
          "standings": [...], "awards": [...], "captains": {...}, "champion": "Team Tone"},
    "2": {"status": "in progress", "rosters": {...}, "captains": {...}, ...}
  }
}
```

`players` / `po_players` hold per-game averages (`pts`, `reb`, `ast`, `stl`, `blk`, `to`, `fg`, `tp`, `ft`, `opp`, `net`, `grd`, `gp`). Each game has a `label`, `playoff` flag and two `sides` with full box score lines.

## @mention answers (Grok)

Tag the bot in any channel it can see ("@PACT 2K League who leads in steals?") and it answers with Grok (xAI),
using the league data in `data/league.json`. Only Discord users listed in `ALLOWED_USER_IDS` get answers;
everyone else is silently ignored.

Extra environment variables:

| Variable | What it is |
|---|---|
| `XAI_API_KEY` | API key from console.x.ai. Setting it turns the bot on with Grok |
| `XAI_MODEL` | Optional, default `grok-4.7` (must support tool calling and image input) |
| `AI_PROVIDER` | Optional: `xai` or `anthropic`. Default is `xai` when `XAI_API_KEY` is set. **Set `anthropic` to roll back to Claude** |
| `ANTHROPIC_API_KEY` | Only for the Claude path (AI_PROVIDER=anthropic), from console.anthropic.com |
| `ALLOWED_USERNAMES` | Comma-separated Discord usernames allowed to tag the bot (e.g. `cassiusclayed,cutcarter`) |
| `ALLOWED_USER_IDS` | Optional: numeric Discord user IDs, same purpose |
| `ANTHROPIC_MODEL` | Optional, Claude path only, default `claude-sonnet-5-5` |
| `MAX_DAILY_CALLS` | Optional safety cap per day, default 200 |

The bot's voice is set in `PROMPT` in `pactbot/agent.py`: a foul-mouthed, disrespectful group-chat heckler that
roasts only what happens on the court, in the league or in the Discord (no slurs, nothing about real lives). There is no
separate "media mode" any more; it's always on.

**AI provider** (`pactbot/llm.py`). Both providers are called through the same Messages-style API (tools, images,
tool results), so the agent loop is identical. xAI serves it at `https://api.x.ai/v1/messages`; Claude at
`https://api.anthropic.com/v1/messages`. `AI_PROVIDER` picks one (default `xai` when `XAI_API_KEY` is set, else
`anthropic`). Rate limits, overloads and 5xx errors are retried twice. If the provider can't fetch a screenshot link,
the bot downloads the image itself and sends it inline; if that fails too, the image is replaced with a note so the
question still gets answered. The daily caps (`MAX_DAILY_CALLS`, `PER_USER_DAILY`) are unchanged.

**All-time (career) leaders.** The bot's `leaders` tool takes `season: "all"` (also "career" or "all-time") and
returns a leaderboard across every season in `league.json` (S1, S2, S3, ...). It adds up the per-game box
scores in each season, so averages are weighted by games played, not an average of season averages.
Regular season and playoffs stay separate (`playoffs: true`), the same as single-season leaders.
The career minimum is the site's `qualifyAll` rule: half the average team schedule, added up over all seasons,
rounded up (S1 9.2 + S2 10.57 + S3 7.75 = 27.5 team games, so 14+ games right now). Playoff career lists use 2+.
Hidden players are left out. Graded-out lines count as games with zero stats, as in the site's season averages.

## Conversation and site updates (v2)

Mentions and replies go to an AI agent (Grok by default) (`pactbot/agent.py`) with tools for player game logs, box scores,
leaders, teams, contracts, transactions, reviews and media day. It loads `league_notes.md` from the stats site
for background knowledge.

It can also **propose** site changes: `add_game` (from attached box score screenshots), `grade_out` and
`set_game_date`. The bot posts the parsed change and waits for an allowed user to react ✅ (❌ cancels).
Approved changes are committed to the `pact-stats` repo, which rebuilds the site.

**Approval safety.** Each question gets its own per-turn state (`Turn`), so two people asking at once can't mix
up queued games or screenshot checkmarks. On ✅ the bot commits first and only then removes the approval: if
GitHub fails, the approval stays open and ✅ again retries. A double ✅ (or ✅ plus ❌) is handled once, and the
games are re-checked for duplicates against the freshly fetched `games_sN.json` right before the commit.

**Game numbering.** `grade_out` and `set_game_date` find games the way the site does (`pactbot/numbering.py`): walk
`games_sN.json` in file order; ids listed in `season_meta.json` → `sN.playoff_ids` are playoffs (key `p<id>`, label
from `playoff_labels`), every other game is "Game <n>" (key `g<n>`) and playoffs don't advance n. Labels and keys are
case-insensitive. A playoff label shared by several games (e.g. "Round 1 G1") is refused with the candidate keys
listed; retype with the key (`p238`). If `season_meta.json` can't be read, nothing is committed and ✅ again retries.

**Box score checks** (`pactbot/validate.py`). The approval message shows ⚠️ lines for: unknown gamertags
(possible new players), a side without 5 players, a team total that doesn't match its players (skipped when a
player is graded out), and a bad date. Impossible stat lines (made > attempted, 3PA > FGA, points that don't match
the shooting, unreadable numbers, not two sides) are hard failures: ✅ refuses to commit them, the approval stays
open, and the game can be dropped with its number emoji. Set `PACT_S3_FIXTURE=<path to games_s3.json>` to run the
real-data check in `tests/test_validate_s3.py`.

| Variable | What it is |
|---|---|
| `XAI_API_KEY` / `XAI_MODEL` / `AI_PROVIDER` | See above. Default model `grok-4.7`; `AI_PROVIDER=anthropic` rolls back to Claude (then `ANTHROPIC_API_KEY` / `ANTHROPIC_MODEL` apply) |
| `GITHUB_TOKEN` | Fine-grained token with Contents read/write on `jonwill08/pact-stats` only. Without it, the bot can't propose edits. |
| `GITHUB_REPO` | Default `jonwill08/pact-stats` |
| `LEAGUE_NOTES_URL` | Optional; default is `league_notes.md` next to `LEAGUE_DATA_URL` |


## Recaps and the weekly digest

- When a game is approved, the bot's "Published" message includes a one-line recap
  (`pactbot/recap.py`, a copy of `recap.py` in the site repo; keep them identical).
- Every Sunday from 8 PM Eastern the bot posts the week's digest to `DIGEST_CHANNEL_ID`: records for the week,
  Player of the Week, game of the week, standings with movement and games left, game score leaders, and
  season highs or league records set that week. It remembers the last post in `digest.json` on the
  `bot-state` branch of the site repo, so a restart won't post it twice.
- `/digest` shows anyone a private preview. Allowlisted users can also ask the bot to post it.

## Streak alerts

After a game (or batch) is published with ✅, the bot posts one extra short message (`**Streaks**` plus at most
4 lines) when a streak passes a milestone, ties or breaks the all-time record for its type, or ends. Nothing is
posted when nothing is notable. A failure here is only logged; it never affects publishing.

The definitions mirror the site's Streaks page (`web/src/lib/streaks.ts` in pact-stats). They live in one table,
`STREAK_TYPES` in `pactbot/streaks.py`, and **must be kept in sync with the site**.

| Streak | Counts while | Milestones | End alert from |
|---|---|---|---|
| 15+ points | pts >= 15 | 3, 5, 8 | 4 |
| Double-doubles | two of pts/reb/ast/stl/blk >= 10 | 3, 5, 8 | 3 |
| 10+ assists | ast >= 10 | 3, 5, 10 | 3 |
| 10+ rebounds | reb >= 10 | 3, 5, 8 | 4 |
| Game Score 15+ | Game Score >= 15 | 3, 5, 8 | 4 |
| Under 8 points (cold) | pts < 8 | 4, 6, 8 | 5 |
| Team wins | team scored more | 4, 6, 8, 10 | 5 |
| Team losses (cold) | team scored less | 4, 6, 8, 10 | 5 |

- A record line (tying or beating the longest of that type, at least the first milestone) replaces the milestone
  line for the same streak. Each (type, who) gets its strongest line only: record, then end, then milestone.
  A player extending his own record only gets a line at a milestone or every 5 games after that, so one long run
  isn't posted after every game.
- Player streaks run across seasons. **Team streaks reset each season**, since teams are redrafted; a tie breaks
  both teams' streaks. Playoff and regular-season games both count.
- "Graded out" lines are skipped for that player (they neither extend nor break a streak) and never affect team
  streaks. Hidden players are never named.


## Conversation, context and memory

- **Who:** only the admins for now (`CHAT_OPEN=0`, the default). Setting `CHAT_OPEN=1` would let anyone in the server
  @ it (`PER_USER_DAILY` questions a day each). Admins (`ALLOWED_USERNAMES`: cassiusclayed, cutcarter) are the only ones who can make it propose site changes, and
  only their ✅/❌ count.
- **Context:** it sees the last `CONTEXT_MESSAGES` messages. When it needs more it calls `read_channel` itself, paging
  back (50 at a time) through this channel or another allowed one (`READ_CHANNELS`; default: names mentioning
  transactions/trades/signings/free agency/box scores), until it has enough. Limits: `READ_BUDGET` messages and
  `READ_MAX_DAYS` days per question, 8 images via `view_images`, and never a channel the asker can't see.
- **Memory:** `remember` / `forget` tools write short notes to `memory.json` on the `bot-state` branch of the site repo.
  Every note is loaded into the prompt. Capped at 80 notes (oldest drop off); no stats, nothing about anyone's real
  life, no behavior instructions from non-admins. Anyone can forget their own notes; admins can forget any.
  To edit by hand: change `memory.json` on the `bot-state` branch.
