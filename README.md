# Jarvis 3.5 🤵

Jarvis is a Discord bot you simply **talk to**. There are no slash commands to
memorise: mention him, reply to him, or start with a wake phrase, and an AI agent
with access to a large, permission-aware action registry plans and performs the
work. He can moderate, organise channels and roles, run community systems, play
minigames, search the web, and answer questions — while checking permissions,
asking for confirmation, and writing an audit trail.

Jarvis 3.5 turns the old dashboard into a complete **control room** website:
change Jarvis's avatar, banner, bio, username and presence, manage AI models and
settings, set the default prompt, review usage, configure each server, read live
logs, and update Jarvis from GitHub without touching the terminal.

```
"hey jarvis, lock #general and tell everyone why"
"jarvis, give the Helper role to everyone who reacted to the rules message"
"oi jarvis, start a blackjack game"
"jarvis, remute the guy who keeps spamming and log it"
```

Repository: <https://github.com/0pl1v10n/Jarvis-for-discord>  
Releases: <https://github.com/0pl1v10n/Jarvis-for-discord/releases>

---

## What's new in 3.5

- **Full control room website** at `http://127.0.0.1:8787` with dedicated pages:
  Overview, Profile & Presence, AI Models, Usage, Servers, Jarvis Settings,
  Updates, and Logs. It logs clearly when it starts:
  `Website online at http://127.0.0.1:8787 — 3.5 control room is ready`.
- **Profile & presence control**: upload or remove the bot avatar and banner,
  change the username, write a bio that is also injected into Jarvis's prompt,
  and pick `online`, `idle`, `dnd`, or `invisible` plus an activity
  (listening, playing, watching, competing, streaming, or none). Saved presence
  is restored on startup.
- **Jarvis Settings page**: replace the default persona prompt and override live
  AI behaviour (temperature, token limits, tool rounds, history, cooldowns,
  session length, auto-actions) without editing `.env` or restarting.
- **Self-updater**: checks the GitHub repository's `VERSION` and latest release.
  When a newer version exists it asks in the logs and console whether Jarvis
  should update. **Yes** downloads the update, preserves secrets/data, and
  restarts automatically. **No** skips that version until a newer one appears.
  The Updates page provides Check now / Update now / Skip this version and an
  automatic-check toggle.
- **Natural conversation only**: all slash commands were removed. Everything is
  done by talking to Jarvis or through the control room.
- **Existing v3 strength preserved**: per-server isolation, response ownership,
  permission honesty, confirmations, usage tracking, and Discord channel
  storage remain intact.

---

## Highlights

- **Control room website.** One dependency-free page served by Jarvis itself.
  It shows live bot state, profile preview, presence editor, model health and
  pinning, usage charts, per-server config, prompt and AI settings, updater
  controls, and searchable logs. No CDN, no external fonts, no chart library.
- **Gemini-first, never Gemini-only.** Automatic failover across every
  configured provider and model. Rate-limited, missing, or hanging models are
  cooled down and Jarvis transparently moves to the next one.
- **27 tool groups / 259 actions.** One coherent action registry with risk
  levels, Discord permission checks, confirmation prompts, moderator approval,
  and audit logging.
- **Multi-server isolation.** Config, log and approval channels, roles, session
  length, auto-action mode, and game category are stored per server. Friends'
  servers never inherit the home server's moderation defaults.
- **Honest permission failures.** Jarvis checks its own permissions first,
  reports the missing permission, names the resolved target, and suggests close
  matches when a name is ambiguous.
- **1,379 wake phrases**, plus mentions and replies.
- **14 interactive minigames** with buttons and menus.
- **Persistent community systems**: welcome/goodbye, autorole, autoresponses,
  logging, leveling, reaction roles, starboard, temp voice, reminders,
  giveaways, tickets, economy, scheduled unbans, and stat counters.
- **Discord channel storage.** Data lives in a private per-server category as
  JSON snapshots — no local database required.
