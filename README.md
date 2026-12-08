# Discord Music Bot

A Discord music bot with AI-powered radio, built with clean architecture. Plays music from YouTube and other platforms using `yt-dlp` and `ffmpeg`, with features like queue management, vote skipping, and AI-driven song recommendations.

## Features

- **Music Playback** - Stream from YouTube, SoundCloud, and other platforms via URL or search
- **Queue Management** - Add, remove, shuffle, reorder, and loop tracks
- **AI Radio** - `/radio` auto-queues similar songs using AI recommendations (OpenAI, Anthropic, or Gemini)
- **Vote Skip** - Democratic skip voting with configurable thresholds
- **Requester Leave Protection** - Pauses and asks listeners to continue or skip when the requester leaves
- **Slash Commands** - Modern Discord slash commands with rich embeds
- **Persistent State** - SQLite-backed queue, history, and session persistence
- **Health Monitoring** - Built-in health checks, uptime tracking, and statistics

## Prerequisites

- **Python 3.12+**
- **FFmpeg** - [ffmpeg.org](https://ffmpeg.org/)
- **Node.js 23.5+** *(or Deno)* - JS runtime yt-dlp uses to solve YouTube's nsig throttle challenge; point `AUDIO__JS_RUNTIME_PATH` at the binary
- **Docker** and **Docker Compose** - For the YouTube POT provider ([Install Docker](https://docs.docker.com/get-docker/))
- **Discord Bot Token** - [Developer Portal](https://discord.com/developers/applications) with Message Content and Server Members intents enabled
- **tmux** *(optional)* - Only needed for `make run-tmux` / `scripts/music_start.py`

### System packages (Linux)

PyNaCl (required by discord.py for voice) ships pre-built wheels for most platforms. If pip fails to install it, you may need the build dependencies:

```bash
# Debian / Ubuntu
sudo apt install libffi-dev libsodium-dev python3-dev ffmpeg

# Fedora / RHEL
sudo dnf install libffi-devel libsodium-devel python3-devel ffmpeg

# macOS (Homebrew) — wheels usually just work, but if needed:
brew install libffi libsodium ffmpeg
```

Run `make prereqs` to verify all required tools are installed.

## Quick Start

```bash
# Clone and set up everything
git clone https://github.com/Magic-Man-us/discord-music-bot.git
cd discord-music-bot
make setup

# Edit .env with your Discord token and settings
# Then run the bot
make run
```

`make setup` checks prerequisites, creates a virtual environment, installs dependencies, generates `.env` from the example, and starts the YouTube POT provider. The database is created automatically on first run.

## Configuration

Copy `.env.example` to `.env` and edit it:

```bash
make setup-env   # creates .env from .env.example
```

All settings use Pydantic nested delimiter format (`SECTION__KEY=value`).

### Environment Variables

#### Required

| Variable | Description |
|----------|-------------|
| `DISCORD__TOKEN` | Bot token from the [Developer Portal](https://discord.com/developers/applications) |
| `DISCORD__OWNER_IDS` | JSON array of Discord user IDs for owner-only commands, e.g. `[123456789]` |
| `DISCORD__GUILD_IDS` | JSON array of guild IDs where the bot should operate, e.g. `[111,222]` |

#### General

| Variable | Default | Description |
|----------|---------|-------------|
| `ENVIRONMENT` | `development` | Runtime environment (`development`, `production`, `test`) |
| `LOG_LEVEL` | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`) |
| `DEBUG` | `false` | Enable debug mode |
| `SYNC_ON_STARTUP` | `false` | Sync slash commands to Discord on startup |

#### Discord

| Variable | Default | Description |
|----------|---------|-------------|
| `DISCORD__COMMAND_PREFIX` | `!` | Prefix for text commands |
| `DISCORD__TEST_GUILD_IDS` | `[]` | Guild IDs for faster command sync during development |

#### Database

| Variable | Default | Description |
|----------|---------|-------------|
| `DATABASE__URL` | `sqlite:///data/bot.db` | Database connection URL |
| `DATABASE__ECHO` | `false` | Log SQL queries |
| `DATABASE__BUSY_TIMEOUT_MS` | `5000` | SQLite busy timeout in milliseconds (1000-30000) |
| `DATABASE__CONNECTION_TIMEOUT_S` | `10` | Connection timeout in seconds (1-60) |

#### Audio

| Variable | Default | Description |
|----------|---------|-------------|
| `AUDIO__DEFAULT_VOLUME` | `0.5` | Default playback volume (0.0-2.0) |
| `AUDIO__MAX_QUEUE_SIZE` | `50` | Maximum tracks per queue (1-1000) |
| `AUDIO__POT_SERVER_URL` | `http://127.0.0.1:4416` | URL of the bgutil POT provider for bypassing YouTube bot detection |

#### AI (Optional - powers `/radio` and genre charts)

| Variable | Default | Description |
|----------|---------|-------------|
| `AI__MODEL` | `openai:gpt-5-mini` | Model in `provider:model` format (supports `openai:`, `anthropic:`, `google-gla:`) |
| `AI__MAX_TOKENS` | `500` | Max response tokens (1-4096) |
| `AI__TEMPERATURE` | `0.7` | Response randomness (0.0-2.0) |
| `AI__CACHE_TTL_SECONDS` | `3600` | How long to cache recommendations in seconds |
| `OPENAI_API_KEY` | *(none)* | API key for OpenAI models |
| `ANTHROPIC_API_KEY` | *(none)* | API key for Anthropic models |
| `GOOGLE_API_KEY` | *(none)* | API key for Google Gemini models |

#### Voting

| Variable | Default | Description |
|----------|---------|-------------|
| `VOTING__SKIP_THRESHOLD_PERCENTAGE` | `0.5` | Fraction of listeners needed to skip (0.0-1.0) |
| `VOTING__MIN_VOTERS` | `1` | Minimum votes required to skip |
| `VOTING__AUTO_SKIP_LISTENER_COUNT` | `2` | If this many or fewer listeners, anyone can skip without voting |

#### Radio

| Variable | Default | Description |
|----------|---------|-------------|
| `RADIO__DEFAULT_COUNT` | `5` | Songs to add per radio fill (1-10) |
| `RADIO__MAX_TRACKS_PER_SESSION` | `50` | Max AI-generated tracks per radio session to cap API costs (1-200) |

#### Cleanup

| Variable | Default | Description |
|----------|---------|-------------|
| `CLEANUP__STALE_SESSION_HOURS` | `24` | Hours before an idle session is cleaned up |
| `CLEANUP__CLEANUP_INTERVAL_MINUTES` | `30` | How often the cleanup task runs |

## Commands

### Music

Anyone in the server can use `/queue view`, `/nowplaying`, `/history recent`, and `/history user` from text chat, even without joining voice. To control playback or change the queue, join the bot’s voice channel. When the bot is disconnected, `/play` can start playback in your channel.

On a graceful restart, the bot saves the track position, queue, voice channel, and paused state. It waits for a listener in the saved channel and retries if reconnecting fails. A paused track stays paused until someone uses `/resume`. Older sessions without a saved channel require manual playback.

| Command | Description |
|---------|-------------|
| `/play <query> [count] [start] [shuffle] [when]` | Play a single song or stream. For a playlist or YouTube mix, preview up to 10 tracks. Specify `count:25` to import 25 (maximum 50). `when:next` queues a single track right after the current one. |
| `/seek <timestamp>` | Jump to a position (`0` to restart, `90`, `1:30`, `1:30:00`) or move relative to the current position (`+10:00` or `+10m` forward, `-10:00` or `-10m` back). |
| `/skip` | Vote to skip (or force skip with admin) |
| `/stop` | Stop playback and clear the queue |
| `/pause` | Pause the current track |
| `/resume` | Resume paused playback |
| `/playlist load <name> [count] [start] [shuffle]` | Load 10 saved tracks by default, up to 50 per request. Use `start:11` to continue after the first 10. |
| `/nowplaying` | Show the currently playing track |
| `/queue view [page]` | Show the current queue |
| `/queue shuffle` | Shuffle the queue |
| `/queue move <from> <to>` | Move a track to another position |
| `/loop` | Toggle loop mode (off / track / queue) |
| `/queue remove <pos>` | Remove a track by position |
| `/queue clear` | Clear the entire queue |
| `/queue requeue [limit]` | Re-queue the server's play history, shuffled |
| `/queue requeue-user <user> [limit]` | Re-queue one user's play history, shuffled |
| `/history recent` | Show recently played tracks |
| `/history user <user> [page]` | Show tracks played by a user |
| `/radio start [query] [count]` | AI radio - auto-queue similar songs |
| `/radio stop` | Turn AI radio off |
| `/radio auto <enabled>` | Auto-DJ - start radio when the queue empties |
| `/follow start [count]` | Mirror your live Spotify/Apple Music activity into the queue |
| `/follow stop` | Stop mirroring |
| `/stats server` | Server music statistics |
| `/stats me` | Your personal music stats |
| `/stats top [category] [period]` | Leaderboards |
| `/stats activity [period]` | Listening activity over time |
| `/leave` | Disconnect from voice |

### Admin (Owner Only)

| Command | Description |
|---------|-------------|
| `/sync` | Sync slash commands to Discord |
| `/reload <cog>` | Hot-reload a cog |
| `/shutdown` | Gracefully shut down the bot |
| `/db-stats` | Show database statistics |
| `/db-cleanup` | Trigger manual cleanup |
| `/cache-status` | Show AI recommendation cache stats |
| `/cache-clear` | Clear the recommendation cache |

### Info

| Command | Description |
|---------|-------------|
| `/ping` | Check bot latency |
| `/uptime` | Show bot uptime |
| `/info server` | Show server information |
| `/info user [user]` | Show user information |
| `/info avatar [user]` | Show a user's avatar |

## Running in Production

The `scripts/music_start.py` script manages the bot inside a detached [tmux](https://github.com/tmux/tmux) session, providing process lifecycle management and optional auto-restart on crash. Requires `tmux` to be installed (`apt install tmux` or `brew install tmux`).

### Subcommands

| Command | Description |
|---------|-------------|
| `./scripts/music_start.py start` | Start the bot in a detached tmux session |
| `./scripts/music_start.py stop` | Stop the bot and kill the tmux session |
| `./scripts/music_start.py restart` | Stop then start the bot |
| `./scripts/music_start.py attach` | Attach to the running tmux session (Ctrl+B, D to detach) |
| `./scripts/music_start.py status` | Show whether the session is running |

### Flags

| Flag | Description |
|------|-------------|
| `--respawn` | Auto-restart the bot if it crashes (recommended for production) |
| `--log-file PATH` | Log file path (default: `logs/music_bot.log`) |
| `--session NAME` | tmux session name (default: `music_bot`) |
| `--cmd CMD` | Override the bot command (default: auto-detects `discord-music-player` or falls back to `python src/discord_music_player/main.py`) |

### Examples

```bash
# Start with auto-restart (recommended)
./scripts/music_start.py start --respawn

# Start with custom log location
./scripts/music_start.py start --respawn --log-file /var/log/music_bot.log

# View live logs
tail -f logs/music_bot.log

# Attach to see real-time output (Ctrl+B, D to detach)
./scripts/music_start.py attach

# Restart after a config change
./scripts/music_start.py restart --respawn
```

There is also a Makefile shortcut: `make run-tmux` runs `./scripts/music_start.py start --respawn`.

### Docker Deployment

Run the full stack (bot + POT provider) with a single command:

```bash
# Configure your .env first
make setup-env
# Edit .env with your Discord token

# Start everything
docker compose up -d

# View logs
docker compose logs -f music-bot

# Stop everything
docker compose down
```

The `docker-compose.yml` includes:
- **bgutil-provider** — YouTube POT token generator with health checks
- **music-bot** — the bot itself, built from the included `Dockerfile`

The bot service automatically:
- Waits for the POT provider to be healthy before starting
- Uses the container hostname (`bgutil-provider:4416`) instead of localhost
- Mounts `data/` and `logs/` as volumes for persistence
- Restarts on failure (`unless-stopped`)

### Systemd Deployment

For running the bot as a native Linux service (without Docker or tmux):

1. Copy the service file:
   ```bash
   sudo cp discord-music-bot.service /etc/systemd/system/
   ```

2. Edit the paths and username:
   ```bash
   sudo systemctl edit discord-music-bot
   ```

3. Enable and start:
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable discord-music-bot
   sudo systemctl start discord-music-bot
   ```

4. View logs:
   ```bash
   journalctl -u discord-music-bot -f
   ```

The service file includes security hardening (`NoNewPrivileges`, `ProtectSystem`, `PrivateTmp`) and a 30-second graceful shutdown timeout.

## Development

See [DEVELOPMENT.md](DEVELOPMENT.md) for Makefile commands, project structure, and architecture patterns.

## Troubleshooting

### YouTube 403 Errors

The POT (Proof of Origin Token) provider must be running for YouTube playback. See [docs/POT_PROVIDER_SETUP.md](docs/POT_PROVIDER_SETUP.md) for full details.

```bash
# Check if POT provider is running
make pot-status

# Restart it
make pot-start

# Update yt-dlp (fixes most extraction issues) — keep the [default] extra for the nsig JS solver
pip install --upgrade "yt-dlp[default]" bgutil-ytdlp-pot-provider
```

### Stuttering / Choppy Audio

yt-dlp needs a JavaScript runtime to solve YouTube's `n` throttle challenge. Without one, audio falls back to the heavy legacy itag-18 video format and FFmpeg underruns, causing periodic stutter. This is separate from the POT provider (which handles 403s).

```bash
# 1. install the nsig solver scripts (the [default] extra) — Node 23.5+ or Deno must also be installed
pip install -U "yt-dlp[default]"

# 2. point the bot at the runtime (systemd's PATH usually lacks nvm-managed node)
echo 'AUDIO__JS_RUNTIME_PATH=/path/to/node' >> .env

# 3. verify — should print "JS runtimes: node-..." (not "none") and select format 251
yt-dlp -v --simulate -f bestaudio "https://youtu.be/dQw4w9WgXcQ" 2>&1 | grep "JS runtimes"
```

### Bot Won't Join Voice Channel

1. **Check bot permissions** — the bot needs `Connect` and `Speak` permissions in the voice channel
2. **Check intents** — ensure `Server Members` and `Message Content` intents are enabled in the [Developer Portal](https://discord.com/developers/applications)
3. **Check ffmpeg** — run `ffmpeg -version` to confirm it's installed
4. **Check PyNaCl** — run `python -c "import nacl"` — if it fails, install system deps (see [Prerequisites](#system-packages-linux))

### Bot Not Responding to Commands

1. **Check slash commands are synced** — set `SYNC_ON_STARTUP=true` in `.env` or use `/sync` (owner only)
2. **Check guild IDs** — ensure `DISCORD__GUILD_IDS` includes your server's ID
3. **Check logs** — `tail -f logs/music_bot.log` or `make pot-logs`

### Audio Cuts Out or Skips

- Increase FFmpeg reconnect settings (already configured in defaults)
- Check network stability between bot host and Discord
- If running in Docker, ensure the container has sufficient resources

### Database Issues

```bash
# Check database stats via Discord
/db-stats

# Reset the database (deletes all data)
make db-reset
```
