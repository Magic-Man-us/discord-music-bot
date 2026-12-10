"""Queue Application Service - manages queue operations."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...domain.music.entities import Track
from ...domain.music.enums import LoopMode
from ...domain.shared.datetime_utils import utcnow
from ...domain.shared.exceptions import BusinessRuleViolationError
from ...domain.shared.types import DiscordSnowflake, NonEmptyStr, QueuePositionInt
from ...utils.logging import get_logger
from .queue_models import (
    BatchEnqueueResult,
    EnqueueFailure,
    EnqueueOk,
    EnqueueResult,
    QueueSnapshot,
)

if TYPE_CHECKING:
    from ...domain.music.repository import SessionRepository

logger = get_logger(__name__)


class QueueApplicationService:
    def __init__(
        self,
        *,
        session_repository: SessionRepository,
    ) -> None:
        self._session_repo = session_repository

    async def enqueue(
        self,
        guild_id: DiscordSnowflake,
        track: Track,
        user_id: DiscordSnowflake | None,
        user_name: NonEmptyStr,
    ) -> EnqueueResult:
        async with self._session_repo.write() as sessions:
            session = await sessions.get_or_create(guild_id)
            was_idle = session.current_track is None

            track_with_requester = track.with_requester(
                user_id=user_id,
                user_name=user_name,
                requested_at=utcnow(),
            )

            try:
                position = session.enqueue(track_with_requester)
            except BusinessRuleViolationError as exc:
                return EnqueueFailure(message=exc.message)

            await sessions.save(session)
            logger.info(
                "Enqueued track '%s' at position %s in guild %s",
                track.title,
                position.value,
                guild_id,
            )

            message = (
                f"Now playing: {track.title}"
                if was_idle
                else f"Added to queue at position {position.value + 1}"
            )
            return EnqueueOk(
                track=track_with_requester,
                position=position.value,
                queue_length=session.queue_length,
                should_start=was_idle,
                message=message,
            )

    async def enqueue_next(
        self,
        guild_id: DiscordSnowflake,
        track: Track,
        user_id: DiscordSnowflake | None,
        user_name: NonEmptyStr,
    ) -> EnqueueResult:
        async with self._session_repo.write() as sessions:
            session = await sessions.get_or_create(guild_id)

            track_with_requester = track.with_requester(
                user_id=user_id,
                user_name=user_name,
                requested_at=utcnow(),
            )

            try:
                position = session.enqueue_next(track_with_requester)
            except BusinessRuleViolationError as exc:
                return EnqueueFailure(message=exc.message)

            await sessions.save(session)
            logger.info("Enqueued track '%s' to play next in guild %s", track.title, guild_id)

            return EnqueueOk(
                track=track_with_requester,
                position=position.value,
                queue_length=session.queue_length,
                message="Added to play next",
            )

    async def enqueue_batch(
        self,
        guild_id: DiscordSnowflake,
        tracks: list[Track],
        user_id: DiscordSnowflake | None,
        user_name: NonEmptyStr,
    ) -> BatchEnqueueResult:
        """Enqueue multiple tracks in a single session load/save cycle."""
        if not tracks:
            return BatchEnqueueResult()

        async with self._session_repo.write() as sessions:
            session = await sessions.get_or_create(guild_id)
            should_start = session.current_track is None

            now = utcnow()
            accepted: list[Track] = []
            for track in tracks:
                tagged = track.with_requester(
                    user_id=user_id, user_name=user_name, requested_at=now
                )
                try:
                    session.enqueue(tagged)
                except BusinessRuleViolationError:
                    continue
                accepted.append(tagged)

            if accepted:
                await sessions.save(session)
                logger.info(
                    "Batch-enqueued %d/%d tracks in guild %s", len(accepted), len(tracks), guild_id
                )

            return BatchEnqueueResult(
                accepted_tracks=tuple(accepted), should_start=should_start and bool(accepted)
            )

    async def remove(self, guild_id: DiscordSnowflake, position: QueuePositionInt) -> Track | None:
        async with self._session_repo.write() as sessions:
            session = await sessions.get(guild_id)
            if session is None:
                return None

            track = session.remove_at(position)
            if track:
                await sessions.save(session)
                logger.info("Removed track '%s' from queue in guild %s", track.title, guild_id)

            return track

    async def clear(self, guild_id: DiscordSnowflake) -> int:
        async with self._session_repo.write() as sessions:
            session = await sessions.get(guild_id)
            if session is None:
                return 0

            count = session.clear_queue()
            await sessions.save(session)
            logger.info("Cleared %s tracks from queue in guild %s", count, guild_id)
            return count

    async def clear_recommendations(self, guild_id: DiscordSnowflake) -> int:
        async with self._session_repo.write() as sessions:
            session = await sessions.get(guild_id)
            if session is None:
                return 0

            count = session.clear_recommendations()
            await sessions.save(session)
            logger.info("Cleared %d AI recommendations from queue in guild %s", count, guild_id)
            return count

    async def shuffle(self, guild_id: DiscordSnowflake) -> bool:
        async with self._session_repo.write() as sessions:
            session = await sessions.get(guild_id)
            if session is None or not session.queue:
                return False

            session.shuffle()
            await sessions.save(session)
            logger.info("Shuffled queue in guild %s", guild_id)
            return True

    async def move(
        self, guild_id: DiscordSnowflake, from_pos: QueuePositionInt, to_pos: QueuePositionInt
    ) -> bool:
        async with self._session_repo.write() as sessions:
            session = await sessions.get(guild_id)
            if session is None:
                return False

            success = session.move_track(from_pos, to_pos)
            if success:
                await sessions.save(session)
                logger.info("Moved track from %s to %s in guild %s", from_pos, to_pos, guild_id)

            return success

    async def get_queue(self, guild_id: DiscordSnowflake) -> QueueSnapshot:
        session = await self._session_repo.get(guild_id)
        if session is None:
            return QueueSnapshot(
                current_track=None,
                tracks=[],
                total_tracks=0,
                total_duration=None,
            )

        total_duration = 0
        has_all_durations = True

        if session.current_track and session.current_track.duration_seconds:
            total_duration += session.current_track.duration_seconds
        elif session.current_track:
            has_all_durations = False

        for track in session.queue:
            if track.duration_seconds:
                total_duration += track.duration_seconds
            else:
                has_all_durations = False

        return QueueSnapshot(
            current_track=session.current_track,
            tracks=list(session.queue),
            total_tracks=session.queue_length + (1 if session.current_track else 0),
            total_duration=total_duration if has_all_durations else None,
        )

    async def toggle_loop(self, guild_id: DiscordSnowflake) -> LoopMode:
        async with self._session_repo.write() as sessions:
            session = await sessions.get_or_create(guild_id)
            new_mode = session.toggle_loop()
            await sessions.save(session)
            logger.info("Loop mode changed to %s in guild %s", new_mode.value, guild_id)
            return new_mode