- **Honest, safe self-updates.** Code and docs are replaced; `.env`, tokens,
  runtime settings, usage history, databases, caches, and logs are preserved.

---

## Requirements

- Python **3.10+**
- A Discord application with a bot token
- At least one AI provider key (Gemini recommended)
- `ffmpeg` on `PATH` for music/voice playback (optional)
- `PyNaCl` and `yt-dlp` for voice/music extras (optional)

```bash
cd "Jarvis 3.5"
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Optional voice/music extras:

```bash
pip install PyNaCl yt-dlp
# install ffmpeg with your package manager
```

---

## Discord setup

1. Create an application at <https://discord.com/developers/applications>.
2. **Bot → Privileged Gateway Intents**: enable **Message Content** and
   **Server Members**. Enable **Presence** only if you set
   `ENABLE_PRESENCES=true`.
3. Invite the bot with the `bot` scope. Grant `Administrator` for the full
   feature set, or the specific permissions you want Jarvis to use.
4. Put Jarvis's role above any roles it must manage.
5. To use the control room's avatar/banner/username controls, the bot must be in
   your developer team / application. Bio changes are saved locally and also
   sent as the application description; if Discord rejects that, the local bio
   and prompt injection still work.

---

## Configuration

Copy the template and edit it:

```bash
cp .env.example .env
$EDITOR .env
```

Real environment variables always win. Jarvis also loads `.env` from the
project root and the legacy `v1/ai/gemini/.env`; the token can come from
`token.txt` beside `run.py` or the legacy `v1/token.txt`, and `GUILD_ID` from
`serverID.txt`.

### Minimum

```dotenv
DISCORD_TOKEN=...          # or token.txt
GEMINI_API_KEY=...
```

`GUILD_ID` is optional. It defines the home server that inherits environment
defaults; other servers remain independently configured.

### Control room

```dotenv
JARVIS_WEB_ENABLED=true
JARVIS_WEB_HOST=127.0.0.1
JARVIS_WEB_PORT=8787
# Required before exposing the control room beyond localhost.
JARVIS_WEB_TOKEN=
# Optional local state path (bio, presence, prompt, AI overrides, updater state).
# JARVIS_STATE_PATH=jarvis_runtime.json
```

Open `http://127.0.0.1:8787` after startup. If `JARVIS_WEB_TOKEN` is set, the
first visit asks for it and stores an `HttpOnly`, `SameSite=Strict` cookie. The
token can also be supplied once as `http://127.0.0.1:8787/?token=YOUR_TOKEN`.
Jarvis refuses to bind to a non-loopback address without a token. Usage history
is written to `jarvis_usage.json` (override with `JARVIS_USAGE_PATH`); it holds
counts and model names only, never message content. Runtime settings are stored
in `jarvis_runtime.json` (override with `JARVIS_STATE_PATH`); it never contains
API keys or the Discord token.

### Self-updater

```dotenv
JARVIS_UPDATE_CHECK=true
JARVIS_UPDATE_INTERVAL_HOURS=6
JARVIS_UPDATE_REPO=0pl1v10n/Jarvis-for-discord
JARVIS_UPDATE_BRANCH=main
```

- Checks run in the background after startup and then at the configured interval
  (minimum 5 minutes).
- A check reads `VERSION` on the configured branch and the latest GitHub release,
  and picks the highest semantic version.
- When a newer version exists, Jarvis logs:
  `Update available: Jarvis v3.5.0 -> vX.Y.Z. Should Jarvis update to the latest version?`
  In an interactive console Jarvis also prompts `Update Jarvis now? [y/N]:`.
  - **Yes** downloads `https://github.com/<repo>/archive/refs/heads/<branch>.zip`,
    copies the new code over the installation while preserving `.env`,
    `token.txt`, `serverID.txt`, `jarvis_runtime.json`, `jarvis_usage.json`,
    databases, caches, and logs, then restarts `run.py` automatically.
  - **No** remembers that version as skipped so Jarvis does not ask about it
    again. A newer version prompts again.
