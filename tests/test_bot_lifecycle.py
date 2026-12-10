from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import discord
import pytest


@pytest.fixture
def mock_settings():
    """Create mock settings."""
    settings = MagicMock()
    settings.discord.command_prefix = "!"
    settings.discord.sync_on_startup = False
    settings.discord.test_guild_ids = []
    return settings


@pytest.fixture
def mock_container():
    """Create mock container with all required properties."""
    container = MagicMock()
    container.initialize = AsyncMock()
    container.shutdown = AsyncMock()
    container.set_bot = MagicMock()

    # Mock repositories
    container.session_repository = AsyncMock()
    container.session_repository.get_all_active = AsyncMock(return_value=[])
    container.session_repository.save = AsyncMock()

    # Mock cleanup job
    cleanup_job = MagicMock()
    cleanup_job.start = MagicMock()
    cleanup_job.stop = AsyncMock()
    type(container).cleanup_job = PropertyMock(return_value=cleanup_job)

    return container


# =============================================================================
# Bot Initialization Tests
# =============================================================================


class TestBotInitialization:
    """Tests for MusicBot initialization."""

    @pytest.mark.asyncio
    async def test_init_sets_intents(self, mock_container, mock_settings):
        """Should initialize bot with correct intents."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        assert bot.intents.message_content is True
        assert bot.intents.voice_states is True
        assert bot.intents.guilds is True
        assert bot.intents.members is True

    @pytest.mark.asyncio
    async def test_init_sets_command_prefix(self, mock_container, mock_settings):
        """Should set command prefix from settings."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        mock_settings.discord.command_prefix = "?"
        bot = MusicBot(container=mock_container, settings=mock_settings)

        assert bot.command_prefix == "?"

    @pytest.mark.asyncio
    async def test_init_disables_default_help(self, mock_container, mock_settings):
        """Should disable default help command."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        assert bot.help_command is None

    @pytest.mark.asyncio
    async def test_init_stores_container_and_settings(
        self, mock_container, mock_settings
    ):
        """Should store container and settings references."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        assert bot.container is mock_container
        assert bot.settings is mock_settings

    @pytest.mark.asyncio
    async def test_init_creates_shutdown_event(self, mock_container, mock_settings):
        """Should create shutdown event."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        assert isinstance(bot._shutdown_event, asyncio.Event)
        assert not bot._shutdown_event.is_set()

    @pytest.mark.asyncio
    async def test_init_calls_set_bot_on_container(self, mock_container, mock_settings):
        """Should call set_bot on container."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        mock_container.set_bot.assert_called_once_with(bot)


# =============================================================================
# Setup Hook Tests
# =============================================================================


