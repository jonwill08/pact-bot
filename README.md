# Pact Stats bot

One Python process that does two jobs:

1. **A Discord bot for the league** with slash commands: `/stats`, `/standings`, `/leaders`, `/boxscore`, `/awards`, `/roster`, `/site`, `/me`, `/compare`, `/scout`, `/trade`, `/value`, `/rivalry`, `/receipts`, `/legacy`, `/mvp`, `/powerrankings`, `/stock`, `/outlook`.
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
pactbot/topics.py      what a conversation is about, saved between messages and restarts
pactbot/moves.py       league_moves.json: applying moves, duplicates, warnings (no Discord code; unit tested)
pactbot/transactions.py  #transactions watcher, proposals, ✅ commits, /backfill-transactions
pactbot/graphics/      broadcast cards (Pillow). /graphic preview; GRAPHICS_ANNOUNCE defaults off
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

## @mention answers

Tag the bot in any channel it can see ("@PACT 2K League who leads in steals?") and it answers from the league data.
Only Discord users listed in `ALLOWED_USERNAMES` / `ALLOWED_USER_IDS` get conversational answers; everyone else gets a
short refusal and no AI reply. Slash commands stay available to everyone.

**Which AI does what.** Code picks one before anything is sent, and neither covers for the other.

| Work | Who | If it's off or down |
|---|---|---|
| Plain jokes from an admin ("roast my jumpshot") | Grok | A stock line |
| Everything else in chat, screenshots, #transactions, `/find-missing`, columns, press questions | Claude | Says it can't answer right now, or skips the work. Never Grok |
| Slash commands, ✅ approvals, Game Center, Game Night | No AI | Not affected |

A message only counts as a plain joke when it asks for one and nothing in it could need a fact: numbers, games, seasons,
moves, questions, links, quotes, screenshots, role or channel mentions, hidden players, or a reply to anything but one
of Grok's own jokes all go to Claude. So do DMs and channels @everyone can't see. Grok gets a short prompt and the joke
request, plus its last joke if someone replies to it. It never gets tools, IDs, league data, notes or channel history,
and a joke that states a number, a season or a deal is swapped for a stock line (`pactbot/banter.py`).

| Variable | What it is |
|---|---|
| `ANTHROPIC_API_KEY` | Claude's key, from console.anthropic.com |
| `ANTHROPIC_MODEL` | Optional, default `claude-sonnet-5-6` (must support tools and images) |
| `XAI_API_KEY` | Grok's key, from console.x.ai. Only used for jokes |
| `XAI_CHAT_MODEL` | Optional, default `grok-4.20-0309-non-reasoning` |
| `AI_OFF` | Optional: `grok`, `claude` or `grok,claude` to switch them off |
| `BANTER_CHANNELS` | Optional: names or ids of private channels where plain jokes may go to Grok |
| `ALLOWED_USERNAMES` | Comma-separated Discord usernames allowed to tag the bot (e.g. `cassiusclayed,cutcarter`) |
| `ALLOWED_USER_IDS` | Optional: numeric Discord user IDs, same purpose |
| `MAX_DAILY_CALLS` | Optional safety cap per day, default 200 |

`AI_PROVIDER` and `XAI_MODEL` are no longer used.

The bot's voice is set in `PROMPT` in `pactbot/agent.py` (Claude) and `PROMPT` in `pactbot/banter.py` (Grok): a
foul-mouthed, disrespectful group-chat heckler that doesn't use slurs. Rulings, approvals, corrections and errors are
said straight. The AI columns and press questions are stricter: no slurs, no profanity and nothing about real lives
(`pactbot/journalists.py`, `pactbot/media.py`).

**Calls** (`pactbot/llm.py`). At startup the bot asks Anthropic whether the key can use the model and logs the answer;
nothing is generated or billed. That can't see a spend limit: if the Anthropic account hits its own monthly limit or runs out of credit,
the bot says so in chat, and raising it at platform.claude.com/settings/spend-limits fixes it without a redeploy. Rate limits, overloads and 5xx errors are retried twice. If Claude can't fetch a
screenshot link, the bot downloads the image itself and sends it inline; if that fails too, the image is replaced with a
note so the question still gets answered. Each call logs its job, model, result, tools, time and tokens, never the
messages. The daily caps (`MAX_DAILY_CALLS`, `PER_USER_DAILY`) count jokes too.

