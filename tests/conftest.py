import logging
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
import pytest_asyncio

PRODUCTION_LOG = Path(__file__).resolve().parents[1] / "logs" / "music_bot.log"


def _iter_loggers():
    yield logging.getLogger()
    for name in list(logging.Logger.manager.loggerDict):
        yield logging.getLogger(name)


@pytest.fixture(autouse=True)
def strip_production_log_handlers():
    """Keep test output out of the bot's real log file.

    Logging is process-global, so a single test that runs the real setup_logging()
    installs a RotatingFileHandler on logs/music_bot.log for every test after it.
    """
    yield
    for logger in _iter_loggers():
        for handler in list(getattr(logger, "handlers", [])):
            if (
                isinstance(handler, logging.FileHandler)
                and Path(handler.baseFilename) == PRODUCTION_LOG
            ):
                logger.removeHandler(handler)
                handler.close()


# ============================================================================
# Discord stub helpers — Protocol-shaped fakes for cog/guard tests.
# Centralized here so cog tests don't reinvent MagicMock(spec=...) every time.
# ============================================================================


def make_role(role_id):
    """Build a stub `discord.Role` that satisfies isinstance checks."""
    role = MagicMock(spec=discord.Role)
    role.id = role_id
    return role


def make_voice_channel(channel_id, members=None):
    """Build a stub `discord.VoiceChannel` with controllable membership."""
    channel = MagicMock(spec=discord.VoiceChannel)
    channel.id = channel_id
    channel.members = list(members or [])
    return channel


def make_voice_state(channel=None):
    """Build a `discord.VoiceState`-shaped stub. Pass `channel=None` for not-in-voice."""
    state = MagicMock()
    state.channel = channel
    return state


def make_member(
    *,
    member_id=1,
    voice=None,
    is_bot=False,
    roles=None,
    administrator=False,
):
    """Build a `discord.Member` stub. `voice=None` means user is not in voice."""
    member = MagicMock(spec=discord.Member)
    member.id = member_id
    member.voice = voice
    member.bot = is_bot
    member.roles = list(roles or [])
    member.guild_permissions = MagicMock()
    member.guild_permissions.administrator = administrator
    return member


def make_user_only(user_id=1):
    """Build a `discord.User` (non-Member) stub for guild-only failures."""
    user = MagicMock(spec=discord.User)
    user.id = user_id
    return user


_MEMBER_VOICE_CHANNEL = object()


def make_interaction(
    *,
    user=None,
    guild_id=1,
    has_guild=True,
    response_done=False,
    bot_voice_channel_id=_MEMBER_VOICE_CHANNEL,
):
    """Build a `discord.Interaction` stub.

    - `user`: pass a stub from `make_member`/`make_user_only`. Defaults to a fresh member.
    - `has_guild=False` makes `interaction.guild` None for "this command needs a server" paths.
    - `response_done` toggles `interaction.response.is_done()` so `send_ephemeral` exercises followup.
    - `bot_voice_channel_id` populates `client.get_guild(...).voice_client.channel.id`
      for `check_user_in_voice` tests. None means the bot isn't connected.
    """
    interaction = MagicMock(spec=discord.Interaction)
    interaction.user = user if user is not None else make_member()

    if has_guild:
        guild = MagicMock(spec=discord.Guild)
        guild.id = guild_id
        interaction.guild = guild
    else:
        interaction.guild = None

    interaction.response = MagicMock()
    interaction.response.is_done = MagicMock(return_value=response_done)
    interaction.response.send_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()

    if interaction.guild is not None:
        if bot_voice_channel_id is _MEMBER_VOICE_CHANNEL:
            voice = interaction.user.voice if isinstance(interaction.user, discord.Member) else None
            bot_voice_channel_id = voice.channel.id if voice and voice.channel else None
        if bot_voice_channel_id is not None:
            interaction.guild.voice_client = MagicMock(spec=discord.VoiceClient)
            interaction.guild.voice_client.channel = make_voice_channel(bot_voice_channel_id)
        else:
            interaction.guild.voice_client = None

    interaction.client = MagicMock()
    interaction.client.get_guild = MagicMock(return_value=interaction.guild)

    return interaction


