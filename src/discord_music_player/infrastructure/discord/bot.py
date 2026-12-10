"""Main Discord bot class integrating the DI container, cog lifecycle, and background jobs."""

from __future__ import annotations

import asyncio
import signal
from typing import TYPE_CHECKING

import discord
from discord.ext import commands
from pydantic import BaseModel

from ...domain.shared.model_config import FrozenBoundaryArbitraryModelConfig
from ...utils.logging import get_logger
from ...utils.reply import format_duration

if TYPE_CHECKING:
    from ...config.container import Container
    from ...config.settings import Settings
    from ...domain.music.entities import GuildPlaybackSession

logger = get_logger(__name__)


_RECOVERY_INITIAL_DELAY = 5
_RECOVERY_MAX_DELAY = 60


class _LoopExceptionContext(BaseModel):
    """asyncio's loop-exception ``context`` mapping, validated at the handler boundary."""

    model_config = FrozenBoundaryArbitraryModelConfig

    message: str = "Unhandled exception in event loop"
    exception: BaseException | None = None


def _log_loop_exception(_loop: asyncio.AbstractEventLoop, context: dict[str, object]) -> None:
    """Route otherwise-unretrieved task and callback exceptions through the app logger."""
    parsed = _LoopExceptionContext.model_validate(context)
    logger.error("Unhandled exception in event loop: %s", parsed.message, exc_info=parsed.exception)