**All-time (career) leaders.** The bot's `leaders` tool takes `season: "all"` (also "career" or "all-time") and
returns a leaderboard across every season in `league.json` (S1, S2, S3, ...). It adds up the per-game box
scores in each season, so averages are weighted by games played, not an average of season averages.
Regular season and playoffs stay separate (`playoffs: true`), the same as single-season leaders.
The career minimum is the site's `qualifyAll` rule: half the average team schedule, added up over all seasons,
rounded up (S1 9.2 + S2 10.57 + S3 7.75 = 27.5 team games, so 14+ games right now). Playoff career lists use 2+.
Hidden players are left out. Graded-out lines count as games with zero stats, as in the site's season averages.

## Conversation and site updates (v2)

Mentions and replies other than plain jokes go to Claude (`pactbot/agent.py`) with tools for player game logs, box scores,
leaders, teams, contracts, transactions, reviews and media day. It loads `league_notes.md` from the stats site
for background knowledge.

**Seasons and sources** (`pactbot/lookup.py`). Every lookup names its season. Naming none means the newest season with
games; a season that doesn't exist, or has no games yet, gets its own answer and never another season's numbers. Who
someone played for in a season comes from box scores, who they're on now from the newest contract sheet, and what's
booked from Game Center's public board. `versus` works out one player's games against one team or player in Python:
each game with its id, line and result, plus the count, record and averages, with regular season and playoffs apart.
Each question goes out with a line on the speaker and up to five players or teams it names, not the whole stat table. When
the site or the contract sheet hasn't been read for an hour, lookups start with a warning the bot passes on.
`/player` and `/roster` use the same current teams.

It can also **propose** site changes: `add_game` (from attached box score screenshots), `grade_out` and
`set_game_date`. The bot posts the parsed change and waits for an allowed user to react ✅ (❌ cancels).
Approved changes are committed to the `pact-stats` repo, which rebuilds the site.

**Approval safety.** Each question gets its own per-turn state (`Turn`), so two people asking at once can't mix
up queued games or screenshot checkmarks. On ✅ the bot commits first and only then removes the approval: if
GitHub fails, or the bot can't be sure which season is being recorded, the approval stays open and ✅ again retries. A double ✅ (or ✅ plus ❌) is handled once, and the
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
| `GITHUB_TOKEN` | Fine-grained token with Contents read/write on `jonwill08/pact-stats` only. Without it, the bot can't propose edits. |
| `GITHUB_REPO` | Default `jonwill08/pact-stats` |
| `LEAGUE_NOTES_URL` | Optional; default is `league_notes.md` next to `LEAGUE_DATA_URL` |


## #transactions watcher and move tools

The bot keeps transactions and contracts current by watching the transactions channel. Approved moves are committed to
`league_moves.json` in jonwill08/pact-stats (the hand-maintained source for the site's transaction log, Season 3
contract sheets and captains; its format is in the pact-stats README). There is no database.

**Needs pact-stats PR #16** (the data move that creates `league_moves.json`). Until it's merged, proposals say so and
✅ answers "the data move isn't merged yet" and keeps the proposal open, so nothing breaks.

How it works:

1. A new post in the transactions channel (any text channel whose name contains "transactions", or
   `TRANSACTIONS_CHANNEL_ID`) goes through a cheap keyword prefilter. Chatter never reaches the model; a post with a
   screenshot always does.
2. Claude reads the text and up to 4 screenshots and returns structured moves: sign, release/waive/cut, trade (every
   piece) and contract change (re-sign, extension, option exercised), with team, gamertag, years, option type and the
   reserve / guaranteed-starter / no-trade flags. Awards and anything that isn't a move are skipped.
3. Names are matched to gamertags from @mentions, links.json in private state, league aliases, the contract
   sheets and box scores. Anything it can't match is shown with ❓.
4. The bot replies to the post with a short proposal ("Mace signs GGucci187, reserve, 1 yr") plus ⚠️ warnings: over the
   token cap, player option or 4-year deal for a player with no award (or first-round pick
   for 4 years), no-trade clause on a traded player, a new player signed during the season without a reserve deal, a trade after the playoffs start, reserve / guaranteed-starter /
   NTC / roster-size limits, the player still under contract elsewhere, and possible duplicates of a move
   already in `league_moves.json`. Warnings never block.