class TestSetupHook:
    """Tests for MusicBot.setup_hook method."""

    @pytest.mark.asyncio
    async def test_setup_hook_initializes_container(
        self, mock_container, mock_settings
    ):
        """Should initialize container during setup."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(bot, "_load_cogs", new_callable=AsyncMock):
            with patch.object(bot, "_resume_sessions", new_callable=AsyncMock):
                await bot.setup_hook()

        mock_container.initialize.assert_called_once()

    @pytest.mark.asyncio
    async def test_on_ready_resumes_sessions(self, mock_container, mock_settings):
        """Should resume sessions during on_ready (after guild cache is populated)."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)
        bot._connection._guilds = {}  # simulate empty guild cache for user property
        bot._connection.user = MagicMock()

        with patch.object(
            bot, "_resume_sessions", new_callable=AsyncMock
        ) as mock_resume:
            with patch.object(bot, "change_presence", new_callable=AsyncMock):
                await bot.on_ready()

        mock_resume.assert_called_once()

    @pytest.mark.asyncio
    async def test_setup_hook_loads_cogs(self, mock_container, mock_settings):
        """Should load all cogs during setup."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(bot, "_load_cogs", new_callable=AsyncMock) as mock_load:
            with patch.object(bot, "_resume_sessions", new_callable=AsyncMock):
                await bot.setup_hook()

        mock_load.assert_called_once()

    @pytest.mark.asyncio
    async def test_setup_hook_sets_error_handler(self, mock_container, mock_settings):
        """Should set global slash command error handler."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(bot, "_load_cogs", new_callable=AsyncMock):
            with patch.object(bot, "_resume_sessions", new_callable=AsyncMock):
                await bot.setup_hook()

        assert bot.tree.on_error is not None

    @pytest.mark.asyncio
    async def test_setup_hook_starts_cleanup_job(self, mock_container, mock_settings):
        """Should start cleanup job during setup."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(bot, "_load_cogs", new_callable=AsyncMock):
            with patch.object(bot, "_resume_sessions", new_callable=AsyncMock):
                await bot.setup_hook()

        mock_container.cleanup_job.start.assert_called_once()

    @pytest.mark.asyncio
    async def test_setup_hook_syncs_when_enabled(self, mock_container, mock_settings):
        """Should sync commands when sync_on_startup is True."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        mock_settings.discord.sync_on_startup = True
        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(bot, "_load_cogs", new_callable=AsyncMock):
            with patch.object(bot, "_resume_sessions", new_callable=AsyncMock):
                with patch.object(
                    bot, "_sync_commands", new_callable=AsyncMock
                ) as mock_sync:
                    await bot.setup_hook()

        mock_sync.assert_called_once()

    @pytest.mark.asyncio
    async def test_setup_hook_skips_sync_when_disabled(
        self, mock_container, mock_settings
    ):
        """Should not sync commands when sync_on_startup is False."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        mock_settings.discord.sync_on_startup = False
        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(bot, "_load_cogs", new_callable=AsyncMock):
            with patch.object(bot, "_resume_sessions", new_callable=AsyncMock):
                with patch.object(
                    bot, "_sync_commands", new_callable=AsyncMock
                ) as mock_sync:
                    await bot.setup_hook()

        mock_sync.assert_not_called()

    @pytest.mark.asyncio
    async def test_setup_hook_handles_container_init_error(
        self, mock_container, mock_settings
    ):
        """Should raise error when container initialization fails."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        mock_container.initialize.side_effect = Exception("Database error")
        bot = MusicBot(container=mock_container, settings=mock_settings)

        with pytest.raises(Exception, match="Database error"):
            await bot.setup_hook()

    @pytest.mark.asyncio
    async def test_setup_hook_handles_cleanup_start_error(
        self, mock_container, mock_settings
    ):
        """Should handle cleanup job start errors gracefully."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        mock_container.cleanup_job.start.side_effect = Exception("Cleanup error")
        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(bot, "_load_cogs", new_callable=AsyncMock):
            with patch.object(bot, "_resume_sessions", new_callable=AsyncMock):
                # Should not raise
                await bot.setup_hook()

    @pytest.mark.asyncio
    async def test_setup_hook_handles_sync_error(self, mock_container, mock_settings):
        """Should handle command sync errors gracefully."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        mock_settings.discord.sync_on_startup = True
        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(bot, "_load_cogs", new_callable=AsyncMock):
            with patch.object(bot, "_resume_sessions", new_callable=AsyncMock):
                with patch.object(
                    bot,
                    "_sync_commands",
                    new_callable=AsyncMock,
                    side_effect=Exception("Sync error"),
                ):
                    # Should not raise
                    await bot.setup_hook()


# =============================================================================
# Stale Session Reset Tests
# =============================================================================


