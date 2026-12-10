"""Abstract repository interfaces for music domain persistence."""

from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Protocol

from pydantic import BaseModel

from ..shared.enums import LeaderboardTimeRange
from ..shared.model_config import FrozenModelConfig
from ..shared.types import DiscordSnowflake, NonEmptyStr, NonNegativeInt, PositiveInt, UnitInterval
from .entities import GuildPlaybackSession, Track
from .wrappers import TrackId


class UserStats(BaseModel):
    """Per-user listening statistics for a guild."""

    model_config = FrozenModelConfig

    total_tracks: NonNegativeInt = 0
    unique_tracks: NonNegativeInt = 0
    total_listen_time: NonNegativeInt = 0
    skip_rate: UnitInterval = 0.0


class GenreTrackInfo(BaseModel):
    """Minimal track metadata used for genre classification."""

    model_config = FrozenModelConfig

    track_id: NonEmptyStr
    title: NonEmptyStr
    artist: NonEmptyStr | None = None


class TrackForClassification(BaseModel):
    """A track to be classified by the genre classifier."""

    model_config = FrozenModelConfig

    track_id: NonEmptyStr
    description: NonEmptyStr | None = None


TrackGenreMap = dict[NonEmptyStr, NonEmptyStr]
"""Mapping of track_id → genre name, as returned by the AI classifier and stored in the DB."""


class SessionWriter(Protocol):
    """Session operations sharing one write transaction."""

    async def get(self, guild_id: DiscordSnowflake) -> GuildPlaybackSession | None: ...

    async def get_or_create(self, guild_id: DiscordSnowflake) -> GuildPlaybackSession: ...

    async def save(self, session: GuildPlaybackSession) -> None: ...


class SessionRepository(ABC):
    """Abstract repository for guild playback sessions."""

    @abstractmethod
    def write(self) -> AbstractAsyncContextManager[SessionWriter]:
        """Serialize session read/modify/write operations until commit."""
        ...

    @abstractmethod
    async def delete_if_empty(self, guild_id: DiscordSnowflake) -> bool:
        """Return True if the session was absent or removed with no current or queued track."""
        ...

    @abstractmethod
    async def get(self, guild_id: DiscordSnowflake) -> GuildPlaybackSession | None:
        """Retrieve a session by guild ID."""
        ...

    @abstractmethod
    async def get_or_create(self, guild_id: DiscordSnowflake) -> GuildPlaybackSession:
        """Get an existing session or create a new one."""
        ...

    @abstractmethod
    async def save(self, session: GuildPlaybackSession) -> None:
        """Save a session."""
        ...

    @abstractmethod
    async def save_recovery_state(
        self, session: GuildPlaybackSession, *, restored: bool = False
    ) -> None:
        """Persist the playback clock without replacing queued entries or queue settings."""
        ...

    @abstractmethod
    async def delete(self, guild_id: DiscordSnowflake) -> bool:
        """Delete a session by guild ID."""
        ...

    @abstractmethod
    async def exists(self, guild_id: DiscordSnowflake) -> bool:
        """Check if a session exists for a guild."""
        ...

    @abstractmethod
    async def get_all_active(self) -> list[GuildPlaybackSession]:
        """Get all active sessions."""
        ...

    @abstractmethod
    async def cleanup_stale(self, older_than: datetime) -> NonNegativeInt:
        """Remove sessions with no activity since the given time to prevent memory leaks."""
        ...

    @abstractmethod
    async def count(self) -> NonNegativeInt:
        """Get the total number of sessions."""
        ...