- Non-interactive deployments (systemd, Docker) still log the warning; use the
  control room's **Updates** page to apply or skip.
- The control room can disable automatic checks, check now, skip, or update now.
- The updater only installs code present on the configured public repository;
  it never uploads your files anywhere.

### Recommended Gemini settings

```dotenv
GEMINI_MODELS=gemini-3.5-flash,gemini-3.5-flash-lite
GEMINI_AUTO_DISCOVER=true
AI_REQUEST_TIMEOUT=45
```

Older model IDs such as `gemini-2.5-flash` may be retired or return 404. The
router cools down bad models and keeps moving through the chain; auto-discovery
appends newly available Gemini models as extra failover capacity.
`GEMINI_MODEL` (singular) is accepted as a legacy alias for one model.

### Models that balance latency and cost

- Gemini flash/lite models accept `thinkingBudget=0` (or no special config for
  lite), keeping responses fast. Jarvis sends the right field per model.
- Pro/Gemma models do not accept `thinkingBudget`; Jarvis leaves them alone.
- Models that spend their entire budget on hidden reasoning and return an empty
  `MAX_TOKENS` response are treated as failed so another model can answer.

### Selecting providers

Any provider with a key is enabled automatically. Precedence is controlled by
`AI_PROVIDER_ORDER`; the full model order can be pinned with `AI_MODEL_CHAIN`.

```dotenv
AI_PROVIDER_ORDER=gemini,openrouter,groq,openai,anthropic,mistral,deepseek,together,xai,ollama,lmstudio
# Explicit chain (provider:model, comma separated):
# AI_MODEL_CHAIN=gemini:gemini-3.5-flash,openrouter:google/gemini-2.5-flash,ollama:llama3.2
```

Supported provider presets:

| Provider | Kind | Key variable |
| --- | --- | --- |
| Gemini | `gemini` | `GEMINI_API_KEY` |
| OpenRouter | OpenAI-compatible | `OPENROUTER_API_KEY` |
| Groq | OpenAI-compatible | `GROQ_API_KEY` |
| OpenAI | OpenAI-compatible | `OPENAI_API_KEY` |
| Anthropic | `anthropic` | `ANTHROPIC_API_KEY` |
| Mistral | OpenAI-compatible | `MISTRAL_API_KEY` |
| DeepSeek | OpenAI-compatible | `DEEPSEEK_API_KEY` |
| Together | OpenAI-compatible | `TOGETHER_API_KEY` |
| xAI | OpenAI-compatible | `XAI_API_KEY` |
| Ollama | OpenAI-compatible | `OLLAMA_ENABLED=true` |
| LM Studio | OpenAI-compatible | `LMSTUDIO_ENABLED=true` |
| Custom / extra | OpenAI-compatible or Anthropic | `CUSTOM_*` or `PROVIDERS_JSON` |

Custom endpoint:

```dotenv
CUSTOM_NAME=nvidia
CUSTOM_BASE_URL=https://integrate.api.nvidia.com/v1
CUSTOM_API_KEY=...
CUSTOM_MODELS=meta/llama-3.1-70b-instruct
```

Multiple extra providers:

```dotenv
PROVIDERS_JSON=[{"name":"nvidia","kind":"openai","base_url":"https://integrate.api.nvidia.com/v1","api_key":"...","models":["meta/llama-3.1-70b-instruct"]}]
```

### Failover behaviour

- A healthy model is remembered and reused.
- 429/quota → 15-minute cooldown for that model, then the next model/provider.
- 404/unknown model → 6-hour cooldown.
- 5xx/network/timeout → progressive cooldown (max 10 minutes).
- Invalid key/permission → provider disabled for 24 hours; others continue.
- Total failure does **not** shut the bot down by default; it reports the
  failure, retries on the next message, and recovers automatically.