class TestLoadCogs:
    """Tests for MusicBot._load_cogs method."""

    @pytest.mark.asyncio
    async def test_load_cogs_loads_all_cogs(self, mock_container, mock_settings):
        """Should attempt to load all cogs."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(bot, "load_extension", new_callable=AsyncMock) as mock_load:
            await bot._load_cogs()

        expected_cogs = [
            "discord_music_player.infrastructure.discord.cogs.playback_cog",
            "discord_music_player.infrastructure.discord.cogs.queue_cog",
            "discord_music_player.infrastructure.discord.cogs.skip_cog",
            "discord_music_player.infrastructure.discord.cogs.radio_cog",
            "discord_music_player.infrastructure.discord.cogs.now_playing_cog",
            "discord_music_player.infrastructure.discord.cogs.diagnostics_cog",
            "discord_music_player.infrastructure.discord.cogs.admin_cog",
            "discord_music_player.infrastructure.discord.cogs.health_cog",
            "discord_music_player.infrastructure.discord.cogs.info_cog",
            "discord_music_player.infrastructure.discord.cogs.event_cog",
            "discord_music_player.infrastructure.discord.cogs.analytics_cog",
            "discord_music_player.infrastructure.discord.cogs.favorites_cog",
            "discord_music_player.infrastructure.discord.cogs.saved_queue_cog",
        ]

        assert mock_load.call_count == len(expected_cogs)
        for cog in expected_cogs:
            mock_load.assert_any_call(cog)

    @pytest.mark.asyncio
    async def test_load_cogs_handles_individual_failure(
        self, mock_container, mock_settings
    ):
        """Should continue loading other cogs when one fails."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        async def load_side_effect(cog_name):
            if "playback_cog" in cog_name:
                raise Exception("Playback cog failed")

        with patch.object(
            bot, "load_extension", new_callable=AsyncMock, side_effect=load_side_effect
        ) as mock_load:
            await bot._load_cogs()

        # Should still attempt to load all cogs
        assert mock_load.call_count == 13


# =============================================================================
# Command Sync Tests
# =============================================================================