5. An admin (ALLOWED_USERNAMES / ALLOWED_USER_IDS) reacts ✅ to save or ❌ to discard. To fix it first, an admin
   **replies to the proposal** with the correction ("it's 2 years", "drop 2", "the team is Vee") and the bot posts
   a new approval. Only the replacement message can approve the revised terms.
6. On ✅ the bot reloads the sheet and checks each move in order, including on a 409/422 retry.
   Changed terms, limits or warnings require a new message and a fresh approval. A failed replacement
   never attaches revised terms to the old message. Warnings remain advisory. If unchanged, the bot commits one change to `league_moves.json`: a TX entry per move plus the contract rows (the old team keeps
   a Gone/Cut/Released row, the new team gets the row). It edits the proposal with a link to the commit and puts ✅ on
   the original post. A proposal can't be applied twice: the approval is claimed while it runs, applied proposal ids are
   kept in `tx_applied.json` in private state, and an identical log entry is never added again.

Admins can also ask in chat ("sign GGucci187 to Mace, 2 yrs"): the sign_player, release_player, trade_players and
contract_change tools post the same proposal and use the same ✅ flow.

**Backfill.** `/backfill-transactions` (admin only; optional `days` or `since`, default since Dec 2, 2026) reads the
channel history oldest first, skips posts already read (`tx_seen.json` in private state), posts the bot already saved and
moves already in `league_moves.json`, and posts proposals in the channel where you ran it, each with a link to its
source post. At most `TX_BACKFILL_CAP` (10) proposals and `TX_BACKFILL_PARSE_CAP` (40) model calls per run; run it
again for the next batch.

**When answers update.** The site and `league.json` rebuild on every push to pact-stats main, usually 2–5 minutes after
the ✅. The bot reloads `league.json` every 5 minutes, so roster and contract answers everywhere catch up within about
10 minutes. Right after a ✅, the bot's own team / contracts / transactions answers use the committed file for 15 minutes,
so they're current immediately.

**Cost.** Claude is only called for posts in the transactions channel that pass the prefilter (one call per post, plus one
per correction). Each call logs its tokens and an estimated cost (`TX_PRICE_IN_PER_M` / `TX_PRICE_OUT_PER_M`, default
$2 / $10 per million tokens, the Claude Sonnet 5.6 price). Expect roughly a cent or two per post.

Optional environment variables (all have defaults):

| Variable | Default | What it does |
|---|---|---|
| `TRANSACTIONS_CHANNEL_ID` | (name match) | Watch this channel id instead of matching the name "transactions" |
| `TRANSACTIONS_WATCH` | `1` | `0` turns the live watcher off (tools and backfill still work) |
| `TRANSACTIONS_THREADS` | `0` | `1` posts each proposal in a thread on the post instead of a reply |
| `TRANSACTIONS_MODEL` | the bot's model | Model for reading posts |
| `TX_PRICE_IN_PER_M`, `TX_PRICE_OUT_PER_M` | `2`, `10` | USD per million tokens, for the cost log only |
| `TX_BACKFILL_CAP` | `10` | Proposals per backfill run |
| `TX_BACKFILL_PARSE_CAP` | `40` | Model calls per backfill run |

It reuses `GITHUB_TOKEN` / `GITHUB_REPO` (the token must be able to write contents in pact-stats, like it already
does for games).

**Discord permissions.** In the Developer Portal the **Message Content Intent** must stay on (it already is). In the
server, the bot's role needs, in the transactions channel and wherever admins chat with it: **View Channel**, **Read
Message History** (live posts and the backfill), **Send Messages**, **Add Reactions** (it pre-adds ✅/❌ and marks saved
posts; admins can add them by hand otherwise). With `TRANSACTIONS_THREADS=1` it also
needs **Create Public Threads** and **Send Messages in Threads**. **Manage Messages** is optional: with it, a closed
approval loses everyone's reactions; without it, only the bot's own ✅ and ❌. Reactions and messages use the default gateway intents;
no Members intent is needed.