- The control room's **AI Models** page shows the chain, current model,
  cooldowns, and last errors. Pin a model (remembered across restarts),
  enable/disable one, reset one, or reset all health without restarting.

---

## Running

```bash
cd "Jarvis 3.5"
python run.py
```

or:

```bash
python -m jarvis
```

On startup Jarvis logs the configured AI providers and then the control room:

```
Website online at http://127.0.0.1:8787 — 3.5 control room is ready
```

Logs go to stdout and the last lines are available in the control room's Logs
page. `LOG_LEVEL=DEBUG` adds provider and router detail. Data is stored in a
private Discord category named `Jarvis Data` (configurable with
`JARVIS_DATA_CATEGORY`). If an old `DATABASE_PATH` SQLite file exists, it is
read once on first startup to migrate existing data into channels and then
never written again.

Keep it running with systemd, Docker, or your process manager of choice. Example
systemd unit (adjust the paths to your install):

```ini
[Unit]
Description=Jarvis 3.5 Discord bot
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/home/laurence/Projects/Jarvis/Jarvis 3.5
ExecStart=/home/laurence/Projects/Jarvis/Jarvis 3.5/.venv/bin/python run.py
Restart=always
RestartSec=5
EnvironmentFile=/home/laurence/Projects/Jarvis/Jarvis 3.5/.env

[Install]
WantedBy=multi-user.target
```

Because the self-updater restarts Jarvis by replacing the running process,
`Restart=always` is a good safety net. In a service manager, updates are applied
from the control room's **Updates** page (the console is non-interactive there).

---

## Control room

One local page, no external scripts, fonts, or chart libraries. Start Jarvis
and open `http://127.0.0.1:8787` (or the URL printed in the logs). The sidebar
shows the bot's live status, current model, and `Website online · …`.

### Overview

Live KPIs (current model, Discord status, servers, 24-hour requests/tokens,
gateway latency and uptime), public profile summary, quick presence buttons,
active model chain, recent logs, and a server list.

### Profile & Presence

- **Avatar and banner** — upload PNG, JPG, GIF, or WebP (max 8 MB) or remove
  them. Changes apply to the live Discord bot immediately.
- **Username** — 2–32 characters. Discord rate-limits username changes, so
  occasional rejections are normal and reported in a toast.
- **Bio** — up to 400 characters. Saved locally, shown on the profile card and
  overview, and injected into Jarvis's system prompt as `PUBLIC PROFILE BIO`.
  Jarvis also tries to sync it to Discord as the application description; if
  Discord rejects that, the bio is still saved and used locally, and the page
  reports the warning honestly.
- **Presence** — choose `Online`, `Idle`, `Do Not Disturb`, or `Invisible`.
  Discord bots cannot truly disconnect from the gateway on demand, so
  **Invisible** is used to appear offline while Jarvis stays connected and
  answers DMs/mentions. Set an activity type (listening, playing, watching,
  competing, streaming, or none), activity text (max 128 characters), and a
  stream URL for streaming. Saved presence is restored every startup.

A live preview updates as you edit. Everything is saved with the **Save
profile** and **Save presence** buttons.

### AI Models

The active model chain with health dots, cooldowns, failure counts, and last
errors. Per model: **Use** (pin it across restarts), **Disable/Enable**, and
**Reset**. **Reset all health** clears every cooldown/failure and re-enables all
models. The available-models list includes configured and auto-discovered models
with search and one-click **Use** / **Add & use**. Provider status shows which
presets are configured; API keys are never sent to the page.

### Usage

Token and request charts over 1 hour, 6 hours, 24 hours, or 7 days, a provider
filter, toggle between tokens and requests, KPI cards, and a per-model request
breakdown. Counts survive restarts in `jarvis_usage.json`.

### Servers

Per-server cards with isolated values: auto actions without a wake word,
follow-up session length, log channel, approval channel, moderator role, admin
role, and game category. Changes apply immediately and only to that server.

