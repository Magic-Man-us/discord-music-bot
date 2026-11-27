"""Core domain entities for the music bounded context."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, ClassVar

from pydantic import BaseModel, Field, field_validator

from ..shared.constants import LimitConstants
from ..shared.datetime_utils import UtcDateTime, utcnow
from ..shared.exceptions import (
    BusinessRuleViolationError,
    InvalidOperationError,
)
from ..shared.model_config import (
    FrozenModelConfig,
    FrozenStrictModelConfig,
    MutableStrictModelConfig,
)
from ..shared.types import (
    ChannelIdField,
    DiscordSnowflake,
    DurationSeconds,
    HttpHeaders,
    HttpUrlStr,
    NonEmptyStr,
    NonNegativeInt,
    QueuePositionInt,
    TrackTitleStr,
    UtcDatetimeField,
)
from .enums import LoopMode, PlaybackState
from .wrappers import QueuePosition, TrackId

_RESOLVE_EXCLUDE_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "requested_by_id",
        "requested_by_name",
        "requested_at",
        "is_from_recommendation",
    }
)


class PlaylistEntry(BaseModel):
    model_config = FrozenModelConfig

    title: TrackTitleStr
    url: HttpUrlStr
    duration_seconds: DurationSeconds | None = None


class PlaylistPreview(BaseModel):
    """Lightweight preview of a remote playlist: its own title + track entries."""

    model_config = FrozenModelConfig

    entries: list[PlaylistEntry]
    title: TrackTitleStr | None = None


class Track(BaseModel):
    model_config = FrozenStrictModelConfig

    id: TrackId
    title: TrackTitleStr
    webpage_url: HttpUrlStr
    stream_url: HttpUrlStr | None = None
    stream_headers: HttpHeaders | None = None
    duration_seconds: DurationSeconds | None = None
    thumbnail_url: HttpUrlStr | None = None
    artist: NonEmptyStr | None = None
    uploader: NonEmptyStr | None = None
    like_count: NonNegativeInt | None = None
    view_count: NonNegativeInt | None = None
    requested_by_id: DiscordSnowflake | None = None
    requested_by_name: NonEmptyStr | None = None
    requested_at: UtcDatetimeField | None = None
    is_from_recommendation: bool = False
    is_direct_request: bool = False

    @field_validator("id", mode="before")
    @classmethod
    def _coerce_track_id(cls, v: Any) -> TrackId:
        if isinstance(v, str):
            return TrackId(value=v)
        if isinstance(v, dict):
            return TrackId.model_validate(v)
        return v

    @field_validator("requested_at", mode="before")
    @classmethod
    def _coerce_requested_at(cls, v: Any) -> datetime | None:
        if v is None:
            return None
        if isinstance(v, str):
            return UtcDateTime.from_iso(v).dt
        return v

    @property
    def duration_formatted(self) -> str:
        if self.duration_seconds is None:
            return "Unknown"

        hours, remainder = divmod(self.duration_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)

        if hours > 0:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{minutes}:{seconds:02d}"

    @property
    def display_title(self) -> str:
        if self.duration_seconds:
            return f"{self.title} [{self.duration_formatted}]"
        return self.title

    def with_requester(
        self,
        user_id: DiscordSnowflake | None,
        user_name: NonEmptyStr,
        requested_at: datetime | None = None,
    ) -> Track:
        return self.model_copy(
            update={
                "requested_by_id": user_id,
                "requested_by_name": user_name,
                "requested_at": requested_at or utcnow(),
            }
        )

    def with_resolved(self, resolved: Track) -> Track:
        """Merge resolver data onto this track, preserving requester metadata and identity."""
        resolved_dump = resolved.model_dump(
            exclude_none=True,
            exclude=_RESOLVE_EXCLUDE_FIELDS,
        )
        return self.model_copy(update=resolved_dump)

    def was_requested_by(self, user_id: DiscordSnowflake) -> bool:
        return self.requested_by_id == user_id


@dataclass(frozen=True, slots=True)
class PlaybackRecoveryIdentity:
    track_id: TrackId | None
    requested_at: UtcDatetimeField | None
    state: PlaybackState
    started_at: UtcDatetimeField | None
    paused_at: UtcDatetimeField | None
    channel_id: ChannelIdField | None


class GuildPlaybackSession(BaseModel):
    model_config = MutableStrictModelConfig

    MAX_QUEUE_SIZE: ClassVar[int] = LimitConstants.MAX_QUEUE_SIZE

    guild_id: DiscordSnowflake
    queue: list[Track] = Field(default_factory=list)
    current_track: Track | None = None
    state: PlaybackState = PlaybackState.IDLE
    loop_mode: LoopMode = LoopMode.OFF
    created_at: UtcDatetimeField = Field(default_factory=utcnow)
    last_activity: UtcDatetimeField = Field(default_factory=utcnow)
    playback_started_at: UtcDatetimeField | None = None
    playback_paused_at: UtcDatetimeField | None = None
    playback_checkpoint_at: UtcDatetimeField | None = None
    playback_channel_id: ChannelIdField | None = None

    @property
    def recovery_identity(self) -> PlaybackRecoveryIdentity:
        track = self.current_track
        return PlaybackRecoveryIdentity(
            track.id if track else None,
            track.requested_at if track else None,
            self.state,
            self.playback_started_at,
            self.playback_paused_at,
            self.playback_channel_id,
        )

    @property
    def elapsed_seconds(self) -> int:
        """Current media position, frozen while the voice player is paused."""
        if self.playback_started_at is None or not self.state.is_active:
            return 0
        end = self.playback_paused_at or self.playback_checkpoint_at or utcnow()
        return max(0, int((end - self.playback_started_at).total_seconds()))

    def set_playback_position(self, seconds: DurationSeconds) -> None:
        now = utcnow()
        self.playback_checkpoint_at = None
        self.playback_started_at = now - timedelta(seconds=seconds)
        self.playback_paused_at = now if self.is_paused else None

    @property
    def queue_length(self) -> int:
        return len(self.queue)

    @property
    def is_playing(self) -> bool:
        return self.state == PlaybackState.PLAYING

    @property
    def is_paused(self) -> bool:
        return self.state == PlaybackState.PAUSED

    @property
    def is_idle(self) -> bool:
        return self.state == PlaybackState.IDLE

    @property
    def has_tracks(self) -> bool:
        return self.current_track is not None or bool(self.queue)

    @property
    def can_add_to_queue(self) -> bool:
        return self.queue_length < self.MAX_QUEUE_SIZE

    def touch(self) -> None:
        self.last_activity = utcnow()

    def is_duplicate(self, track: Track) -> bool:
        if self.current_track and self.current_track.id == track.id:
            return True
        return any(t.id == track.id for t in self.queue)

    def _assert_can_enqueue(self, track: Track) -> None:
        if self.is_duplicate(track):
            raise BusinessRuleViolationError(
                rule="NO_DUPLICATES",
                message=f'"{track.title}" is already in the queue or currently playing',
            )
        if not self.can_add_to_queue:
            raise BusinessRuleViolationError(
                rule="MAX_QUEUE_SIZE", message=f"Queue is full (max {self.MAX_QUEUE_SIZE} tracks)"
            )

    def enqueue(self, track: Track) -> QueuePosition:
        self._assert_can_enqueue(track)
        position = QueuePosition(value=len(self.queue))
        self.queue.append(track)
        self.touch()
        return position

    def enqueue_next(self, track: Track) -> QueuePosition:
        self._assert_can_enqueue(track)
        self.queue.insert(0, track)
        self.touch()
        return QueuePosition(value=0)

    def dequeue(self) -> Track | None:
        if not self.queue:
            return None

        track = self.queue.pop(0)
        self.touch()
        return track

    def peek(self) -> Track | None:
        return self.queue[0] if self.queue else None

    def remove_at(self, position: QueuePositionInt) -> Track | None:
        if 0 <= position < len(self.queue):
            track = self.queue.pop(position)
            self.touch()
            return track
        return None

    def clear_queue(self) -> int:
        count = len(self.queue)
        self.queue.clear()
        self.touch()
        return count

    def clear_recommendations(self) -> int:
        original_count = len(self.queue)
        self.queue = [track for track in self.queue if not track.is_from_recommendation]
        removed_count = original_count - len(self.queue)
        if removed_count > 0:
            self.touch()
        return removed_count

    def set_current_track(self, track: Track | None) -> None:
        self.current_track = track
        self.touch()

    def transition_to(self, new_state: PlaybackState) -> None:
        if not self.state.can_transition_to(new_state):
            raise InvalidOperationError(
                operation=f"transition to {new_state.value}",
                current_state=self.state.value,
                message=f"Cannot transition from {self.state.value} to {new_state.value}",
            )

        now = utcnow()
        self.playback_checkpoint_at = None
        if new_state == PlaybackState.PAUSED:
            self.playback_paused_at = now
        elif new_state == PlaybackState.PLAYING:
            if self.playback_paused_at is not None and self.playback_started_at is not None:
                self.playback_started_at += now - self.playback_paused_at
            else:
                self.playback_started_at = now
            self.playback_paused_at = None
        else:
            self.playback_started_at = self.playback_paused_at = None
            self.playback_channel_id = None
        self.state = new_state
        self.touch()

    def start_playback(self, track: Track) -> None:
        self.current_track = track
        if self.state.can_transition_to(PlaybackState.PLAYING):
            self.transition_to(PlaybackState.PLAYING)
        self.touch()

    def pause(self) -> None:
        self.transition_to(PlaybackState.PAUSED)

    def resume(self) -> None:
        self.transition_to(PlaybackState.PLAYING)

    def stop(self) -> None:
        self.transition_to(PlaybackState.STOPPED)
        self.current_track = None

    def reset(self) -> None:
        self.state = PlaybackState.IDLE
        self.playback_started_at = self.playback_paused_at = None
        self.playback_checkpoint_at = self.playback_channel_id = None
        self.current_track = None
        self.queue.clear()
        self.touch()

    def advance_to_next_track(self) -> Track | None:
        """Handles loop modes: TRACK re-plays current, QUEUE appends current to end."""
        if self.loop_mode == LoopMode.TRACK and self.current_track:
            return self.current_track

        if self.loop_mode == LoopMode.QUEUE and self.current_track:
            self.queue.append(self.current_track)

        next_track = self.dequeue()
        self.current_track = next_track

        if next_track is None and self.state != PlaybackState.IDLE:
            self.transition_to(PlaybackState.IDLE)

        return next_track

    def toggle_loop(self) -> LoopMode:
        self.loop_mode = self.loop_mode.next_mode()
        self.touch()
        return self.loop_mode

    def shuffle(self) -> None:
        import random

        random.shuffle(self.queue)
        self.touch()

    def move_track(self, from_pos: QueuePositionInt, to_pos: QueuePositionInt) -> bool:
        if not (0 <= from_pos < len(self.queue) and 0 <= to_pos < len(self.queue)):
            return False

        track = self.queue.pop(from_pos)
        self.queue.insert(to_pos, track)
        self.touch()
        return True