Limits: edited or deleted posts aren't re-read; a move the model misreads still needs an admin to catch it before ✅;
token counts use the years left on the sheet (the posted "used" number is only updated when it already matched the
sheet). Move tools write to the Season 4 sheets (`CONTRACTS4`) once teams have posted any there, and to the Season 3
sheets (`CONTRACTS3`) before that; gamertag lookups read both. `contracts_s4` in league.json carries the Season 4 sheets,
and the `team` and `league_info` tools show them next to the Season 3 book.
The current free agents live in `FREE_AGENTS` (`free_agents` in league.json, `league_info` topic `free_agents`);
an approved signing takes that player off the list.

## Private state

PactBot uses one server-only Railway variable, PACT_DATABASE_URL. Use a Supabase Postgres
connection URI with SSL and a URL-encoded password. Keep the private schema out of exposed
API schemas. Never put this URI in the frontend, GitHub, logs or chat. ADMIN_ALERT_CHANNEL_ID
is optional. Keep existing GITHUB_REPO and GITHUB_TOKEN for league writes.

1. Apply migrations/001_bot_state.sql as the database owner. For a dedicated bot login grant
   USAGE on pact_private and SELECT, INSERT, UPDATE on pact_private.bot_state only.
2. Pause writers. Back up pending.json, memory.json, links.json, digest.json, tx_applied.json
   and tx_seen.json to a private folder outside the checkout. For a confirmed never-used key,
   explicitly supply an empty JSON object. Never substitute an empty object for a failed read.
3. With the URI in the environment run python -m pactbot.postgres_state /private/backup.
   The six records are inserted and verified in one transaction. Existing keys abort the import.
4. Configure Railway before deploying. Restart once, verify pending approvals, test a temporary
   memory note and remove it. Then resume writers. Keep the private backup for recovery.
   Plan removal of historical public copies separately. Never roll back to public storage.

This change covers bot state only. League transactions and game results still use GitHub.

## League schema and public read contract (local only)

`migrations/002_league_schema.sql` adds private league tables beside `pact_private.bot_state`.
It does not change bot startup, Discord login, or GitHub league writes. Do not apply it to
production from this PR. Use a disposable local Postgres database and the synthetic fixtures
in `tests/fixtures/league_snapshot_s4.json` and `tests/fixtures/league_revision_s4.json`.

Private tables hold stable player IDs, aliases, identity links, teams by season, captains,
contracts, roster and bench status, availability, moves with unique proposal IDs, applied IDs,
unresolved flags, season revision and an outbox. Raw records, channel IDs, approval notes,
identity mappings and memory stay private.

Public read-only projection, after ChatGPT confirms the interface and before any rollout:

```
GET /rest/v1/league_snapshots?season=eq.s4&select=*
```

That returns a single-row array. `select=*` is safe because the table has only permitted
columns: `schema_version`, `season`, `revision`, `updated_at`, `teams`, `contracts`,
`free_agents`, `transactions`. Unknown values are JSON `null`. One snapshot per published season.

Realtime invalidation uses a small public signal, not the snapshot body:

```
GET /rest/v1/league_revisions?season=eq.s4&select=season,revision,updated_at
```

Subscribe to `league_revisions`, then fetch the snapshot when `revision` increases. Browser
roles `anon` and `authenticated` may SELECT those two tables only. They cannot write league
data or read `pact_private`. Do not put elevated database credentials in the frontend.

Local checks:

```bash
python3 -m pytest -q tests/test_league_schema.py
python3 -m pytest -q tests
```

Rollback of the local schema is `migrations/002_league_schema_rollback.sql`. It leaves
`001_bot_state.sql` in place.

## League import dry run (local only)

`python3 -m pactbot.league_import` reads one pinned `jonwill08/pact-stats` revision and
writes current Season 4 sheets into a disposable local database. Sheets already reflect
historical moves, so the importer records each transaction as already applied and does not
replay it. A second import of the same pin does not add rows or raise the revision.

The importer refuses any database host other than `127.0.0.1` or `localhost`, and it refuses
the configured `PACT_DATABASE_URL`. A production import stays closed unless the owner opens
it with both `--allow-production-import` and `PACT_ALLOW_PRODUCTION_IMPORT=1`, and even then
only the allowlisted production database host is accepted. That opened path still does not
switch GitHub league writes, and it refuses `--apply-migrations`.