class FakeVoiceAdapter:
    """Stub for the application VoiceAdapter Protocol used by ensure_voice."""

    def __init__(self, *, connected=False, connect_succeeds=True):
        self._connected = connected
        self._connect_succeeds = connect_succeeds
        self.ensure_connected_calls = []

    def is_connected(self, guild_id):
        return self._connected

    async def ensure_connected(self, guild_id, channel_id):
        self.ensure_connected_calls.append((guild_id, channel_id))
        return self._connect_succeeds


class FakeVoiceWarmupTracker:
    """Stub for VoiceWarmupTracker — controls remaining_seconds."""

    def __init__(self, *, remaining=0):
        self._remaining = remaining
        self.calls = []

    def remaining_seconds(self, *, guild_id, user_id):
        self.calls.append((guild_id, user_id))
        return self._remaining


# ============================================================================
# Application-service stubs (Protocol-shaped, no MagicMock).
# Used by application/services tests to exercise services without infra.
# ============================================================================


class StubSessionRepo:
    """In-memory SessionRepository — only the methods playback/queue services touch."""

    def __init__(self):
        self._sessions = {}
        self.save_calls = []
        self.delete_calls = []

    def write(self):
        from contextlib import nullcontext

        return nullcontext(self)

    async def get(self, guild_id):
        return self._sessions.get(guild_id)

    async def get_or_create(self, guild_id):
        from discord_music_player.domain.music.entities import GuildPlaybackSession

        if guild_id not in self._sessions:
            self._sessions[guild_id] = GuildPlaybackSession(guild_id=guild_id)
        return self._sessions[guild_id]

    async def save(self, session):
        self.save_calls.append(session)
        self._sessions[session.guild_id] = session

    async def save_recovery_state(self, session, *, restored=False):
        await self.save(session)

    async def delete(self, guild_id):
        self.delete_calls.append(guild_id)
        return self._sessions.pop(guild_id, None) is not None

    def seed(self, session):
        """Test helper — pre-load a session by guild_id."""
        self._sessions[session.guild_id] = session


class StubHistoryRepo:
    """Records record_play / mark_finished invocations."""

    def __init__(self):
        self.plays = []
        self.marks_finished = []

    async def record_play(self, *, guild_id, track):
        self.plays.append((guild_id, track))

    async def mark_finished(self, *, guild_id, track_id, skipped):
        self.marks_finished.append((guild_id, track_id, skipped))


class StubVoiceAdapter:
    """Configurable VoiceAdapter stub — toggles play/stop behavior for error paths."""

    def __init__(
        self,
        *,
        play_returns=True,
        stop_raises=False,
        play_raises=False,
        pause_raises=False,
        resume_raises=False,
    ):
        self.play_returns = play_returns
        self.stop_raises = stop_raises
        self.play_raises = play_raises
        self.pause_raises = pause_raises
        self.resume_raises = resume_raises
        self.play_calls = []
        self.stop_calls = []
        self.pause_calls = []
        self.resume_calls = []
        self.disconnect_calls = []
        self._track_end_callback = None
        self._playing = set()
        self._paused = set()

        self.channel_id = 10

    def get_current_channel_id(self, guild_id):
        return self.channel_id

    async def ensure_connected(self, guild_id, channel_id):
        self.channel_id = channel_id
        return True

    async def play(self, guild_id, track, *, start_seconds=None):
        self.play_calls.append((guild_id, track, start_seconds))
        if self.play_raises:
            raise RuntimeError("StubVoiceAdapter.play forced error")
        if self.play_returns:
            self._playing.add(guild_id)
            self._paused.discard(guild_id)
        return self.play_returns

    async def stop(self, guild_id):
        self.stop_calls.append(guild_id)
        if self.stop_raises:
            raise RuntimeError("StubVoiceAdapter.stop forced error")
        self._playing.discard(guild_id)
        self._paused.discard(guild_id)
        return True

    async def pause(self, guild_id):
        self.pause_calls.append(guild_id)
        if self.pause_raises:
            raise RuntimeError("StubVoiceAdapter.pause forced error")
        self._playing.discard(guild_id)
        self._paused.add(guild_id)
        return True

    async def resume(self, guild_id):
        self.resume_calls.append(guild_id)
        if self.resume_raises:
            raise RuntimeError("StubVoiceAdapter.resume forced error")
        self._paused.discard(guild_id)
        self._playing.add(guild_id)
        return True

    def is_playing(self, guild_id):
        return guild_id in self._playing

    def is_paused(self, guild_id):
        return guild_id in self._paused

    async def disconnect(self, guild_id):
        self.disconnect_calls.append(guild_id)
        return True

    def set_on_track_end_callback(self, callback):
        self._track_end_callback = callback