class MusicBot(commands.Bot):
    def __init__(self, container: Container, settings: Settings) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.voice_states = True
        intents.guilds = True
        intents.members = True
        intents.presences = True  # required for Member.activities (Spotify, etc.)

        super().__init__(
            command_prefix=settings.discord.command_prefix,
            intents=intents,
            help_command=None,
        )

        self.container: Container = container
        self.settings: Settings = settings
        self._shutdown_event: asyncio.Event = asyncio.Event()
        self._recovery_task: asyncio.Task[None] | None = None
        self._close_lock = asyncio.Lock()
        container.set_bot(self)

    async def setup_hook(self) -> None:
        logger.info("Setting up bot...")

        try:
            await self.container.initialize()
            logger.info("Container initialized successfully")
        except Exception as e:
            logger.exception("Failed to initialize container: %s", e)
            raise

        await self._load_cogs()
        self.tree.on_error = self._on_app_command_error

        try:
            cleanup_job = self.container.cleanup_job
            cleanup_job.start()
            logger.info("Cleanup job started")
        except Exception as e:
            logger.warning("Failed to start cleanup job: %s", e)

        if self.settings.discord.sync_on_startup:
            try:
                await self._sync_commands()
            except Exception as e:
                logger.warning("Failed to sync commands on startup: %s", e)

        logger.info("Bot setup complete")

    # ------------------------------------------------------------------
    # Session recovery
    # ------------------------------------------------------------------

    async def _resume_sessions(self) -> None:
        delay = _RECOVERY_INITIAL_DELAY
        while True:
            try:
                sessions = await self.container.session_repository.get_all_active()
                break
            except Exception:
                logger.exception("Could not load playback sessions for restart recovery")
                await asyncio.sleep(delay)
                delay = min(delay * 2, _RECOVERY_MAX_DELAY)

        async with asyncio.TaskGroup() as tasks:
            for session in sessions:
                if not session.state.is_active or session.current_track is None:
                    continue
                if session.playback_channel_id is None:
                    logger.warning(
                        "Recovery has no saved voice channel for guild %s", session.guild_id
                    )
                    continue
                tasks.create_task(self._recover_session(session))

    async def _recover_session(self, session: GuildPlaybackSession) -> None:
        guild_id = session.guild_id
        channel_id = session.playback_channel_id
        if channel_id is None or session.current_track is None:
            return

        delay = _RECOVERY_INITIAL_DELAY
        while True:
            try:
                fresh = await self.container.session_repository.get(guild_id)
                if fresh is None or fresh.recovery_identity != session.recovery_identity:
                    return
                guild = self.get_guild(guild_id)
                channel = guild.get_channel(channel_id) if guild and not guild.unavailable else None
                if (
                    guild is not None
                    and isinstance(channel, discord.VoiceChannel | discord.StageChannel)
                    and any(not member.bot for member in channel.members)
                    and await self.container.playback_service.recover_playback(session)
                ):
                    break
            except Exception:
                logger.exception("Playback recovery failed in guild %s; will retry", guild_id)

            await asyncio.sleep(delay)
            delay = min(delay * 2, _RECOVERY_MAX_DELAY)

        try:
            text_channel = self._find_text_channel(guild)
            if text_channel is not None:
                status = "Restored paused playback" if session.is_paused else "Resumed playback"
                position = (
                    f" at {format_duration(fresh.elapsed_seconds)}"
                    if fresh.playback_checkpoint_at is not None or fresh.is_paused
                    else ""
                )
                await text_channel.send(
                    f"{status}: **{session.current_track.title}**{position}",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
        except Exception:
            logger.warning(
                "Could not announce recovered playback in guild %s", guild_id, exc_info=True
            )

    @staticmethod
    def _find_text_channel(guild: discord.Guild) -> discord.TextChannel | None:
        """Find a suitable text channel to post the resume prompt."""
        if guild.system_channel and isinstance(guild.system_channel, discord.TextChannel):
            return guild.system_channel

        for channel in guild.text_channels:
            if channel.permissions_for(guild.me).send_messages:
                return channel

        return None

    # ------------------------------------------------------------------
    # Cog loading
    # ------------------------------------------------------------------

    async def _load_cogs(self) -> None:
        cog_pkg = "discord_music_player.infrastructure.discord.cogs"
        cogs = [
            f"{cog_pkg}.playback_cog",
            f"{cog_pkg}.queue_cog",
            f"{cog_pkg}.skip_cog",
            f"{cog_pkg}.now_playing_cog",
            f"{cog_pkg}.diagnostics_cog",
            f"{cog_pkg}.admin_cog",
            f"{cog_pkg}.health_cog",
            f"{cog_pkg}.info_cog",
            f"{cog_pkg}.event_cog",
            f"{cog_pkg}.analytics_cog",
            f"{cog_pkg}.favorites_cog",
            f"{cog_pkg}.saved_queue_cog",
        ]

        if self.container.ai_enabled:
            cogs.append(f"{cog_pkg}.radio_cog")
        else:
            logger.info("AI disabled — skipping radio_cog")

        loaded = 0
        failed = 0

        for cog in cogs:
            try:
                await self.load_extension(cog)
                logger.info("Loaded cog: %s", cog)
                loaded += 1
            except Exception as e:
                logger.exception("Failed to load cog %s: %s", cog, e)
                failed += 1

        logger.info("Cogs loaded: %s success, %s failed", loaded, failed)

    # ------------------------------------------------------------------
    # Error handling
    # ------------------------------------------------------------------

    async def _on_app_command_error(
        self, interaction: discord.Interaction, error: Exception
    ) -> None:
        """Global slash-command error handler; replies ephemerally to avoid channel spam."""
        cmd = interaction.command.name if interaction.command else "<unknown>"

        if isinstance(error, discord.app_commands.CheckFailure):
            # guild-only / permissions / cooldown / role — the message is user-facing.
            logger.info("Slash command check failed in '%s': %s", cmd, error)
            user_msg = str(error)
        else:
            # Unexpected (a bug, DB, voice). Log the traceback; don't leak it to the user.
            original = (
                error.original
                if isinstance(error, discord.app_commands.CommandInvokeError)
                else error
            )
            logger.exception("Slash command error in '%s'", cmd, exc_info=original)
            user_msg = "Something went wrong running that command."

        try:
            if interaction.response.is_done():
                await interaction.followup.send(user_msg, ephemeral=True)
            else:
                await interaction.response.send_message(user_msg, ephemeral=True)
        except discord.HTTPException:
            logger.warning("Failed to send error message to user")

    # ------------------------------------------------------------------
    # Command sync
    # ------------------------------------------------------------------

    async def _sync_commands(self) -> None:
        try:
            synced = await self.tree.sync()
            logger.info("Synced %s commands globally", len(synced))
        except Exception as e:
            logger.warning("Failed to sync commands globally: %s", e)

        for guild_id in self.settings.discord.test_guild_ids:
            guild = discord.Object(id=guild_id)
            try:
                self.tree.clear_commands(guild=guild)
                await self.tree.sync(guild=guild)
                logger.info("Cleared guild-scoped commands in %s", guild_id)
            except Exception as e:
                logger.warning("Failed to clear guild commands in %s: %s", guild_id, e)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def on_ready(self) -> None:
        logger.info(
            "Bot ready as %s (%s)",
            self.user,  # type: ignore
            self.user.id,  # type: ignore
        )
        logger.info("Connected to %s guilds", len(self.guilds))

        if (
            self._recovery_task is None
            and not self._close_lock.locked()
            and not self._shutdown_event.is_set()
        ):
            self._recovery_task = asyncio.create_task(
                self._resume_sessions(), name="playback-recovery"
            )

        activity = discord.Activity(type=discord.ActivityType.listening, name="/play")
        await self.change_presence(activity=activity)

    async def close(self) -> None:
        async with self._close_lock:
            if not self._shutdown_event.is_set():
                await self._close_playback_and_client()

    async def _close_playback_and_client(self) -> None:
        logger.info("Shutting down bot...")

        if self._recovery_task is not None:
            self._recovery_task.cancel()
            await asyncio.gather(self._recovery_task, return_exceptions=True)

        try:
            cleanup_job = self.container.cleanup_job
            await cleanup_job.stop()
            logger.info("Cleanup job stopped")
        except Exception as e:
            logger.warning("Error stopping cleanup job: %s", e)

        # Disable the track-end callback before disconnecting so that the
        # normal "track ended → advance queue → clear current track" flow
        # does NOT run.  This preserves the session state (current track +
        # queue) in the database so it can be resumed on next startup.
        voice_adapter = self.container.voice_adapter
        voice_adapter.set_on_track_end_callback(None)

        async def checkpoint_and_disconnect(vc: discord.VoiceProtocol) -> None:
            try:
                if isinstance(vc, discord.VoiceClient) and vc.channel is not None:
                    await self.container.playback_service.checkpoint_playback(
                        vc.guild.id, vc.channel.id
                    )
            except Exception:
                logger.exception("Could not save playback checkpoint before disconnect")
            try:
                await vc.disconnect(force=True)
            except Exception as e:
                logger.debug("Failed to disconnect voice client during shutdown: %r", e)

        async with asyncio.TaskGroup() as tasks:
            for vc in self.voice_clients:
                tasks.create_task(checkpoint_and_disconnect(vc))

        try:
            await self.container.shutdown()
            logger.info("Container shutdown complete")
        except Exception as e:
            logger.warning("Error during container shutdown: %s", e)

        await super().close()
        self._shutdown_event.set()
        logger.info("Bot shutdown complete")

    def run_with_graceful_shutdown(self, token: str, *, shutdown_timeout: float = 30.0) -> None:
        async def runner() -> None:
            async with self:
                loop = asyncio.get_running_loop()
                loop.set_exception_handler(_log_loop_exception)
                closing = False

                async def _graceful_close() -> None:
                    nonlocal closing
                    if closing:
                        return
                    closing = True
                    try:
                        await asyncio.wait_for(self.close(), timeout=shutdown_timeout)
                    except TimeoutError:
                        logger.warning(
                            "Graceful shutdown timed out after %.0fs, forcing exit",
                            shutdown_timeout,
                        )

                for sig in (signal.SIGINT, signal.SIGTERM):
                    loop.add_signal_handler(sig, lambda: asyncio.create_task(_graceful_close()))
                await self.start(token)

        asyncio.run(runner())


def create_bot(container: Container, settings: Settings) -> MusicBot:
    return MusicBot(container=container, settings=settings)