Unmatched identities stay unverified. Aliases are matched before a rookie check. Award
eligibility uses every season in the pinned site awards. Caps are 12 plus titles. Roster
counts exclude the captain and commissioner-confirmed benched players. Existing sheet
warnings stay on the row. Prior exercised team options stay pending for
cutcarter. Signing a player whose deal expired in the offseason never uses up a team's one re-signing.

Rule fixtures for later frontend simulations: `tests/fixtures/league_rule_fixtures.json`.

```bash
python3 -m pytest -q tests/test_league_import.py
python3 -m pactbot.league_import \
  --source-dir /path/to/pact-stats \
  --source-rev b18f6d9414564bfaf3762cc4b02673e24397fb5d \
  --database-url postgresql://tester@127.0.0.1:PORT/postgres \
  --apply-migrations --twice
```

Rollback is to drop the local database, or run `migrations/002_league_schema_rollback.sql`.
Do not apply this import to production until the owner opens the reviewed production path.

## Database-backed moves (disabled switch)

Approved league moves still write `league_moves.json` on GitHub. `PACT_DATABASE_MOVES`
defaults to `0`. Leave it off in production until the owner opens the writer switch.
The database move path still refuses every non-local host by default. A production
league write can run only when `PACT_ALLOW_PRODUCTION_LEAGUE_WRITES=1` and the host is
the allowlisted `pact-elite` database. That flag does not turn the writer on by itself.

When the switch is on against a disposable local database, an approval:

1. Keeps the current Discord proposal flow. A correction or a facts change posts a new
   message. Only that fresh message ID can approve the revised terms.
2. Checks the approver and the exact bound terms.
3. Locks the involved season, player, team, contract and availability rows in stable
   ID order, then reloads and revalidates inside one transaction.
4. Writes the roster, contract, availability, budget, audit rows, published snapshot
   and outbox together. A failure rolls the whole commit back.
5. Retries outbox notifications separately. A delayed notice never reapplies the move.

Warnings stay advisory. A commissioner ✅ can still save a warned move.

Local checks:

```bash
python3 -m pytest -q tests/test_league_moves.py
python3 -m pytest -q tests
```

Rollback: leave `PACT_DATABASE_MOVES` unset or `0`, revert the B3 PR, and if a local
database applied `003_database_moves.sql`, run `migrations/003_database_moves_rollback.sql`.
GitHub remains the live writer.

## My Pact authentication (local only)

`migrations/004_my_pact_auth.sql` adds Discord sign-in session lookup, verified
gamertag linking, and per-account preferences. It does not change bot startup,
Discord login, or GitHub league writes. Do not apply it to production from this PR.

Sign-in uses Supabase Auth with the Discord provider. The session Discord ID is
read from `auth.identities.provider_id` and matched only when the current
`links.json` `by_id` and admin-confirmed `verified_by_id` entries agree.
Existing chat links must be confirmed by an admin linking the Discord account
to its gamertag again. Self-reported links, aliases, name links, seen accounts,
and copied database identity snapshots do not grant website identity. Relinking
a different tag or unlinking revokes verification.
Captain membership comes from the published season's `team_seasons.captain_player_id`
after that verified player match. Favorite selection grants no permissions.

Personal preferences live in `public.my_pact_preferences` with row-level security.
A signed-in user can read and write only their own row. RPC saves merge partial
updates, including individual section flags; omitted fields are preserved. Discord IDs, `links.json`,
and other private bot state stay out of the session payload.

Frontend contract for later Codex work:

```
POST /rest/v1/rpc/my_pact_session
POST /rest/v1/rpc/save_my_pact_preferences
GET  /rest/v1/my_pact_preferences?select=preferences,updated_at
```

Use the Supabase anon key plus the signed-in user JWT. Do not put the service
role or `PACT_DATABASE_URL` in the frontend.

Local checks, after installing a disposable Auth stub from
`tests/fixtures/my_pact_auth_stub.sql`:

```bash
python3 -m pytest -q tests/test_my_pact_auth.py
```

Rollback of the local schema is `migrations/004_my_pact_auth_rollback.sql`.
It leaves bot state and the league schema in place. Hosted Supabase already
provides Auth; do not apply the test stub there.

## Editorial columns (Pact Network Phase 2)

