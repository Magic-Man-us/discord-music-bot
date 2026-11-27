"""Playback Application Service - orchestrates audio playback operations."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary

from pydantic import ValidationError

from ...domain.music.entities import GuildPlaybackSession, Track
from ...domain.music.enums import PlaybackState
from ...domain.music.wrappers import StartSeconds
from ...domain.shared.datetime_utils import utcnow
from ...domain.shared.events import (
    QueueExhausted,
    TrackFinishedPlaying,
    TrackStartedPlaying,
    get_event_bus,
)
from ...domain.shared.types import MAX_DURATION_SECONDS, ChannelIdField, DiscordSnowflake
from ...utils.logging import get_logger

if TYPE_CHECKING:
    from ...domain.music.repository import SessionRepository, TrackHistoryRepository
    from ..interfaces.audio_resolver import AudioResolver
    from ..interfaces.voice_adapter import VoiceAdapter

logger = get_logger(__name__)


class PlaybackApplicationService:
    """Orchestrates audio playback across domain, voice adapter, and audio resolver."""

    def __init__(
        self,
        *,
        session_repository: SessionRepository,
        history_repository: TrackHistoryRepository,
        voice_adapter: VoiceAdapter,
        audio_resolver: AudioResolver,
    ) -> None:
        self._session_repo = session_repository
        self._history_repo = history_repository
        self._voice_adapter = voice_adapter
        self._audio_resolver = audio_resolver

        self._on_track_finished_callback: (
            Callable[[DiscordSnowflake, Track], Awaitable[None]] | None
        ) = None

        self._control_locks: WeakValueDictionary[DiscordSnowflake, asyncio.Lock] = (
            WeakValueDictionary()
        )

        self._voice_adapter.set_on_track_end_callback(self._on_voice_track_end)

    async def _on_voice_track_end(self, guild_id: DiscordSnowflake) -> None:
        async with self._control_lock(guild_id):
            session = await self._session_repo.get(guild_id)
            if (
                session is None
                or not session.is_playing
                or session.current_track is None
                or session.playback_checkpoint_at is not None
            ):
                return
            if self._voice_adapter.is_playing(guild_id) or self._voice_adapter.is_paused(guild_id):
                return
            track = session.current_track
            next_track = await self._advance_finished_session(session)
        await self._announce_finished(guild_id, track, next_track)

    def _control_lock(self, guild_id: DiscordSnowflake) -> asyncio.Lock:
        return self._control_locks.setdefault(guild_id, asyncio.Lock())

    def set_track_finished_callback(
        self, callback: Callable[[DiscordSnowflake, Track], Awaitable[None]] | None
    ) -> None:
        self._on_track_finished_callback = callback

    _MAX_RESOLVE_RETRIES: int = 3

    async def start_playback(
        self, guild_id: DiscordSnowflake, *, start_seconds: StartSeconds | None = None
    ) -> bool:
        """Start playback of the next track in queue.

        If stream-URL resolution fails, the track is discarded and the next
        track in the queue is tried, up to ``_MAX_RESOLVE_RETRIES`` times.
        """
        logger.info("start_playback called for guild %s", guild_id)

        async with self._control_lock(guild_id):
            for attempt in range(self._MAX_RESOLVE_RETRIES):
                session = await self._session_repo.get(guild_id)
                if session is None:
                    logger.warning("No session found for guild %s", guild_id)
                    return False

                logger.info(
                    "Session state=%s is_playing=%s has_current=%s queue_length=%s",
                    session.state,
                    session.is_playing,
                    session.current_track is not None,
                    session.queue_length,
                )

                if session.is_playing:
                    logger.info("Already playing in guild %s, returning True", guild_id)
                    return True

                had_current = session.current_track is not None
                track = await self._get_next_track(session)
                if track is None:
                    logger.warning("No tracks in queue for guild %s", guild_id)
                    return False

                logger.info("Got track to play: %s", track.title)

                await self._persist_playback_state(
                    guild_id,
                    current_track=track,
                    state=PlaybackState.IDLE,
                    remove_from_queue=not had_current,
                )

                track_title = track.title
                track = await self._ensure_stream_url(session, track, guild_id)
                if track is None:
                    # Resolution failed — _ensure_stream_url already cleared current_track.
                    # Loop back to try the next track in the queue.
                    logger.warning(
                        "Stream resolve failed for '%s' in guild %s, skipping to next (%d/%d)",
                        track_title,
                        guild_id,
                        attempt + 1,
                        self._MAX_RESOLVE_RETRIES,
                    )
                    start_seconds = None
                    continue

                if not await self._start_voice_playback(session, track, guild_id, start_seconds):
                    return False
                break

            else:
                logger.error(
                    "Exhausted %d resolve retries in guild %s, stopping",
                    self._MAX_RESOLVE_RETRIES,
                    guild_id,
                )
                return False

        await self._announce_started(guild_id, track)
        return True

    async def _announce_started(self, guild_id: DiscordSnowflake, track: Track) -> None:
        await get_event_bus().publish(
            TrackStartedPlaying(
                guild_id=guild_id,
                track_id=track.id,
                track_title=track.title,
                track_url=track.webpage_url,
                duration_seconds=track.duration_seconds,
            )
        )

    async def _get_next_track(self, session: GuildPlaybackSession) -> Track | None:
        if session.current_track is not None:
            return session.current_track

        track = session.dequeue()
        if track is not None:
            session.set_current_track(track)
        return track

    async def _ensure_stream_url(
        self, session: GuildPlaybackSession, track: Track, guild_id: DiscordSnowflake
    ) -> Track | None:
        """Resolve and attach a stream URL. Returns None on failure (caller retries)."""
        if track.stream_url:
            return track

        # resolve() is a network boundary; its contract is Track | None, but defend
        # against an implementation raising. A raise and a None both mean "no stream".
        try:
            resolved = await self._audio_resolver.resolve(track.webpage_url)
        except Exception:
            logger.exception("Stream resolution failed for %s", track.webpage_url)
            resolved = None

        if resolved is None:
            session.set_current_track(None)
            await self._persist_playback_state(
                guild_id,
                current_track=None,
                state=PlaybackState.IDLE,
            )
            return None

        track = track.with_resolved(resolved)
        session.set_current_track(track)
        return track

    async def _start_voice_playback(
        self,
        session: GuildPlaybackSession,
        track: Track,
        guild_id: DiscordSnowflake,
        seek: StartSeconds | None = None,
    ) -> bool:
        try:
            success = await self._voice_adapter.play(guild_id, track, start_seconds=seek)
            if not success:
                logger.error("Voice adapter failed to play in guild %s", guild_id)
                session.set_current_track(None)
                await self._persist_playback_state(
                    guild_id,
                    current_track=None,
                    state=PlaybackState.IDLE,
                )
                return False

            await self._persist_playback_state(
                guild_id,
                current_track=track,
                state=PlaybackState.PLAYING,
                position=seek,
            )
            await self._history_repo.record_play(guild_id=guild_id, track=track)
            logger.info("Started playing: %s in guild %s", track.title, guild_id)

            return True
        except Exception:
            logger.exception("Error starting playback")
            session.set_current_track(None)
            await self._persist_playback_state(
                guild_id,
                current_track=None,
                state=PlaybackState.IDLE,
            )
            return False

    async def checkpoint_playback(
        self, guild_id: DiscordSnowflake, channel_id: ChannelIdField
    ) -> bool:
        async with self._control_lock(guild_id):
            session = await self._session_repo.get(guild_id)
            if session is None or not session.state.is_active or session.current_track is None:
                return False
            if session.playback_checkpoint_at is not None:
                return True
            session = session.model_copy()
            session.playback_channel_id = channel_id
            audible = self._voice_adapter.is_playing(guild_id) or self._voice_adapter.is_paused(
                guild_id
            )
            session.playback_checkpoint_at = utcnow() if audible else session.last_activity
            await self._session_repo.save_recovery_state(session)
            return True

    async def recover_playback(self, expected: GuildPlaybackSession) -> bool:
        """Reconnect and restore only the playback instance selected for this recovery."""
        guild_id = expected.guild_id
        async with self._control_lock(guild_id):
            session = await self._session_repo.get(guild_id)
            if (
                session is None
                or session.recovery_identity != expected.recovery_identity
                or not session.state.is_active
                or session.current_track is None
                or session.playback_channel_id is None
            ):
                return False
            channel_id = session.playback_channel_id
            connected_channel = self._voice_adapter.get_current_channel_id(guild_id)
            if connected_channel is not None and connected_channel != channel_id:
                return False
            if self._voice_adapter.is_playing(guild_id) or self._voice_adapter.is_paused(guild_id):
                return session.playback_checkpoint_at is None and connected_channel == channel_id

            track = session.current_track
            session = session.model_copy()
            if session.playback_checkpoint_at is None:
                # After an abrupt exit the latest durable observation bounds the known position.
                session.playback_checkpoint_at = session.last_activity
                await self._session_repo.save_recovery_state(session)

            if not await self._voice_adapter.ensure_connected(guild_id, channel_id):
                return False
            resolved = await self._audio_resolver.resolve(track.webpage_url)
            if resolved is None or not resolved.stream_url:
                return False
            if self._voice_adapter.get_current_channel_id(guild_id) != channel_id:
                return False
            track = track.with_resolved(resolved)
            limit = MAX_DURATION_SECONDS
            if track.duration_seconds is not None:
                limit = max(0, track.duration_seconds - 1)
            position = min(session.elapsed_seconds, limit)
            try:
                if not await self._voice_adapter.play(
                    guild_id, track, start_seconds=StartSeconds.from_optional(position)
                ):
                    return False
                if session.is_paused and not await self._voice_adapter.pause(guild_id):
                    await self._voice_adapter.stop(guild_id)
                    return False
                session.current_track = track
                session.set_playback_position(position)
                session.touch()
                await self._session_repo.save_recovery_state(session, restored=True)
            except BaseException:
                await self._voice_adapter.stop(guild_id)
                raise

        await self._announce_started(guild_id, track)
        return True

    async def stop_playback(self, guild_id: DiscordSnowflake) -> bool:
        async with self._control_lock(guild_id):
            session = await self._session_repo.get(guild_id)
            if session is None or not session.state.is_active:
                return False

            try:
                await self._voice_adapter.stop(guild_id)
                session.stop()
                await self._persist_playback_state(
                    guild_id,
                    current_track=session.current_track,
                    state=session.state,
                )
                logger.info("Stopped playback in guild %s", guild_id)
                return True
            except Exception:
                logger.exception("Error stopping playback")
                return False

    async def pause_playback(self, guild_id: DiscordSnowflake) -> bool:
        async with self._control_lock(guild_id):
            session = await self._session_repo.get(guild_id)
            if session is None or not session.is_playing:
                return False

            try:
                if not await self._voice_adapter.pause(guild_id):
                    return False
                session.pause()
                await self._persist_playback_state(
                    guild_id,
                    current_track=session.current_track,
                    state=session.state,
                )
                logger.debug("Paused playback in guild %s", guild_id)
                return True
            except Exception:
                logger.exception("Error pausing playback")
                return False

    async def resume_playback(self, guild_id: DiscordSnowflake) -> bool:
        async with self._control_lock(guild_id):
            session = await self._session_repo.get(guild_id)
            if session is None or not session.is_paused:
                return False

            try:
                if not await self._voice_adapter.resume(guild_id):
                    return False
                session.resume()
                await self._persist_playback_state(
                    guild_id,
                    current_track=session.current_track,
                    state=session.state,
                )
                logger.debug("Resumed playback in guild %s", guild_id)
                return True
            except Exception:
                logger.exception("Error resuming playback")
                return False

    async def seek_playback(
        self, guild_id: DiscordSnowflake, *, start_seconds: StartSeconds
    ) -> bool:
        """Restart the current track at a specific timestamp."""
        async with self._control_lock(guild_id):
            session = await self._session_repo.get(guild_id)
            if session is None or session.current_track is None:
                return False
            return await self._seek_current(session, session.current_track, start_seconds)

    async def seek_relative(self, guild_id: DiscordSnowflake, offset_seconds: int) -> int | None:
        async with self._control_lock(guild_id):
            session = await self._session_repo.get(guild_id)
            if session is None or not session.state.is_active or session.current_track is None:
                return None
            try:
                target = StartSeconds(value=max(0, session.elapsed_seconds + offset_seconds))
            except ValidationError:
                return None
            if await self._seek_current(session, session.current_track, target):
                return target.value
            return None

    async def _seek_current(
        self, session: GuildPlaybackSession, track: Track, target: StartSeconds
    ) -> bool:
        guild_id = session.guild_id
        if track.duration_seconds is not None and target.value > track.duration_seconds:
            return False

        if not track.stream_url:
            try:
                resolved = await self._audio_resolver.resolve(track.webpage_url)
            except Exception:
                logger.exception("Stream resolution failed during seek")
                return False
            if resolved is None or not resolved.stream_url:
                return False
            track = track.with_resolved(resolved)
            if track.duration_seconds is not None and target.value > track.duration_seconds:
                return False

        was_paused = session.is_paused
        try:
            if not await self._voice_adapter.stop(guild_id):
                return False
        except Exception:
            logger.exception("Error stopping voice during seek")
            return False

        try:
            playing = await self._voice_adapter.play(guild_id, track, start_seconds=target)
            if playing and was_paused and not await self._voice_adapter.pause(guild_id):
                playing = False
            if playing:
                await self._persist_playback_state(
                    guild_id,
                    current_track=track,
                    state=PlaybackState.PAUSED if was_paused else PlaybackState.PLAYING,
                    position=target,
                )
                return True
        except Exception:
            logger.exception("Error restarting voice during seek")
        try:
            await self._voice_adapter.stop(guild_id)
        except Exception:
            logger.exception("Error cleaning up voice after failed seek")
        await self._persist_playback_state(guild_id, current_track=track, state=PlaybackState.IDLE)
        return False

    async def skip_track(self, guild_id: DiscordSnowflake) -> Track | None:
        """Skip the current track and return it, or None if nothing was playing."""
        async with self._control_lock(guild_id):
            session = await self._session_repo.get(guild_id)
            if session is None or session.current_track is None:
                return None
            skipped_track = session.current_track
            try:
                await self._voice_adapter.stop(guild_id)
            except Exception:
                logger.exception("Error stopping voice during skip")
            next_track = await self._advance_finished_session(session)

        await self._history_repo.mark_finished(
            guild_id=guild_id,
            track_id=skipped_track.id,
            skipped=True,
        )

        await get_event_bus().publish(
            TrackFinishedPlaying(
                guild_id=guild_id,
                track_id=skipped_track.id,
                track_title=skipped_track.title,
                was_skipped=True,
            )
        )

        if next_track:
            await self.start_playback(guild_id)

        logger.info("Skipped track: %s in guild %s", skipped_track.title, guild_id)
        return skipped_track

    async def handle_track_finished(self, guild_id: DiscordSnowflake, track: Track) -> None:
        logger.debug("Track finished: %s in guild %s", track.title, guild_id)

        session = await self._session_repo.get(guild_id)
        if session is None:
            return

        next_track = await self._advance_finished_session(session)
        await self._announce_finished(guild_id, track, next_track)

    async def _advance_finished_session(self, session: GuildPlaybackSession) -> Track | None:
        if not session.is_idle:
            session.transition_to(PlaybackState.IDLE)
        next_track = session.advance_to_next_track()
        await self._session_repo.save(session)
        return next_track

    async def _announce_finished(
        self, guild_id: DiscordSnowflake, track: Track, next_track: Track | None
    ) -> None:
        await self._history_repo.mark_finished(
            guild_id=guild_id,
            track_id=track.id,
            skipped=False,
        )

        await get_event_bus().publish(
            TrackFinishedPlaying(
                guild_id=guild_id,
                track_id=track.id,
                track_title=track.title,
                was_skipped=False,
            )
        )

        # Announce the finished track (auto-deleting line). The now-playing embed
        # itself is updated by the TrackStartedPlaying auto-poster when start_playback
        # runs below, so every transition path shares one update mechanism.
        if self._on_track_finished_callback:
            try:
                await self._on_track_finished_callback(guild_id, track)
            except Exception:
                logger.exception("Error in track finished callback")

        if next_track:
            await self.start_playback(guild_id)
        else:
            logger.info("Queue empty in guild %s", guild_id)
            await get_event_bus().publish(
                QueueExhausted(
                    guild_id=guild_id,
                    last_track_id=track.id,
                    last_track_title=track.title,
                )
            )

    def _tracks_match(self, left: Track, right: Track) -> bool:
        """Check whether two tracks refer to the same queued entry."""
        if left.requested_at and right.requested_at:
            return left.id == right.id and left.requested_at == right.requested_at
        return (
            left.id == right.id
            and left.webpage_url == right.webpage_url
            and left.requested_by_id == right.requested_by_id
        )

    def _remove_first_matching_track(self, queue: list[Track], target: Track) -> bool:
        for index, track in enumerate(queue):
            if self._tracks_match(track, target):
                queue.pop(index)
                return True
        return False

    async def _persist_playback_state(
        self,
        guild_id: DiscordSnowflake,
        *,
        current_track: Track | None,
        state: PlaybackState | None = None,
        remove_from_queue: bool = False,
        position: StartSeconds | None = None,
    ) -> None:
        """Persist playback state without discarding concurrent queue updates."""
        session = await self._session_repo.get(guild_id)
        if session is None:
            return

        if remove_from_queue and current_track is not None:
            removed = self._remove_first_matching_track(session.queue, current_track)
            if not removed:
                logger.warning(
                    "Expected track not found in queue for guild %s during playback start",
                    guild_id,
                )

        session.set_current_track(current_track)
        if state is not None and state != session.state:
            if session.state.can_transition_to(state):
                session.transition_to(state)
            else:
                logger.warning(
                    "Skipping invalid transition %s -> %s for guild %s",
                    session.state,
                    state,
                    guild_id,
                )

        if state is not None and state.is_active:
            session.playback_channel_id = self._voice_adapter.get_current_channel_id(guild_id)
        if position is not None:
            session.set_playback_position(position.value)

        session.touch()
        await self._session_repo.save(session)

    async def cleanup_guild(self, guild_id: DiscordSnowflake) -> None:
        """Release voice and session resources for a guild."""
        async with self._control_lock(guild_id):
            try:
                await self._voice_adapter.stop(guild_id)
                await self._voice_adapter.disconnect(guild_id)
            except Exception:
                logger.debug("Error during voice cleanup")

            await self._session_repo.delete(guild_id)
            logger.info("Cleaned up guild %s", guild_id)