class TrackHistoryRepository(ABC):
    """Abstract repository for track play history."""

    @abstractmethod
    async def record_play(
        self, guild_id: DiscordSnowflake, track: Track, played_at: datetime | None = None
    ) -> None:
        """Record that a track was played."""
        ...

    @abstractmethod
    async def get_recent(self, guild_id: DiscordSnowflake, limit: PositiveInt = 10) -> list[Track]:
        """Get recently played tracks for a guild, most recent first."""
        ...

    @abstractmethod
    async def get_play_count(self, guild_id: DiscordSnowflake, track_id: TrackId) -> NonNegativeInt:
        """Get the number of times a track has been played in a guild."""
        ...

    @abstractmethod
    async def get_most_played(
        self, guild_id: DiscordSnowflake, limit: PositiveInt = 10
    ) -> list[tuple[Track, NonNegativeInt]]:
        """Get the most played tracks for a guild, sorted by play count descending."""
        ...

    @abstractmethod
    async def clear_history(self, guild_id: DiscordSnowflake) -> NonNegativeInt:
        """Clear all history for a guild."""
        ...

    @abstractmethod
    async def mark_finished(
        self,
        guild_id: DiscordSnowflake,
        track_id: TrackId,
        skipped: bool = False,
    ) -> None:
        """Mark the most recent play of a track as finished."""
        ...

    @abstractmethod
    async def cleanup_old(self, older_than: datetime) -> NonNegativeInt:
        """Remove history entries older than the given time."""
        ...

    # === Analytics Methods ===

    @abstractmethod
    async def get_total_tracks(self, guild_id: DiscordSnowflake) -> NonNegativeInt:
        """Get total number of tracks played in a guild."""
        ...

    @abstractmethod
    async def get_unique_tracks(self, guild_id: DiscordSnowflake) -> NonNegativeInt:
        """Get number of unique tracks played in a guild."""
        ...

    @abstractmethod
    async def get_total_listen_time(self, guild_id: DiscordSnowflake) -> NonNegativeInt:
        """Get total listen time in seconds for a guild."""
        ...

    @abstractmethod
    async def get_top_requesters(
        self, guild_id: DiscordSnowflake, limit: PositiveInt = 10
    ) -> list[tuple[DiscordSnowflake, NonEmptyStr, NonNegativeInt]]:
        """Get top requesters by play count. Returns (user_id, name, count)."""
        ...

    @abstractmethod
    async def get_skip_rate(self, guild_id: DiscordSnowflake) -> UnitInterval:
        """Get the skip rate (0.0–1.0) for a guild."""
        ...

    @abstractmethod
    async def get_most_skipped(
        self, guild_id: DiscordSnowflake, limit: PositiveInt = 10
    ) -> list[tuple[NonEmptyStr, NonNegativeInt]]:
        """Get most skipped tracks. Returns (title, skip_count)."""
        ...

    @abstractmethod
    async def get_user_stats(
        self, guild_id: DiscordSnowflake, user_id: DiscordSnowflake
    ) -> UserStats:
        """Get personal stats for a user in a guild."""
        ...

    @abstractmethod
    async def get_user_top_tracks(
        self,
        guild_id: DiscordSnowflake,
        user_id: DiscordSnowflake,
        limit: PositiveInt = 10,
    ) -> list[tuple[NonEmptyStr, NonNegativeInt]]:
        """Get a user's most played tracks. Returns (title, count)."""
        ...

    @abstractmethod
    async def get_activity_by_day(
        self, guild_id: DiscordSnowflake, days: PositiveInt = 30
    ) -> list[tuple[NonEmptyStr, NonNegativeInt]]:
        """Get daily play counts. Returns (date_str, count)."""
        ...

    @abstractmethod
    async def get_activity_by_hour(
        self, guild_id: DiscordSnowflake
    ) -> list[tuple[NonNegativeInt, NonNegativeInt]]:
        """Get hourly play distribution. Returns (hour_0_23, count)."""
        ...

    @abstractmethod
    async def get_activity_by_weekday(
        self, guild_id: DiscordSnowflake
    ) -> list[tuple[NonNegativeInt, NonNegativeInt]]:
        """Get weekly play distribution. Returns (weekday_0_sun, count)."""
        ...

    @abstractmethod
    async def get_recent_by_user(
        self,
        guild_id: DiscordSnowflake,
        user_id: DiscordSnowflake,
        limit: PositiveInt = 100,
    ) -> list[Track]:
        """Get recently played tracks requested by a specific user, most recent first."""
        ...

    @abstractmethod
    async def get_user_tracks_for_genre(
        self, guild_id: DiscordSnowflake, user_id: DiscordSnowflake
    ) -> list[GenreTrackInfo]:
        """Get track metadata for genre classification."""
        ...

    @abstractmethod
    async def get_most_played_since(
        self,
        guild_id: DiscordSnowflake,
        time_range: LeaderboardTimeRange,
        limit: PositiveInt = 10,
    ) -> list[tuple[Track, NonNegativeInt]]:
        """Get most played tracks in a time range. Returns (track, play_count)."""
        ...

    @abstractmethod
    async def get_top_requesters_since(
        self,
        guild_id: DiscordSnowflake,
        time_range: LeaderboardTimeRange,
        limit: PositiveInt = 10,
    ) -> list[tuple[DiscordSnowflake, NonEmptyStr, NonNegativeInt]]:
        """Get top requesters in a time range. Returns (user_id, name, count)."""
        ...

    @abstractmethod
    async def get_most_skipped_since(
        self,
        guild_id: DiscordSnowflake,
        time_range: LeaderboardTimeRange,
        limit: PositiveInt = 10,
    ) -> list[tuple[NonEmptyStr, NonNegativeInt]]:
        """Get most skipped tracks in a time range. Returns (title, skip_count)."""
        ...