class TestSyncCommands:
    """Tests for MusicBot._sync_commands method."""

    @pytest.mark.asyncio
    async def test_sync_commands_global(self, mock_container, mock_settings):
        """Should sync commands globally."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(
            bot.tree,
            "sync",
            new_callable=AsyncMock,
            return_value=[MagicMock(), MagicMock()],
        ) as mock_sync:
            await bot._sync_commands()

            mock_sync.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_sync_commands_test_guilds(self, mock_container, mock_settings):
        """Should sync to test guilds when specified."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        mock_settings.discord.test_guild_ids = [111111, 222222]
        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(
            bot.tree, "sync", new_callable=AsyncMock, return_value=[MagicMock()]
        ) as mock_sync:
            await bot._sync_commands()

            # Should sync to each test guild
            assert mock_sync.call_count == 3  # 2 guilds + 1 global

    @pytest.mark.asyncio
    async def test_sync_commands_handles_guild_error(
        self, mock_container, mock_settings
    ):
        """Should handle individual guild sync errors gracefully."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        mock_settings.discord.test_guild_ids = [111111]
        bot = MusicBot(container=mock_container, settings=mock_settings)

        async def sync_side_effect(guild=None):
            if guild is not None:
                raise Exception("Guild sync failed")
            return []

        with patch.object(
            bot.tree, "sync", new_callable=AsyncMock, side_effect=sync_side_effect
        ) as mock_sync:
            # Should not raise
            await bot._sync_commands()

            # Should still attempt global sync
            mock_sync.assert_any_call()

    @pytest.mark.asyncio
    async def test_sync_commands_handles_global_error(
        self, mock_container, mock_settings
    ):
        """Should handle global sync errors gracefully."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(
            bot.tree,
            "sync",
            new_callable=AsyncMock,
            side_effect=Exception("Global sync failed"),
        ):
            # Should not raise
            await bot._sync_commands()

    @pytest.mark.asyncio
    async def test_sync_commands_clears_guild_scoped_commands(
        self, mock_container, mock_settings
    ):
        """Should clear guild-scoped commands in each test guild to prevent
        duplicate commands from appearing alongside global registrations."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        mock_settings.discord.test_guild_ids = [111111, 222222]
        bot = MusicBot(container=mock_container, settings=mock_settings)

        with (
            patch.object(bot.tree, "sync", new_callable=AsyncMock, return_value=[]),
            patch.object(bot.tree, "clear_commands") as mock_clear,
        ):
            await bot._sync_commands()

            assert mock_clear.call_count == 2
            cleared_ids = {
                call.kwargs["guild"].id for call in mock_clear.call_args_list
            }
            assert cleared_ids == {111111, 222222}


# =============================================================================
# App Command Error Handler Tests
# =============================================================================


class TestAppCommandErrorHandler:
    """Tests for MusicBot._on_app_command_error method."""

    @pytest.mark.asyncio
    async def test_error_handler_sends_ephemeral_response(
        self, mock_container, mock_settings
    ):
        """Should send ephemeral error message."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        interaction = MagicMock()
        interaction.response.is_done.return_value = False
        interaction.response.send_message = AsyncMock()
        interaction.command.name = "test_command"

        error = Exception("Test error")

        await bot._on_app_command_error(interaction, error)

        interaction.response.send_message.assert_called_once()
        call_args = interaction.response.send_message.call_args
        assert call_args.kwargs["ephemeral"] is True
        # Unexpected errors get a generic message, not the raw exception text
        assert "Test error" not in call_args.args[0]

    @pytest.mark.asyncio
    async def test_error_handler_uses_followup_when_responded(
        self, mock_container, mock_settings
    ):
        """Should use followup when interaction already responded."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        interaction = MagicMock()
        interaction.response.is_done.return_value = True
        interaction.followup.send = AsyncMock()
        interaction.command.name = "test_command"

        error = Exception("Test error")

        await bot._on_app_command_error(interaction, error)

        interaction.followup.send.assert_called_once()
        call_args = interaction.followup.send.call_args
        assert call_args.kwargs["ephemeral"] is True

    @pytest.mark.asyncio
    async def test_error_handler_does_not_leak_wrapped_original(
        self, mock_container, mock_settings
    ):
        """Should unwrap CommandInvokeError to log the original, not show it to the user."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        interaction = MagicMock()
        interaction.response.is_done.return_value = False
        interaction.response.send_message = AsyncMock()
        interaction.command.name = "test_command"

        original = ValueError("Original error")
        wrapper = MagicMock(spec=discord.app_commands.CommandInvokeError)
        wrapper.original = original

        await bot._on_app_command_error(interaction, wrapper)

        call_args = interaction.response.send_message.call_args
        assert "Original error" not in call_args.args[0]

    @pytest.mark.asyncio
    async def test_error_handler_shows_check_failure_message(self, mock_container, mock_settings):
        """A CheckFailure (guild-only/permissions/cooldown) shows its user-facing message."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        interaction = MagicMock()
        interaction.response.is_done.return_value = False
        interaction.response.send_message = AsyncMock()
        interaction.command.name = "test_command"

        error = discord.app_commands.NoPrivateMessage()

        await bot._on_app_command_error(interaction, error)

        sent = interaction.response.send_message.call_args.args[0]
        assert "direct messages" in sent.lower()

    @pytest.mark.asyncio
    async def test_error_handler_handles_send_failure(
        self, mock_container, mock_settings
    ):
        """Should handle failure to send error message gracefully."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        interaction = MagicMock()
        interaction.response.is_done.return_value = False
        interaction.response.send_message = AsyncMock(
            side_effect=discord.HTTPException(MagicMock(), "Send failed")
        )
        interaction.command.name = "test_command"

        error = Exception("Test error")

        # Should not raise
        await bot._on_app_command_error(interaction, error)


# =============================================================================
# On Ready Handler Tests
# =============================================================================