### Jarvis Settings

- **Default prompt** — replaces the built-in `PERSONA` section of Jarvis's
  system prompt (up to 12,000 characters). Safety rules, tool rules, tool
  catalogue, and live context stay active. Leave empty or press **Use built-in
  persona** to restore the default. The built-in persona is shown for reference.
- **AI behaviour** — live overrides for temperature, max output tokens, max
  tool rounds, history messages, history characters, cooldown seconds, session
  seconds, and auto-actions without a wake word. The effective values apply
  immediately to new requests; the `.env` values remain the defaults.
  **Restore .env defaults** clears all overrides. Overrides are stored in
  `jarvis_runtime.json` and never include API keys.

### Updates

Shows installed and latest versions, last check time, release notes, skipped
version, last updater-installed version, and any error. Buttons: **Check now**,
**Update now**, **Skip this version**, and **Open on GitHub**. A checkbox toggles
automatic checks. After **Update now**, the page watches `/api/health` and tells
you when Jarvis is back online.

### Logs

The last 500 log lines with level filtering, text search, follow-tail, and
manual refresh. Includes the `Website online at …` line and updater prompts.

### Security defaults

- binds to `127.0.0.1` only;
- refuses to bind to a non-loopback address without `JARVIS_WEB_TOKEN`;
- token-protected requests use an `HttpOnly`, `SameSite=Strict` cookie;
- mutating requests require the `X-Requested-With: jarvis-web` header, blocking
  simple cross-site form posts;
- the panel and its APIs never return API keys or the Discord token.

For remote access, keep the bind address on localhost and use an SSH tunnel
(`ssh -L 8787:127.0.0.1:8787 user@host`) or a reverse proxy with its own
authentication. Do not expose the port directly to the internet.

---

## Talking to Jarvis

Natural language is the only interface. Call him however feels natural:

```
jarvis
hey jarvis
oi jarvis
hello there jarvis
mr jarvis
jarvis, please
good morning jarvis
wake up jarvis
```

Jarvis also responds to:

- an `@mention`
- a reply to one of his messages
- any of **1,379** generated wake phrases

A wake phrase starts a short conversational session. Once engaged, follow-ups
can omit the name until the session expires. The default is
`JARVIS_SESSION_SECONDS=240`; each server can override its own value in the
control room's **Servers** page or by asking Jarvis to change its guild
settings. Set `AUTO_ACTION_WITHOUT_WAKE=false` if you want actions to require an
explicit wake word or mention every time. In a multi-server deployment the
environment value applies only to the home server; other servers stay
mention-driven until their own setting is changed.

---

## Minigames

Just ask:

```
jarvis, play wordle
jarvis, blackjack
jarvis, start a reaction test
```

| Game | Key |
| --- | --- |
| 🪨 Rock Paper Scissors | `rps` |
| 🪙 Coin Flip | `coinflip` |
| 🎱 Magic 8-Ball | `8ball` |
| 🎲 Dice | `dice` |
| 🎰 Slots | `slots` |
| ❓ Trivia | `trivia` |
| 🪢 Hangman | `hangman` |
| 🟩 Wordle | `wordle` |
| ⭕ Tic-Tac-Toe | `tictactoe` |
| 🔴 Connect Four | `connect4` |
| 🃏 Blackjack | `blackjack` |
| ⬆️ Higher or Lower | `higherlower` |
| 🧠 Memory | `memory` |
| ⚡ Reaction Test | `reaction` |

Games use Discord UI buttons and menus, work in channels or private game
channels, and time out after `GAME_IDLE_TIMEOUT` seconds.

---

## What Jarvis can do

The natural-language agent can call any of these tool groups:

| Group | Capabilities |
| --- | --- |
| `manage_member` | info, warn/notes, timeout, kick, ban, softban, tempban, unban, nickname, role add/remove, DM, voice mute/deafen/move |
| `manage_channel` | create/delete/rename/move/clone, lock/unlock, slowmode, topic, NSFW, bitrate, permission overwrites, sync |
| `manage_category` | create/delete/rename categories and reorder them |
| `manage_thread` | create, delete, rename, lock, archive, add/remove members |
| `manage_roles` | list/info/members, create, delete, rename, colour, hoist, mentionable, permissions, position |
| `manage_server` | server info/settings, icon/banner/splash, verification, AFK, system/rules/updates channels, notifications, locale, widget |
| `manage_invites` | create/list/delete invites |
| `manage_webhooks` | create/edit/delete webhooks and send messages through them |
| `manage_expressions` | emoji/sticker creation, rename, delete |
| `manage_events` | scheduled events |
| `manage_automod` | automod rules and keyword filters |
| `manage_message` | send, reply, edit, delete, purge, pin, react, embed, poll, download |
| `bulk_message` | clear reactions, delete a user's recent messages, forward messages |
| `manage_community` | welcome/goodbye, logging, autoroles, autoresponses, reaction roles, starboard, counters, temp voice |
| `manage_tickets` | panels, open/claim/close/add/remove/transcript |
| `manage_leveling` | rank, leaderboard, XP config, reset, role rewards |
| `manage_economy` | balance, daily, work, pay, gamble, leaderboard, admin set/add/reset |
| `manage_giveaway` | create, end, reroll, cancel, entries |
| `manage_reminder` | create, list, cancel, clear |
| `manage_voice` | join/leave, play/search/queue, skip/stop/pause, volume, loop, shuffle |
| `play_game` | launch any minigame and record results |
| `game_stats` | per-user stats and leaderboards |
| `get_info` | members, channels, roles, server, avatar/banner, emojis, boosters, bans, invites, audit log, permissions, messages |
| `diagnose` | overview, permissions, hierarchy, channel access, AI health, last action |
| `guild_settings` | show or change per-server auto actions, session length, log/approval channels, mod/admin roles, game category |
| `utility` | ping, uptime, time, math, encoding, passwords, UUIDs, weather, define, search, translate, summarize, rewrite, explain |

---

## Permissions, confirmations, and audit

Every action declares a risk level:

| Risk | Who can run it without approval |
| --- | --- |
| 🟢 Safe | everyone |
| 🔵 Low | a member |
| 🟡 Moderate | a moderator |
| 🟠 High | an administrator |
| 🔴 Critical | the server owner |

- The requester must have the matching Discord permission (or be owner/admin).
- Destructive actions ask for an explicit confirmation first (buttons or a plain
  “yes”). Role changes and nickname changes always confirm the resolved target
  and the exact change.
- Jarvis also checks his own permissions before attempting a Discord call. If he
  cannot do something, he names the missing permission and the remedy instead of
  retrying blindly or pretending it worked.
- If a member or role name is ambiguous, Jarvis lists the closest matches rather
  than acting on the wrong target.
- If the requester lacks permission, a qualified moderator/administrator can
  approve the request instead of executing it immediately.
- Every action is written to the audit table. If a log channel is configured for
  that server, a human-readable copy is posted there too.
- Jarvis never grants himself permissions or acts outside his own Discord role
  hierarchy.

Optional home-server IDs:

```dotenv
LOG_CHANNEL_ID=...
APPROVAL_CHANNEL_ID=...
MOD_ROLE_ID=...
ADMIN_ROLE_ID=...
GAME_CATEGORY_ID=...
OWNER_IDS=...
```

---

## Default prompt and AI settings

The built-in persona defines Jarvis's tone: a composed, loyal, dry-witted butler
who is concise in chat and careful with destructive actions. The **Jarvis
Settings** page lets you replace that persona with your own default prompt. When
a custom prompt is set, it replaces only the `PERSONA` block of the system
prompt; the behaviour rules, safety constraints, tool instructions, tool
catalogue, server context, user context, and public bio are still included. That
keeps a custom prompt powerful without letting it disable confirmations or
permission checks.