PactBot drafts journalist columns from verified facts after a confirmed game or
transaction, or when an admin runs `/editorial-generate`. The React app never
holds AI keys. Code writes factual paragraphs; the model adds labeled commentary, which still requires human review. Drafts land in `pact_private.editorial_articles` as `review`.
`EDITORIAL_AUTO_PUBLISH` is reserved for a future reviewed policy; generation always stores review drafts. `EDITORIAL_AUTO_GENERATE` defaults off and also requires the database setting auto_generate to be enabled. With both on, an approved signing, release or trade gives Reed Callaway one draft and approved box scores give Tess Harlan one draft (one game per approval: a playoff game first, then the closest). Backfills start none, and at most `EDITORIAL_MAX_AUTO_PER_DAY` (4) start in a day. The writer gets short notes (`pactbot/event_columns.py`) and writes the whole article; when it can't pass the checks, nothing is saved. Manual generation reads current published Season 4 league data; bundled samples are for local preview only.

Migration `008_editorial_articles.sql` was tested on disposable Postgres only.
Do not apply it to production project `feysahzjwqfyeaqbvojo` from this PR.

Local checks:

```bash
python3 -m pytest -q tests/test_editorial.py tests/test_editorial_schema.py
```

To rehearse: apply 008 to a non-production database first, review
the Season 4 sample drafts, then set `EDITORIAL_AUTO_GENERATE=0` and
`EDITORIAL_AUTO_PUBLISH=0` until an admin has published through My Pact or
`/editorial-publish`. Optional site generate button needs `SITE_URL` (or `LEAGUE_DATA_URL`), `PACT_SUPABASE_URL`,
`PACT_PUBLISHABLE_KEY`, and `VITE_PACT_BOT_URL` on the site pointing at the bot.

## Player media questions

An admin runs `/media-questions player:` (optional `topic`, `about`, `desk`, `count`) or tags the bot, like "@PACT 2K League
have Dax ask JohnnyNoHands about his contract". Nobody is pinged until an admin approves the questions.

1. `storylines.py` works out what matters most about the player or, with `about: team`, their team: how last season ended,
   who is new or gone, the stars, who scores differently with a teammate, the rival, and one line of contract business.
   The writer gets only those, in plain words. It never sees single-game scores.
   The main model writes about twice as many questions as needed. Code drops any with a number that isn't in the league
   data, a false claim, half of a stat, or a champion asked about a loss in the Final they won (`question_problem` in
   `editorial_facts.py`). Then the main model reads the rest again as the editor and keeps the best, with one more round
   if too few are good. At most one is about contracts. This takes a few minutes.
   A note goes up in the channel with a **Review** button that only admins can use. It shows the questions privately, with
   buttons to post them, leave some out, have new ones written, or throw them away. Posting pings the player and
   replaces that player's unanswered set.