class TestOnReady:
    """Tests for MusicBot.on_ready event handler."""

    @pytest.mark.asyncio
    async def test_on_ready_sets_presence(self, mock_container, mock_settings):
        """Should set bot presence on ready."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        # Mock the user and guilds properties
        mock_user = MagicMock()
        mock_user.id = 123456789

        with patch.object(type(bot), "user", PropertyMock(return_value=mock_user)):
            with patch.object(
                type(bot),
                "guilds",
                PropertyMock(return_value=[MagicMock(), MagicMock()]),
            ):
                with patch.object(
                    bot, "change_presence", new_callable=AsyncMock
                ) as mock_change:
                    await bot.on_ready()

                    mock_change.assert_called_once()
                    call_args = mock_change.call_args
                    activity = call_args.kwargs["activity"]
                    assert activity.type == discord.ActivityType.listening
                    assert activity.name == "/play"


# =============================================================================
# Close/Shutdown Tests
# =============================================================================


class TestBotClose:
    """Tests for MusicBot.close method."""

    @pytest.mark.asyncio
    async def test_close_stops_cleanup_job(self, mock_container, mock_settings):
        """Should stop cleanup job on close."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(type(bot), "voice_clients", PropertyMock(return_value=[])):
            await bot.close()

        mock_container.cleanup_job.stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_close_disconnects_voice_clients(self, mock_container, mock_settings):
        """Should disconnect all voice clients on close."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        vc1 = AsyncMock()
        vc2 = AsyncMock()

        with patch.object(
            type(bot), "voice_clients", PropertyMock(return_value=[vc1, vc2])
        ):
            await bot.close()

        vc1.disconnect.assert_called_once_with(force=True)
        vc2.disconnect.assert_called_once_with(force=True)

    @pytest.mark.asyncio
    async def test_close_handles_voice_disconnect_error(
        self, mock_container, mock_settings
    ):
        """Should handle voice disconnect errors gracefully."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        vc = AsyncMock()
        vc.disconnect.side_effect = Exception("Disconnect failed")

        with patch.object(type(bot), "voice_clients", PropertyMock(return_value=[vc])):
            # Should not raise
            await bot.close()

    @pytest.mark.asyncio
    async def test_close_shuts_down_container(self, mock_container, mock_settings):
        """Should shutdown container on close."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(type(bot), "voice_clients", PropertyMock(return_value=[])):
            await bot.close()

        mock_container.shutdown.assert_called_once()

    @pytest.mark.asyncio
    async def test_close_handles_container_shutdown_error(
        self, mock_container, mock_settings
    ):
        """Should handle container shutdown errors gracefully."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        mock_container.shutdown.side_effect = Exception("Shutdown failed")
        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(type(bot), "voice_clients", PropertyMock(return_value=[])):
            # Should not raise
            await bot.close()

    @pytest.mark.asyncio
    async def test_close_handles_cleanup_stop_error(
        self, mock_container, mock_settings
    ):
        """Should handle cleanup job stop errors gracefully."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        mock_container.cleanup_job.stop.side_effect = Exception("Stop failed")
        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(type(bot), "voice_clients", PropertyMock(return_value=[])):
            # Should not raise
            await bot.close()

    @pytest.mark.asyncio
    async def test_close_sets_shutdown_event(self, mock_container, mock_settings):
        """Should set shutdown event on close."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        bot = MusicBot(container=mock_container, settings=mock_settings)

        with patch.object(type(bot), "voice_clients", PropertyMock(return_value=[])):
            await bot.close()

        assert bot._shutdown_event.is_set()


# =============================================================================
# Factory Function Tests
# =============================================================================


class TestCreateBot:
    """Tests for create_bot factory function."""

    def test_create_bot_returns_music_bot(self, mock_container, mock_settings):
        """Should return MusicBot instance."""
        from discord_music_player.infrastructure.discord.bot import MusicBot, create_bot

        bot = create_bot(container=mock_container, settings=mock_settings)

        assert isinstance(bot, MusicBot)

    def test_create_bot_passes_arguments(self, mock_container, mock_settings):
        """Should pass container and settings to MusicBot."""
        from discord_music_player.infrastructure.discord.bot import create_bot

        bot = create_bot(container=mock_container, settings=mock_settings)

        assert bot.container is mock_container
        assert bot.settings is mock_settings


# =============================================================================
# Session Recovery Tests
# =============================================================================