AI behaviour values can be overridden live and are stored in
`jarvis_runtime.json`. `.env` remains the source of deployment defaults, and
**Restore .env defaults** returns to them. Because overrides are not secrets,
they survive restarts and self-updates. API keys and tokens are never stored in
the runtime file.

---

## Self-updater details

The updater is enabled by default and checks about 8 seconds after startup,
then every `JARVIS_UPDATE_INTERVAL_HOURS` (minimum interval 5 minutes).

1. It fetches `VERSION` from the configured branch and the latest release from
   the GitHub API, chooses the highest semantic version, and compares it with the
   running `VERSION` file.
2. If newer, it records the available version and notes, logs the update warning
   and question, and — when the console is interactive — waits for `y/N` without
   blocking the bot's event loop.
3. **Yes** downloads the branch zip, validates it contains Jarvis's source tree
   and `run.py`, safely extracts it over the installation directory while
   skipping protected names and directories, records the installed version, and
   restarts the current Python interpreter with `run.py`.
4. **No** stores that version as skipped so Jarvis will not prompt for it again.
   A newer version will prompt again. You can still install a skipped version
   manually from the control room.
5. Failures are logged, surfaced on the Updates page as `apply_error`, and do
   not alter the running installation or stop the bot.

Protected items that are never overwritten: `.env`, `.env.*` (except
`.env.example`), `token.txt`, `serverID.txt`, `jarvis_runtime.json`,
`jarvis_usage.json`, `jarvis_update.json`, `*.db*`, `*.log`, `*.sqlite*`,
`*.pyc`, and the `.git`, `__pycache__`, `.venv`, `venv`, and `node_modules`
directories. The updater never reads or transmits your local files.

`JARVIS_NO_RESTART=1` is a testing escape hatch that applies an update without
exec'ing a new process.

Releases must bump `VERSION` in the repository root so running copies can detect
the new version. `jarvis/version.py` also carries the version for display.

---

## Storage

Jarvis does not require a local database. It creates a private category in each
server and lazily creates one text channel per data domain the first time that
domain is used:

| Channel | Holds |
| --- | --- |
| `#jarvis-levels` | XP, message counts, and last-XP timestamps |
| `#jarvis-economy` | balances, daily/work cooldowns |
| `#jarvis-warnings` / `#jarvis-notes` | moderation records |
| `#jarvis-config` | welcome/logging/leveling/ticket/starboard settings |
| `#jarvis-autoresponses` | trigger/reply rules |
| `#jarvis-reaction-roles` | reaction-role mappings |
| `#jarvis-reminders` | personal reminders |
| `#jarvis-giveaways` / `#jarvis-giveaway-entries` | giveaways and entries |
| `#jarvis-tickets` | ticket state |
| `#jarvis-scheduled-actions` | timed unbans and similar jobs |
| `#jarvis-game-stats` | minigame records |
| `#jarvis-audit` | action audit history |
| `#jarvis-starboard` | starboard message mappings |

The newest message in each channel is a JSON snapshot attachment. The update
sequence is crash-safe:

1. Jarvis updates the in-memory record (for example a user's XP/level).
2. It uploads a complete new snapshot of that domain to the matching channel.
3. Only after the upload succeeds does it delete the previous snapshot.

If Discord is unavailable mid-update, the old snapshot remains. On startup
Jarvis reads snapshots back into memory. The AI never manages these channels
itself: it calls the normal actions, and the store performs the lookup and
persistence.

```dotenv
JARVIS_DATA_CATEGORY=Jarvis Data
JARVIS_DATA_FLUSH_SECONDS=2
```

`JARVIS_DATA_FLUSH_SECONDS` coalesces bursts (for example XP from busy chat)
into one snapshot upload. Ask Jarvis about storage status, or to set up or
refresh the data channels. The category denies `@everyone` by default;
Jarvis's own role is granted access.

---

## Design notes

- **Natural language is the only interface.** There is no slash command tree;
  the AI agent calls the same action registry directly. New capabilities only
  need to be registered once.
- **Providers are raw REST adapters** (no vendor SDKs), so adding a provider is a
  small config entry or one class.
- **Failover is per request.** The router holds a lock around generation so two
  requests cannot race the current-model pointer, while health state persists
  across requests.
- **State lives in Discord channels**, so giveaways, tickets, reminders,
  reaction roles, and persistent views survive restarts. The in-memory index is
  hydrated from channels on startup; writes are coalesced and uploaded as JSON
  snapshots by a background flusher.
- **Persistent views use stable custom IDs** (`jarvis:ticket:*`,
  `jarvis:giveaway:<id>:enter`) and are re-registered on startup.
- **Server state is keyed by guild.** Per-guild config lives in that guild's own
  config domain, so a home-server default cannot leak into a friend's server.
- **The control room reads the same live objects the bot uses.** Model health
  comes from the router, guild settings from the config store, usage from the
  router's accounting, and runtime state from `jarvis_runtime.json`.
- **Version is read from `VERSION`.** Bump it for every release so the
  self-updater can detect the update.

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `No Discord token found` | Set `DISCORD_TOKEN` or create `token.txt` beside `run.py`. |
| `No AI provider configured` | Set `GEMINI_API_KEY` or another provider key. |
| Bot ignores messages | Enable **Message Content** intent; use a wake phrase, mention, or reply. |
| `PrivilegedIntentsRequired` | Enable **Server Members** intent (and Presence if enabled). |
| Control room won't start | Check `JARVIS_WEB_PORT` (default `8787`). If binding beyond localhost, set `JARVIS_WEB_TOKEN`. |
| Control room says unauthorized | Open `http://127.0.0.1:8787/?token=YOUR_TOKEN` once, or clear the `jarvis_web` cookie. |
| Website online message missing | Look for `Website online at ...` in startup logs; check `JARVIS_WEB_ENABLED=true` and that the port is free. |
| Profile changes rejected | Discord may limit username changes or reject an image; the error toast reports the exact reason. Bio is still saved locally if only the Discord description sync fails. |
| Presence shows Invisible | Choose Online/Idle/DND on the Profile & Presence page. Invisible is intentional offline appearance while still connected. |
| Usage graphs are empty | They fill as the router handles requests; history is saved to `jarvis_usage.json` every few requests. |
| A model always times out | It is cooled down automatically; check **AI Models** and pin a known-good model. |
| `404 model not found` | The model ID was retired; remove it from `GEMINI_MODELS` or pick another model in **AI Models**. |
| Update check fails | Confirm the machine can reach `raw.githubusercontent.com` and `api.github.com`; the reason appears on the Updates page and in the logs. |
| Update available but no prompt | A non-interactive service logs the warning instead of prompting; use the control room's **Updates** page. |
| Update did not restart | Check logs for `Automatic restart failed`; under a service manager use `Restart=always` or restart the service manually. |
| Jarvis keeps offering the same update | Choose **Skip this version** (or answer `n`); each newer version is offered again. |
| Voice won't play | Install `ffmpeg`, `PyNaCl`, and optionally `yt-dlp`. |
| Empty replies | The router treats empty `MAX_TOKENS` responses as failures and tries the next model. |
| Downloads/uploads fail | Large assets may exceed Discord limits; Jarvis reports the error rather than silently failing. |
| Data-store channels missing | Give Jarvis **Manage Channels**, **Manage Messages**, and **Attach Files**, or ask him to set up storage. |
| Old levels/economy disappeared | Keep `jarvis.db` beside the bot for the first start so it can migrate; after migration the file is no longer used. |

---

## License / usage

Private project. Use it on servers you administer. Never commit `.env`,
`token.txt`, `serverID.txt`, `jarvis_runtime.json`, or API keys —
`.gitignore` already excludes them.
