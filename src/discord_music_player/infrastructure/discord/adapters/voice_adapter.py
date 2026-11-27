"""Discord voice adapter implementing VoiceAdapter for connection and playback."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import discord

from ....application.interfaces.voice_adapter import VoiceAdapter
from ....config.settings import AudioSettings
from ....domain.shared.constants import AudioConstants, TimeConstants
from ....domain.shared.types import DiscordSnowflake
from ....utils.logging import get_logger
from ..services.guild_lock_registry import GuildLockRegistry
from .buffered_source import BufferedAudioSource

if TYPE_CHECKING:
    from ....domain.music.entities import Track
    from ....domain.music.wrappers import StartSeconds

logger = get_logger(__name__)

DEFAULT_VOLUME: float = 0.2

# Conservative User-Agent allowlist: a value from yt-dlp's per-format headers is
# interpolated into the FFmpeg before_options string (shlex-split), so anything with
# quotes/CRLF/exotic chars could inject extra ffmpeg arguments. Reject and fall back.
_SAFE_USER_AGENT_RE: Final[re.Pattern[str]] = re.compile(r"^[\w .,:;/()+-]+$")


async def _safe_voice_op(label: str, coro: Awaitable[bool]) -> bool:
    """Execute a voice operation, logging failures and returning False on error."""
    try:
        return await coro
    except TimeoutError:
        logger.error("Timeout during %s", label)
    except discord.Forbidden:
        logger.error("No permission for %s", label)
    except discord.ClientException as exc:
        logger.error("Client error during %s: %r", label, exc)
    except Exception:
        logger.exception("Failed: %s", label)
    return False


@dataclass(frozen=True, slots=True, eq=False)
class _Playback:
    track: Track


class DiscordVoiceAdapter(VoiceAdapter):
    def __init__(self, bot: discord.Client, settings: AudioSettings | None = None) -> None:
        self._connection_locks = GuildLockRegistry()
        self._bot = bot
        self._settings = settings or AudioSettings()
        self._volume = self._settings.default_volume
        self._on_track_end: Callable[[int], Awaitable[None]] | None = None
        self._playbacks: dict[DiscordSnowflake, _Playback] = {}
        self._ffmpeg_options = self._settings.ffmpeg_options
        self._normalize_audio = self._settings.normalize_audio
        self._prebuffer = self._settings.prebuffer
        # Resolve User-Agent from primary player_client
        primary_client = self._settings.player_client[0] if self._settings.player_client else "web"
        self._user_agent = (
            AudioConstants.ANDROID_USER_AGENT
            if primary_client == "android"
            else AudioConstants.WEB_USER_AGENT
        )

    def _get_voice_client(self, guild_id: DiscordSnowflake) -> discord.VoiceClient | None:
        guild = self._bot.get_guild(guild_id)
        if not guild:
            return None

        vc = guild.voice_client
        return vc if isinstance(vc, discord.VoiceClient) else None

    def _get_guild(self, guild_id: DiscordSnowflake) -> discord.Guild | None:
        return self._bot.get_guild(guild_id)

    async def connect(self, guild_id: DiscordSnowflake, channel_id: DiscordSnowflake) -> bool:
        guild = self._get_guild(guild_id)
        if not guild:
            logger.warning("Guild %s not found", guild_id)
            return False

        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.VoiceChannel | discord.StageChannel):
            logger.warning("Channel %s is not a voice channel", channel_id)
            return False

        async def _do() -> bool:
            # Timeout must be discord.py's own: an external asyncio.timeout cancels
            # connect() mid-handshake, skipping its cleanup and leaving a stale
            # voice client registered that wedges every later connect attempt.
            await channel.connect(timeout=TimeConstants.VOICE_CONNECT_TIMEOUT, self_deaf=True)
            logger.info("Connected to voice channel %s in %s", channel.name, guild.name)
            return True

        return await _safe_voice_op(f"connect to channel {channel_id}", _do())

    async def _ensure_self_deaf(
        self,
        guild: discord.Guild,
        channel: discord.VoiceChannel | discord.StageChannel | None,
    ) -> None:
        """Ensure the bot is self-deafened in the guild's current voice connection."""
        try:
            if channel is None:
                return
            await guild.change_voice_state(channel=channel, self_deaf=True)
        except Exception as exc:
            logger.debug("Failed to self-deafen in guild %s: %r", guild.id, exc)

    async def disconnect(self, guild_id: DiscordSnowflake) -> bool:
        self._playbacks.pop(guild_id, None)
        vc = self._get_voice_client(guild_id)
        if not vc:
            return True  # Not connected

        async def _do() -> bool:
            await vc.disconnect(force=True)
            logger.info("Disconnected from voice in guild %s", guild_id)
            return True

        return await _safe_voice_op(f"disconnect from guild {guild_id}", _do())

    async def ensure_connected(
        self, guild_id: DiscordSnowflake, channel_id: DiscordSnowflake
    ) -> bool:
        """Join the requested room when free, preserving any active connection."""
        async with self._connection_locks.get(guild_id):
            vc = self._get_voice_client(guild_id)
            if vc and vc.is_connected():
                return vc.channel is not None and vc.channel.id == channel_id

            if vc:
                logger.warning("Found stale voice client in guild %s, cleaning up", guild_id)
                if not await self.disconnect(guild_id):
                    return False
            return await self.connect(guild_id, channel_id)

    async def move_to(self, guild_id: DiscordSnowflake, channel_id: DiscordSnowflake) -> bool:
        vc = self._get_voice_client(guild_id)
        if not vc:
            return await self.connect(guild_id, channel_id)

        guild = self._get_guild(guild_id)
        if not guild:
            return False

        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.VoiceChannel | discord.StageChannel):
            logger.warning("Channel %s is not a voice channel", channel_id)
            return False

        async def _do() -> bool:
            await vc.move_to(channel, timeout=TimeConstants.VOICE_CONNECT_TIMEOUT)
            await self._ensure_self_deaf(guild, channel)
            logger.info("Moved to voice channel %s", channel.name)
            return True

        return await _safe_voice_op(f"move to channel {channel_id}", _do())

    async def play(
        self,
        guild_id: DiscordSnowflake,
        track: Track,
        *,
        start_seconds: StartSeconds | None = None,
    ) -> bool:
        vc = self._get_voice_client(guild_id)
        if not vc:
            logger.warning("Not connected to voice in guild %s", guild_id)
            return False

        if not track.stream_url:
            logger.error("No stream URL found for %s", track.title)
            return False

        self._playbacks.pop(guild_id, None)
        if vc.is_playing() or vc.is_paused():
            vc.stop()

        try:
            # User-Agent must match the client that minted the stream URL or YouTube 403s.
            # Prefer the resolved format's own UA, but only if it passes the allowlist
            # (it is interpolated into FFmpeg args); otherwise fall back to the default.
            candidate_ua = (track.stream_headers or {}).get("User-Agent")
            user_agent = (
                candidate_ua
                if candidate_ua and _SAFE_USER_AGENT_RE.match(candidate_ua)
                else self._user_agent
            )
            base_before_opts = self._ffmpeg_options.get("before_options", "")
            before_opts = f'{base_before_opts} -headers "User-Agent: {user_agent}"'
            if start_seconds is not None:
                before_opts = f"-ss {start_seconds.value} {before_opts}"
            base_opts = self._ffmpeg_options.get("options", "")

            af_filters = [f"afade=t=in:ss=0:d={AudioConstants.FADE_IN_SECONDS}"]
            if self._normalize_audio:
                af_filters.append(AudioConstants.DYNAUDNORM_FILTER)
            fade_opts = f'{base_opts} -af "{",".join(af_filters)}"'

            source: discord.AudioSource = discord.FFmpegPCMAudio(
                track.stream_url,
                before_options=before_opts,
                options=fade_opts,
            )
            if self._prebuffer.enabled:
                source = BufferedAudioSource(source, self._prebuffer)

            volume_source = discord.PCMVolumeTransformer(source, volume=self._volume)
            playback = _Playback(track)

            def after_callback(error: Exception | None = None) -> None:
                logger.info("Track ended in guild %s (error: %s)", guild_id, error)
                if error:
                    logger.warning("Playback error in guild %s: %s", guild_id, error)

                future = asyncio.run_coroutine_threadsafe(
                    self._handle_track_end(guild_id, playback),
                    self._bot.loop,
                )
                future.add_done_callback(
                    lambda f, gid=guild_id: (
                        logger.error("track-end handler raised in guild %s: %r", gid, f.exception())
                        if not f.cancelled() and f.exception()
                        else None
                    )
                )

            try:
                vc.play(volume_source, after=after_callback)
            except Exception:
                volume_source.cleanup()
                raise
            self._playbacks[guild_id] = playback
            logger.info("Started playing '%s' in guild %s", track.title, guild_id)
            return True

        except Exception:
            logger.exception("Failed to start playback in guild %s", guild_id)
            return False

    async def stop(self, guild_id: DiscordSnowflake) -> bool:
        self._playbacks.pop(guild_id, None)
        vc = self._get_voice_client(guild_id)
        if not vc:
            return True

        if vc.is_playing() or vc.is_paused():
            vc.stop()
            logger.info("Stopped playback in guild %s", guild_id)
            return True

        return True

    async def pause(self, guild_id: DiscordSnowflake) -> bool:
        vc = self._get_voice_client(guild_id)
        if not vc:
            return False

        if vc.is_playing():
            vc.pause()
            logger.info("Paused playback in guild %s", guild_id)
            return True

        return False

    async def resume(self, guild_id: DiscordSnowflake) -> bool:
        vc = self._get_voice_client(guild_id)
        if not vc:
            return False

        if vc.is_paused():
            vc.resume()
            logger.info("Resumed playback in guild %s", guild_id)
            return True

        return False

    def is_connected(self, guild_id: DiscordSnowflake) -> bool:
        vc = self._get_voice_client(guild_id)
        return vc is not None and vc.is_connected()

    def is_playing(self, guild_id: DiscordSnowflake) -> bool:
        vc = self._get_voice_client(guild_id)
        return vc is not None and vc.is_playing()

    def is_paused(self, guild_id: DiscordSnowflake) -> bool:
        vc = self._get_voice_client(guild_id)
        return vc is not None and vc.is_paused()

    async def get_listeners(self, guild_id: DiscordSnowflake) -> list[int]:
        """Return user IDs of non-bot, non-deafened members in the voice channel."""
        vc = self._get_voice_client(guild_id)
        if not vc or not vc.channel:
            return []

        listeners: list[int] = []
        for member in vc.channel.members:
            if member.bot:
                continue
            if member.voice and member.voice.deaf:
                continue
            if member.voice and member.voice.self_deaf:
                continue
            listeners.append(member.id)

        return listeners

    def get_current_channel_id(self, guild_id: DiscordSnowflake) -> int | None:
        vc = self._get_voice_client(guild_id)
        if vc and vc.channel:
            return vc.channel.id
        return None

    def set_on_track_end_callback(
        self,
        callback: Callable[[int], Awaitable[None]] | None,
    ) -> None:
        self._on_track_end = callback

    async def _handle_track_end(self, guild_id: DiscordSnowflake, playback: _Playback) -> None:
        # Discord can deliver the old FFmpeg thread's callback after a seek
        # has started a new source for the very same track.
        if self._playbacks.get(guild_id) is not playback:
            return
        del self._playbacks[guild_id]

        if self._on_track_end:
            logger.debug("Calling track end callback for guild %s", guild_id)
            try:
                await self._on_track_end(guild_id)
            except Exception:
                logger.exception("Error in track end callback for guild %s", guild_id)
        else:
            logger.warning("No track end callback set for guild %s", guild_id)

    def get_current_track(self, guild_id: DiscordSnowflake) -> Track | None:
        playback = self._playbacks.get(guild_id)
        return playback.track if playback else None

    def set_volume(self, guild_id: DiscordSnowflake, volume: float) -> bool:
        vc = self._get_voice_client(guild_id)
        if not vc or not vc.source:
            return False

        if isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = max(0.0, min(2.0, volume))
            return True

        return False

    @asynccontextmanager
    async def voice_connection(
        self, guild_id: DiscordSnowflake, channel_id: DiscordSnowflake
    ) -> AsyncIterator[bool]:
        """Context manager that connects on enter and disconnects on exit."""
        connected = False
        try:
            connected = await self.ensure_connected(guild_id, channel_id)
            yield connected
        except Exception:
            logger.exception("Error in voice connection context")
            raise
        finally:
            if connected:
                try:
                    await self.disconnect(guild_id)
                    logger.debug("Cleaned up voice connection for guild %s", guild_id)
                except Exception:
                    logger.exception("Error during voice cleanup")