def _make_session(
    guild_id: int = 123456,
    state: str = "playing",
    with_track: bool = True,
    queue_count: int = 0,
) -> object:
    """Helper to build a GuildPlaybackSession for testing."""
    from discord_music_player.domain.music.entities import GuildPlaybackSession, Track
    from discord_music_player.domain.music.enums import PlaybackState
    from discord_music_player.domain.music.wrappers import TrackId

    session = GuildPlaybackSession(guild_id=guild_id)
    session.state = PlaybackState(state)

    if with_track:
        session.current_track = Track(
            id=TrackId(value="test_id"),
            title="Test Track",
            webpage_url="https://youtube.com/watch?v=test_id",
        )

    for i in range(queue_count):
        session.queue.append(
            Track(
                id=TrackId(value=f"q{i}"),
                title=f"Queue Track {i}",
                webpage_url=f"https://youtube.com/watch?v=q{i}",
            )
        )

    return session


def _make_guild_mock(
    guild_id: int = 123456,
    voice_channels: list[MagicMock] | None = None,
    text_channels: list[MagicMock] | None = None,
    system_channel: MagicMock | None = None,
) -> MagicMock:
    """Helper to build a mock discord.Guild."""
    guild = MagicMock(spec=discord.Guild)
    guild.id = guild_id
    guild.voice_channels = voice_channels or []
    guild.text_channels = text_channels or []
    guild.system_channel = system_channel
    guild.me = MagicMock()
    return guild


def _make_voice_channel(members_bot_flags: list[bool] | None = None) -> MagicMock:
    """Create a mock voice channel. members_bot_flags is a list of is_bot values."""
    vc = MagicMock(spec=discord.VoiceChannel)
    vc.id = 999
    if members_bot_flags is None:
        members_bot_flags = []
    members = []
    for is_bot in members_bot_flags:
        m = MagicMock()
        m.bot = is_bot
        members.append(m)
    vc.members = members
    return vc


def _make_text_channel(can_send: bool = True) -> MagicMock:
    """Create a mock text channel."""
    tc = MagicMock(spec=discord.TextChannel)
    tc.id = 888
    tc.send = AsyncMock()
    perms = MagicMock()
    perms.send_messages = can_send
    tc.permissions_for = MagicMock(return_value=perms)
    return tc