class StubAudioResolver:
    """Configurable AudioResolver — controls resolve() return / raise."""

    def __init__(self, *, resolved_track=None, raises=False):
        self.resolved_track = resolved_track
        self.raises = raises
        self.resolve_calls = []

    async def resolve(self, query):
        self.resolve_calls.append(query)
        if self.raises:
            raise RuntimeError("StubAudioResolver.resolve forced error")
        return self.resolved_track


class FakeContainer:
    """Minimal container stub for cog tests. Override attributes per test.

    Cog tests typically need: voice_warmup_tracker, queue_service,
    history_repository, voice_adapter, message_state_manager. Set whatever
    the cog under test reads via constructor kwargs or attribute assignment.
    """

    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)


def make_bot_with_container(container):
    """Build a bare bot stub carrying the container, for BaseCog.setup() flows."""
    bot = MagicMock()
    bot.container = container
    return bot


# ============================================================================
# Database Fixtures
# ============================================================================


@pytest_asyncio.fixture
async def in_memory_database():
    """Create an in-memory SQLite database for testing."""
    from discord_music_player.infrastructure.persistence.database import Database

    db = Database(":memory:")
    await db.initialize()
    yield db
    await db.close()


@pytest_asyncio.fixture
async def test_db(in_memory_database):
    """Alias for in_memory_database for compatibility."""
    return in_memory_database


@pytest_asyncio.fixture
async def session_repository(in_memory_database):
    """Create a session repository with in-memory database."""
    from discord_music_player.infrastructure.persistence.repositories.session_repository import (
        SQLiteSessionRepository,
    )

    return SQLiteSessionRepository(in_memory_database)


@pytest_asyncio.fixture
async def history_repository(in_memory_database):
    """Create a history repository with in-memory database."""
    from discord_music_player.infrastructure.persistence.repositories.history_repository import (
        SQLiteHistoryRepository,
    )

    return SQLiteHistoryRepository(in_memory_database)


@pytest_asyncio.fixture
async def vote_repository(in_memory_database):
    """Create a vote repository with in-memory database."""
    from discord_music_player.infrastructure.persistence.repositories.vote_repository import (
        SQLiteVoteSessionRepository,
    )

    return SQLiteVoteSessionRepository(in_memory_database)


@pytest_asyncio.fixture
async def cache_repository(in_memory_database):
    """Create a cache repository with in-memory database."""
    from discord_music_player.infrastructure.persistence.repositories.cache_repository import (
        SQLiteCacheRepository,
    )

    return SQLiteCacheRepository(in_memory_database)


@pytest_asyncio.fixture
async def favorites_repository(in_memory_database):
    """Create a favorites repository with in-memory database."""
    from discord_music_player.infrastructure.persistence.repositories.favorites_repository import (
        SQLiteFavoritesRepository,
    )

    return SQLiteFavoritesRepository(in_memory_database)


@pytest_asyncio.fixture
async def saved_queue_repository(in_memory_database):
    """Create a saved queue repository with in-memory database."""
    from discord_music_player.infrastructure.persistence.repositories.saved_queue_repository import (
        SQLiteSavedQueueRepository,
    )

    return SQLiteSavedQueueRepository(in_memory_database)


# ============================================================================
# Domain Entity Fixtures
# ============================================================================


@pytest.fixture
def sample_track():
    """Create a sample track for testing."""
    from discord_music_player.domain.music.entities import Track
    from discord_music_player.domain.music.wrappers import TrackId

    return Track(
        id=TrackId(value="test-track-123"),
        title="Test Track",
        webpage_url="https://youtube.com/watch?v=test123",
        stream_url="https://stream.url/test",
        duration_seconds=180,
        thumbnail_url="https://thumbnail.url/test.jpg",
        artist="Test Artist",
        uploader="Test Uploader",
    )


@pytest.fixture
def sample_session(sample_track):
    """Create a sample guild playback session for testing."""
    from discord_music_player.domain.music.entities import GuildPlaybackSession

    session = GuildPlaybackSession(guild_id=987654321)
    session.set_current_track(sample_track)
    return session
