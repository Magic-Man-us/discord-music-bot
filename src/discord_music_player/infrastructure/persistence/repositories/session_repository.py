"""SQLite implementation of the session repository."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from pydantic import BaseModel

from ....domain.music.entities import GuildPlaybackSession, Track
from ....domain.music.enums import LoopMode, PlaybackState
from ....domain.music.repository import SessionRepository
from ....domain.shared.datetime_utils import UtcDateTime
from ....domain.shared.model_config import FrozenModelConfig
from ....domain.shared.types import ChannelIdField, UtcDatetimeField
from ....utils.logging import get_logger
from ..models import (
    QUEUE_TRACKS_INSERT_SQL,
    QueueTrackRow,
    TrackRow,
)

if TYPE_CHECKING:
    from aiosqlite import Connection

    from ..database import Database, SqlRow

logger = get_logger(__name__)


class _SessionMetadata(BaseModel):
    model_config = FrozenModelConfig

    state: PlaybackState
    loop_mode: LoopMode
    created_at: UtcDatetimeField
    last_activity: UtcDatetimeField
    playback_started_at: UtcDatetimeField | None = None
    playback_paused_at: UtcDatetimeField | None = None
    playback_checkpoint_at: UtcDatetimeField | None = None
    playback_channel_id: ChannelIdField | None = None

    @staticmethod
    def from_row(row: SqlRow) -> _SessionMetadata:
        raw_started = row.get("playback_started_at")
        raw_paused = row.get("playback_paused_at")
        raw_checkpoint = row.get("playback_checkpoint_at")
        return _SessionMetadata(
            state=PlaybackState(row["state"]),
            loop_mode=LoopMode(row["loop_mode"]),
            created_at=UtcDateTime.from_iso(row["created_at"]).dt,
            last_activity=UtcDateTime.from_iso(row["last_activity"]).dt,
            playback_started_at=UtcDateTime.from_iso(raw_started).dt if raw_started else None,
            playback_paused_at=UtcDateTime.from_iso(raw_paused).dt if raw_paused else None,
            playback_checkpoint_at=UtcDateTime.from_iso(raw_checkpoint).dt
            if raw_checkpoint
            else None,
            playback_channel_id=row.get("playback_channel_id"),
        )


class _SessionAccess:
    def __init__(self, connection: Connection) -> None:
        self._conn = connection

    async def get(self, guild_id: int) -> GuildPlaybackSession | None:
        cursor = await self._conn.execute(
            "SELECT * FROM guild_sessions WHERE guild_id = ?",
            (guild_id,),
        )

        session_row = await cursor.fetchone()
        if session_row is None:
            return None

        cursor = await self._conn.execute(
            """
            SELECT * FROM queue_tracks
            WHERE guild_id = ?
            ORDER BY position ASC
            """,
            (guild_id,),
        )

        queue_rows = await cursor.fetchall()
        queue: list[Track] = []
        current_track: Track | None = None

        for raw_row in queue_rows:
            row = TrackRow.model_validate(dict(raw_row))
            track = row.to_track()
            if raw_row["is_current"]:
                current_track = track
            else:
                queue.append(track)

        meta = _SessionMetadata.from_row(dict(session_row))
        return GuildPlaybackSession(
            guild_id=guild_id,
            queue=queue,
            current_track=current_track,
            **meta.model_dump(),
        )

    async def save(self, session: GuildPlaybackSession) -> None:
        conn = self._conn
        started_at_iso = (
            UtcDateTime(session.playback_started_at).iso
            if session.playback_started_at is not None
            else None
        )
        await conn.execute(
            """
            INSERT INTO guild_sessions (guild_id, state, loop_mode, created_at, last_activity, playback_started_at, playback_paused_at, playback_checkpoint_at, playback_channel_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                state = excluded.state,
                loop_mode = excluded.loop_mode,
                last_activity = excluded.last_activity,
                playback_started_at = excluded.playback_started_at,
                playback_paused_at = excluded.playback_paused_at,
                playback_checkpoint_at = excluded.playback_checkpoint_at,
                playback_channel_id = excluded.playback_channel_id
            """,
            (
                session.guild_id,
                session.state.value,
                session.loop_mode.value,
                UtcDateTime(session.created_at).iso,
                UtcDateTime(session.last_activity).iso,
                started_at_iso,
                UtcDateTime(session.playback_paused_at).iso if session.playback_paused_at else None,
                UtcDateTime(session.playback_checkpoint_at).iso
                if session.playback_checkpoint_at
                else None,
                session.playback_channel_id,
            ),
        )

        await conn.execute(
            "DELETE FROM queue_tracks WHERE guild_id = ?",
            (session.guild_id,),
        )

        if session.current_track:
            row = QueueTrackRow.from_track(
                session.current_track,
                guild_id=session.guild_id,
                position=-1,
                is_current=True,
            )
            await conn.execute(QUEUE_TRACKS_INSERT_SQL, row.model_dump())

        for position, track in enumerate(session.queue):
            row = QueueTrackRow.from_track(
                track,
                guild_id=session.guild_id,
                position=position,
                is_current=False,
            )
            await conn.execute(QUEUE_TRACKS_INSERT_SQL, row.model_dump())

        logger.debug("Saved session for guild %s", session.guild_id)

    async def get_or_create(self, guild_id: int) -> GuildPlaybackSession:
        session = await self.get(guild_id)
        if session is not None:
            return session

        session = GuildPlaybackSession(guild_id=guild_id)
        await self.save(session)
        return session


class SQLiteSessionRepository(SessionRepository):
    def __init__(self, database: Database) -> None:
        self._db = database

    @asynccontextmanager
    async def write(self) -> AsyncIterator[_SessionAccess]:
        async with self._db.transaction() as conn:
            await conn.execute("BEGIN IMMEDIATE")
            yield _SessionAccess(conn)

    async def get(self, guild_id: int) -> GuildPlaybackSession | None:
        async with self._db.connection() as conn:
            await conn.execute("BEGIN")
            return await _SessionAccess(conn).get(guild_id)

    async def get_or_create(self, guild_id: int) -> GuildPlaybackSession:
        async with self.write() as sessions:
            return await sessions.get_or_create(guild_id)

    async def save(self, session: GuildPlaybackSession) -> None:
        async with self.write() as sessions:
            await sessions.save(session)

    async def delete_if_empty(self, guild_id: int) -> bool:
        async with self._db.transaction() as conn:
            await conn.execute("BEGIN IMMEDIATE")
            cursor = await conn.execute(
                "SELECT 1 FROM queue_tracks WHERE guild_id = ? LIMIT 1", (guild_id,)
            )
            if await cursor.fetchone() is not None:
                return False
            await conn.execute("DELETE FROM guild_sessions WHERE guild_id = ?", (guild_id,))
            return True

    async def save_recovery_state(
        self, session: GuildPlaybackSession, *, restored: bool = False
    ) -> None:
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE guild_sessions SET playback_started_at=?, playback_paused_at=?, "
                "playback_checkpoint_at=?, playback_channel_id=?, last_activity=? WHERE guild_id=?",
                (
                    UtcDateTime(session.playback_started_at).iso
                    if session.playback_started_at
                    else None,
                    UtcDateTime(session.playback_paused_at).iso
                    if session.playback_paused_at
                    else None,
                    UtcDateTime(session.playback_checkpoint_at).iso
                    if session.playback_checkpoint_at
                    else None,
                    session.playback_channel_id,
                    UtcDateTime(session.last_activity).iso,
                    session.guild_id,
                ),
            )
            if restored and session.current_track is not None:
                await conn.execute(
                    "UPDATE queue_tracks SET stream_url = CASE WHEN is_current THEN ? END "
                    "WHERE guild_id = ?",
                    (session.current_track.stream_url, session.guild_id),
                )

    async def delete(self, guild_id: int) -> bool:
        async with self._db.transaction() as conn:
            await conn.execute(
                "DELETE FROM queue_tracks WHERE guild_id = ?",
                (guild_id,),
            )
            cursor = await conn.execute(
                "DELETE FROM guild_sessions WHERE guild_id = ?",
                (guild_id,),
            )
            deleted = cursor.rowcount > 0

        if deleted:
            logger.debug("Deleted session for guild %s", guild_id)
        return deleted

    async def exists(self, guild_id: int) -> bool:
        row = await self._db.fetch_one(
            "SELECT 1 FROM guild_sessions WHERE guild_id = ?",
            (guild_id,),
        )
        return row is not None

    async def get_all_active(self) -> list[GuildPlaybackSession]:
        guild_ids = await self.get_all_guild_ids()
        sessions = []
        for guild_id in guild_ids:
            session = await self.get(guild_id)
            if session is not None:
                sessions.append(session)
        return sessions

    async def get_all_guild_ids(self) -> list[int]:
        rows = await self._db.fetch_all("SELECT guild_id FROM guild_sessions")
        return [row["guild_id"] for row in rows]

    async def count(self) -> int:
        row = await self._db.fetch_one("SELECT COUNT(*) as count FROM guild_sessions")
        return row["count"] if row else 0

    async def cleanup_stale(
        self,
        older_than: datetime | None = None,
        *,
        max_age_hours: int | None = None,
    ) -> int:
        if older_than is None:
            if max_age_hours is None:
                raise TypeError("Either older_than or max_age_hours must be provided")
            cutoff = UtcDateTime.now().dt - timedelta(hours=max_age_hours)
            older_than = cutoff

        cursor = await self._db.execute(
            "DELETE FROM guild_sessions WHERE last_activity < ? AND state NOT IN (?, ?)",
            (older_than.isoformat(), PlaybackState.PLAYING.value, PlaybackState.PAUSED.value),
        )
        count = cursor.rowcount

        if count > 0:
            logger.info("Cleaned up %s stale sessions", count)

        return count

    async def update_activity(self, guild_id: int) -> None:
        await self._db.execute(
            "UPDATE guild_sessions SET last_activity = ? WHERE guild_id = ?",
            (UtcDateTime.now().iso, guild_id),
        )