class TestFindTextChannel:
    """Tests for MusicBot._find_text_channel static method."""

    def test_returns_system_channel_if_present(self, mock_container, mock_settings):
        """Should return guild system_channel when it exists and is a TextChannel."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        sys_channel = _make_text_channel()
        guild = _make_guild_mock(system_channel=sys_channel)
        # system_channel needs to pass isinstance check
        type(guild).system_channel = PropertyMock(return_value=sys_channel)

        result = MusicBot._find_text_channel(guild)
        assert result is sys_channel

    def test_falls_back_to_first_sendable_channel(self, mock_container, mock_settings):
        """Should return first sendable text channel when no system_channel."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        guild = _make_guild_mock(system_channel=None)
        no_send = _make_text_channel(can_send=False)
        can_send = _make_text_channel(can_send=True)
        guild.text_channels = [no_send, can_send]

        result = MusicBot._find_text_channel(guild)
        assert result is can_send

    def test_returns_none_when_no_channels(self, mock_container, mock_settings):
        """Should return None when no suitable text channel found."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        guild = _make_guild_mock(system_channel=None)
        guild.text_channels = []

        result = MusicBot._find_text_channel(guild)
        assert result is None

    def test_returns_none_when_no_sendable_channels(
        self, mock_container, mock_settings
    ):
        """Should return None when all channels lack send permissions."""
        from discord_music_player.infrastructure.discord.bot import MusicBot

        guild = _make_guild_mock(system_channel=None)
        no_send = _make_text_channel(can_send=False)
        guild.text_channels = [no_send]

        result = MusicBot._find_text_channel(guild)
        assert result is None


class TestPlaybackRecovery:
    @pytest.fixture
    def bot(self, mock_container, mock_settings):
        from discord_music_player.infrastructure.discord.bot import MusicBot

        mock_container.playback_service.recover_playback = AsyncMock(return_value=True)
        mock_container.playback_service.checkpoint_playback = AsyncMock(return_value=True)
        return MusicBot(mock_container, mock_settings)

    def setup_session(self, bot, *, state="playing", listeners=True):
        session = _make_session(state=state, queue_count=1)
        session.playback_channel_id = 999
        repo = bot.container.session_repository
        repo.get_all_active.return_value = [session]
        repo.get.return_value = session
        target = _make_voice_channel([not listeners])
        guild = _make_guild_mock()
        guild.unavailable = False
        guild.get_channel.return_value = target
        bot.get_guild = MagicMock(return_value=guild)
        return session, target, guild

    @pytest.mark.parametrize("state", ["playing", "paused"])
    async def test_recovers_in_original_channel_without_text_channel(self, bot, state):
        session, _, guild = self.setup_session(bot, state=state)
        await bot._resume_sessions()
        guild.get_channel.assert_called_once_with(session.playback_channel_id)
        bot.container.playback_service.recover_playback.assert_awaited_once_with(session)
        bot.container.session_repository.save.assert_not_awaited()

    async def test_database_restart_retries_in_saved_room_and_stays_paused(
        self, bot, tmp_path, monkeypatch
    ):
        from discord_music_player.application.interfaces.voice_adapter import VoiceAdapter
        from discord_music_player.application.services.playback_service import (
            PlaybackApplicationService,
        )
        from discord_music_player.infrastructure.persistence.database import Database
        from discord_music_player.infrastructure.persistence.repositories.session_repository import (
            SQLiteSessionRepository,
        )

        checkpoint = _make_session(state="paused", queue_count=1)
        checkpoint.set_playback_position(600)
        channel_id = 999
        path = str(tmp_path / "restart.sqlite")
        db = Database(path)
        await db.initialize()
        voice = MagicMock(spec=VoiceAdapter)
        voice.is_playing.return_value = False
        voice.is_paused.return_value = True
        resolver = AsyncMock()
        resolver.resolve.return_value = checkpoint.current_track.model_copy(
            update={"stream_url": "https://example.com/fresh"}
        )

        def attach_service(database):
            repo = SQLiteSessionRepository(database)
            bot.container.session_repository = repo
            bot.container.playback_service = PlaybackApplicationService(
                session_repository=repo,
                history_repository=AsyncMock(),
                voice_adapter=voice,
                audio_resolver=resolver,
            )
            return repo

        try:
            repo = attach_service(db)
            await repo.save(checkpoint)
            assert await bot.container.playback_service.checkpoint_playback(
                checkpoint.guild_id, channel_id
            )
        finally:
            await db.close()

        db = Database(path)
        await db.initialize()
        try:
            repo = attach_service(db)
            rooms = {room_id: _make_voice_channel([False]) for room_id in (321, channel_id)}
            guild = _make_guild_mock(voice_channels=list(rooms.values()))
            guild.unavailable = False
            guild.get_channel.side_effect = rooms.get
            bot.get_guild = MagicMock(return_value=guild)
            monkeypatch.setattr(
                "discord_music_player.infrastructure.discord.bot._RECOVERY_INITIAL_DELAY", 0
            )
            voice.is_paused.return_value = False
            voice.ensure_connected.side_effect = [False, True]
            voice.get_current_channel_id.side_effect = [None, None, channel_id]
            voice.play.return_value = voice.pause.return_value = True

            await asyncio.wait_for(bot._resume_sessions(), timeout=3)

            restored = await repo.get(checkpoint.guild_id)
            assert restored.is_paused and restored.elapsed_seconds == 600
            assert restored.current_track.webpage_url == checkpoint.current_track.webpage_url
            assert [track.webpage_url for track in restored.queue] == [
                track.webpage_url for track in checkpoint.queue
            ]
            assert [call.args for call in voice.ensure_connected.await_args_list] == [
                (checkpoint.guild_id, channel_id),
                (checkpoint.guild_id, channel_id),
            ]
            assert voice.play.await_args.kwargs["start_seconds"].value == 600
            voice.pause.assert_awaited_once_with(checkpoint.guild_id)
        finally:
            await db.close()

    async def test_missing_original_channel_preserves_legacy_session(self, bot):
        session, _, guild = self.setup_session(bot)
        session.playback_channel_id = None
        await bot._resume_sessions()
        guild.get_channel.assert_not_called()
        bot.container.playback_service.recover_playback.assert_not_awaited()
        assert session.current_track and len(session.queue) == 1

    async def test_queue_only_sessions_do_not_start_playback(self, bot):
        session, _, _ = self.setup_session(bot)
        session.current_track = None
        await bot._resume_sessions()
        bot.container.playback_service.recover_playback.assert_not_awaited()
        assert len(session.queue) == 1

    async def test_temporarily_missing_guild_and_empty_original_channel_are_retried(
        self, bot, monkeypatch
    ):
        session, target, guild = self.setup_session(bot, listeners=False)
        other = _make_voice_channel([False])
        other.id = 456
        guild.voice_channels = [other, target]
        bot.get_guild.side_effect = [None, guild, guild]
        waits = []

        async def wait(delay):
            waits.append(delay)
            if len(waits) == 2:
                target.members = [MagicMock(bot=False)]

        monkeypatch.setattr(asyncio, "sleep", wait)
        await bot._resume_sessions()
        assert len(waits) == 2
        assert all(call.args == (999,) for call in guild.get_channel.call_args_list)
        bot.container.playback_service.recover_playback.assert_awaited_once_with(session)

    async def test_retries_db_and_voice_failures_but_only_announces_once(self, bot, monkeypatch):
        session, _, guild = self.setup_session(bot)
        repo = bot.container.session_repository
        repo.get_all_active.side_effect = [OSError("db busy"), [session]]
        recover = bot.container.playback_service.recover_playback
        recover.side_effect = [False, TimeoutError(), True]
        channel = _make_text_channel()
        channel.send = AsyncMock(side_effect=RuntimeError("cannot send"))
        guild.system_channel = channel
        sleep = AsyncMock()
        monkeypatch.setattr(asyncio, "sleep", sleep)
        await bot._resume_sessions()
        assert sleep.await_count == 3
        assert recover.await_count == 3
        channel.send.assert_awaited_once()
        repo.save.assert_not_awaited()

    async def test_new_playback_decision_cancels_pending_retry(self, bot, monkeypatch):
        session, _, _ = self.setup_session(bot)
        changed = session.model_copy(deep=True)
        changed.stop()
        bot.container.session_repository.get.side_effect = [session, changed]
        recover = bot.container.playback_service.recover_playback
        recover.return_value = False
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        await bot._resume_sessions()
        recover.assert_awaited_once_with(session)

    async def test_shutdown_stops_recovery_and_checkpoints_before_voice_disconnect(self, bot):
        events = []
        waiting = asyncio.Event()

        async def recovery():
            waiting.set()
            try:
                await asyncio.Future()
            finally:
                events.append("cancel recovery")

        async def checkpoint(guild_id, channel_id):
            events.append((guild_id, channel_id))
            return True

        async def disconnect(*, force):
            assert force
            events.append("disconnect")

        bot._recovery_task = asyncio.create_task(recovery())
        await waiting.wait()
        vc = MagicMock(spec=discord.VoiceClient)
        vc.guild.id = 123
        vc.channel = MagicMock(id=456)
        vc.disconnect = AsyncMock(side_effect=disconnect)
        bot.container.playback_service.checkpoint_playback.side_effect = checkpoint
        with patch.object(type(bot), "voice_clients", PropertyMock(return_value=[vc])):
            await asyncio.gather(bot.close(), bot.close())
        assert events == ["cancel recovery", (123, 456), "disconnect"]
        bot.container.voice_adapter.set_on_track_end_callback.assert_called_once_with(None)