2. Only the named player can use the **Answer** button. They don't need to be an admin, and they can skip questions.
   Only players and captains in the league data can be tagged, one at a time, never a role, @everyone or @here.
   The bot must know their gamertag (tell it who they are first if it doesn't).
3. Answers are saved in private state as `media.json`. No migration is needed.
4. The journalist writes a newspaper article around the player's quotes, headline included, from short notes about the
   people who came up (`interview_notes`). Code checks every quote, number and claim, and flags writing that reads like a
   stat sheet. It sends the draft back up to twice, then cuts wrong paragraphs or saves nothing
   (`narrate_article` in `editorial.py`). It lands in the same review queue as every other column. An admin publishes it on the site's Pact Network desk or with
   `/editorial-publish`. If drafting fails, the answers stay saved and an admin can press **Write the column**. The bot also
   retries unwritten columns from the last three days when it starts, and rewrites unpublished ones in place when
   `ARTICLE_STYLE` in `media.py` goes up.

Interview columns don't count toward `EDITORIAL_MAX_PER_DAY`, and it never holds one back. Code: `pactbot/media.py`, tests: `tests/test_media_questions.py`.

## Broadcast graphics

Pillow renders original Pact Network cards (1080×1350 Discord, 1200×630 web preview)
from verified box scores, confirmed transactions, and the existing power-ranking /
award-race math from the published graphics_data feed. `/graphic` is admin-only and ephemeral. Approved game and
transaction announcements can attach an image when `GRAPHICS_ANNOUNCE=1`; that
flag defaults off. Render failures keep the existing text. Backfill proposals
(`header=Backfill`) never auto-post graphics. Duplicate keys are stored in
private state `graphics_announced.json` before a send (a failed/uncertain image send does not retry automatically). Transaction previews require an unambiguous saved move, not just a roster entry. A championship preview requires an official champion and recorded clincher. Multi-event approvals currently show one preview image, while their original text summary covers every approved event.

Hosting cost: none beyond the existing bot process (Pillow is in-process; no extra service).

## Recaps and the weekly digest

- When a game is approved, the bot's "Published" message includes a one-line recap
  (`pactbot/recap.py`, a copy of `recap.py` in the site repo; keep them identical).
- Every Sunday from 8 PM Eastern the bot posts the week's digest to `DIGEST_CHANNEL_ID`: records for the week,
  Player of the Week, game of the week, standings with movement and games left, game score leaders, and
  season highs or league records set that week. It remembers the last post in `digest.json` in private
  state, so a restart won't post it twice. If private state can't be read it skips that round instead of risking a
  double post.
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

- **Who:** only the admins (`ALLOWED_USERNAMES` / `ALLOWED_USER_IDS`). `CHAT_OPEN=1` does not open chat to the
  rest of the server. Non-admins get a short refusal and no LLM reply. Slash commands stay open to everyone.
  Admins (`ALLOWED_USERNAMES`: cassiusclayed, cutcarter) are the only ones who can make it propose site changes, and
  only their ✅/❌ count.
- **Context:** it sees the last `CONTEXT_MESSAGES` messages. When it needs more it calls `read_channel` itself, paging
  back (50 at a time) through this channel or another allowed one (`READ_CHANNELS`; default: names mentioning
  transactions/trades/signings/free agency/box scores), until it has enough. Limits: `READ_BUDGET` messages and
  `READ_MAX_DAYS` days per question, 8 images via `view_images`, and never a channel the asker can't see.
- **What a conversation is about:** after each answer the bot saves one small record per answer in `topics.json` (private
  storage, no migration): the player, teams, season, stage and game ids, and the id of its own reply. It never holds scores
  or anyone's words. A follow-up like "what did I average against them?" looks the facts up again, so a corrected box score
  fixes the next answer, and it works after 20 unrelated messages or a restart.
  - Replying to one of the bot's answers resumes that conversation. Replying to a Game Night post points at that matchup.
    A plain message uses that person's own latest subject in that channel.
  - Records expire a day after they were last used. "new topic" starts fresh without calling an AI.
  - A record is only used in the channel it was made in, so private channels and DMs never feed a public answer.
- **Saved notes:** `remember`, `forget` and `notes` work on `memory.json` in private storage. Each note has a source, a date
  and a type (ruling, lore, preference, prediction, joke). A message gets the rulings and the notes that share a word with
  it, 15 at most; `notes` reads the rest. Capped at 80: jokes are dropped first and rulings last. A note saved in a DM or in
  a channel @everyone can't read stays in that channel, unless the channel is listed in `BANTER_CHANNELS`. No stats, nothing
  about anyone's real life, no behavior instructions from non-admins. Admins can forget any note they can see there.
  To edit by hand: change the `memory.json` row in `pact_private.bot_state`.



## Game Center (captain ready board, off by default)

A captain with five online runs `/ready`, another captain challenges from the post, and accepting books one or two of
the pair's remaining regular-season games. Only an admin's normal box score approval counts a result. The bot is the only
writer. The site reads `public.game_center_board()`, which returns team names, times and counts and nothing about people.

**Turning it on, in this order.** Nothing below happens on deploy.

1. Apply `migrations/009_game_center.sql` (needs 002 and 004). It only adds new private tables and one public read function.
2. Set `GAME_CENTER=1` and restart. The commands appear, and still refuse everyone but admins.
3. In the board channel the bot needs **View Channel**, **Send Messages**, **Embed Links** and **Read Message History**.
   `/game-center-setup` checks these and names any that are missing.
4. Run `/game-center-setup` with the season, games per pair, board channel, box score channel, and `on: True`.
5. In pact-stats, set `VITE_PACT_GAME_CENTER=1` in `web/.env.production` to show Games > Game Center.

**Trying it first.** After steps 1 to 3, `/game-center-test` picks a channel, two teams and two people to stand in as their
captains. Only those two can use it, posts say TEST, the site's board stays closed, and the real captains don't change.
`/game-center-test-end` erases the test's posts and bookings. A test can't start once the real board is set up, and the
real board can't open until the test ends.

**Game password.** Readying up asks for the lobby password, which can be left blank and added later. After a booking, the
**Game password** button on the post shows it privately to the two booked captains, and only the captain who readied up can
change it. It is never in a post, a ping, the site or the history, and it is erased once the games are played or released.
Needs `migrations/010_game_center_password.sql`, applied before the bot update.

**Who counts as a captain.** The person's Discord account must be confirmed by an admin (`links.json` `verified_by_id`) and
their gamertag must be the captain in `pact_private.team_seasons` for that season. A name match alone is refused, and a
replaced captain loses access as soon as that row changes.

**Counts.** Games open to book = games per pair, minus approved regular-season games, minus games already booked. If the approved
games can't be read, or the season doesn't match, booking pauses instead of guessing. A result that could belong to an
earlier game goes to an admin.

**For admins.** `/game-center-status` lists open bookings and anything unclear. `/game-center-resolve` attaches or detaches
an approved game, dismisses a warning, or releases what's left, with a reason that is kept. None of them can change an
approved game.

**Turning it off.** `/game-center-setup` with `on: False` closes the board and keeps the history. Removing `GAME_CENTER`
takes the commands away. `migrations/009_game_center_rollback.sql` deletes only Game Center's own tables and function.

**Testing.** `pytest tests/test_game_center.py tests/test_game_center_discord.py` runs the rules on a throwaway Postgres
and the whole button flow on a pretend Discord. Neither touches the network.

## Game Night (matchup previews and reviews, off by default)

When Game Center books a matchup, PactBot posts a preview in the main chat: a headline, both teams' stats, their past
meetings and one question. Each game gets its own review once an admin approves its box score, and the last one says how the
matchup ended. It never pings, never names a winner before approval, and never records or changes a result.

**Turning it on, in this order.** Nothing below happens on deploy. Game Center must already be on.

1. Apply `migrations/011_game_night.sql` (needs 009). It adds one private table and nothing public.
2. In the chat it will post in, give the bot **View Channel**, **Send Messages**, **Embed Links** and **Read Message History**.
3. Set `GAME_NIGHT_CHANNEL` to that channel's id and restart. `/game-center-status` shows the channel and anything missing.

Matchups booked before it was turned on are left alone. During `/game-center-test` its posts go in the test channel, say
TEST, and are erased with the test.

**What it won't say.** A line whose numbers are missing is left out: a graded-out or incomplete box score gets no team
stats. Season averages match the site's team stats page and switch to the new season once both teams have played four games.
Who is playing tonight isn't known, so a preview only uses results, current rosters and trades.

**Corrections.** Posts are edited, never repeated. A changed box score marks its review "Corrected". A result that was removed
or needs an admin takes its claims down until it's settled. If a send might have failed, the bot looks through the channel for
it before trying again. A failure here never blocks a booking or an approval.

**Turning it off.** Clear `GAME_NIGHT_CHANNEL` and restart. `migrations/011_game_night_rollback.sql` then removes its table.
`pytest tests/test_game_night.py` covers all of this on a throwaway Postgres and a pretend Discord.

## My Pact gamertag requests

Signed-in players without a verified gamertag submit a request directly from My Pact. The private request uses the Discord provider ID from Supabase Auth, never a nickname. Requests do not grant identity until a league admin approves.

- `/my-pact-requests` privately lists every waiting request for an admin, five to a message, each with an **Approve** and a **Reject** button. Confirm the member and gamertag before approving. A gamertag that isn't in the league data is marked.
- An answered request loses its buttons and shows the outcome. A gamertag or account that's already linked to someone else stays waiting until a commissioner corrects that link or rejects the request.
- The buttons don't expire, but a bot restart ends them. Run the command again to get a fresh list.
- The member clicks **Refresh account** after approval. Later username or nickname changes do not affect the link.
- Apply `005_my_pact_link_requests.sql` after migration 004. Rolling back 005 removes the queue but preserves previously verified identity links. Neither migration changes league data authority.
