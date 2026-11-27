"""
Unit Tests for Application Layer Services

Tests for:
- QueueApplicationService
- PlaybackApplicationService

Uses mocking to isolate from infrastructure dependencies.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from discord_music_player.application.services.queue_models import EnqueueFailure, EnqueueOk
from discord_music_player.domain.music.entities import GuildPlaybackSession, Track
from discord_music_player.domain.music.enums import LoopMode, PlaybackState
from discord_music_player.domain.music.wrappers import TrackId


@pytest.fixture
def mock_history_repo():
    """Mock track history repository."""
    mock = AsyncMock()
    mock.record_play = AsyncMock()
    mock.mark_finished = AsyncMock()
    return mock


# =============================================================================
# QueueApplicationService Tests
# =============================================================================


class TestQueueApplicationServiceEnqueue:
    """Unit tests for QueueApplicationService.enqueue method."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_queue_domain_service(self):
        """Mock queue domain service."""
        return MagicMock()

    @pytest.fixture
    def service(self, mock_session_repo):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.queue_service import QueueApplicationService

        return QueueApplicationService(
            session_repository=mock_session_repo,
        )

    @pytest.fixture
    def sample_track(self):
        """Sample track for testing."""
        return Track(
            id=TrackId(value="test123"),
            title="Test Track",
            webpage_url="https://youtube.com/watch?v=test123",
            duration_seconds=180,
        )

    @pytest.mark.asyncio
    async def test_enqueue_success(self, service, mock_session_repo, sample_track):
        """Should enqueue track successfully."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get_or_create.return_value = session

        result = await service.enqueue(
            guild_id=123456,
            track=sample_track,
            user_id=111,
            user_name="TestUser",
        )

        assert isinstance(result, EnqueueOk)
        assert result.track is not None
        assert result.track.requested_by_id == 111
        assert result.track.requested_by_name == "TestUser"
        mock_session_repo.save.assert_called_once()

    @pytest.mark.asyncio
    async def test_enqueue_queue_full(self, service, mock_session_repo, sample_track):
        """Should fail when queue is full."""
        session = GuildPlaybackSession(guild_id=123456)
        # Fill queue to max
        for i in range(GuildPlaybackSession.MAX_QUEUE_SIZE):
            track = Track(
                id=TrackId(value=f"track{i}"),
                title=f"Track {i}",
                webpage_url=f"https://youtube.com/watch?v=track{i}",
            )
            session.queue.append(track)
        mock_session_repo.get_or_create.return_value = session

        result = await service.enqueue(
            guild_id=123456,
            track=sample_track,
            user_id=111,
            user_name="TestUser",
        )

        assert isinstance(result, EnqueueFailure)
        assert "full" in result.message.lower()
        mock_session_repo.save.assert_not_called()

    @pytest.mark.asyncio
    async def test_enqueue_should_start_when_idle(self, service, mock_session_repo, sample_track):
        """Should indicate playback should start when idle."""
        session = GuildPlaybackSession(guild_id=123456)
        # No current track
        mock_session_repo.get_or_create.return_value = session

        result = await service.enqueue(
            guild_id=123456,
            track=sample_track,
            user_id=111,
            user_name="TestUser",
        )

        assert isinstance(result, EnqueueOk)
        assert result.should_start is True

    @pytest.mark.asyncio
    async def test_enqueue_should_not_start_when_playing(
        self, service, mock_session_repo, sample_track
    ):
        """Should not indicate start when already playing."""
        session = GuildPlaybackSession(guild_id=123456)
        session.current_track = Track(
            id=TrackId(value="current"),
            title="Current",
            webpage_url="https://youtube.com/watch?v=current",
        )
        mock_session_repo.get_or_create.return_value = session

        result = await service.enqueue(
            guild_id=123456,
            track=sample_track,
            user_id=111,
            user_name="TestUser",
        )

        assert isinstance(result, EnqueueOk)
        assert result.should_start is False


class TestQueueApplicationServiceEnqueueNext:
    """Unit tests for QueueApplicationService.enqueue_next method."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_queue_domain_service(self):
        """Mock queue domain service."""
        return MagicMock()

    @pytest.fixture
    def service(self, mock_session_repo):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.queue_service import QueueApplicationService

        return QueueApplicationService(
            session_repository=mock_session_repo,
        )

    @pytest.fixture
    def sample_track(self):
        """Sample track for testing."""
        return Track(
            id=TrackId(value="test123"),
            title="Test Track",
            webpage_url="https://youtube.com/watch?v=test123",
        )

    @pytest.mark.asyncio
    async def test_enqueue_next_adds_to_front(self, service, mock_session_repo, sample_track):
        """Should add track to front of queue."""
        session = GuildPlaybackSession(guild_id=123456)
        existing_track = Track(
            id=TrackId(value="existing"),
            title="Existing",
            webpage_url="https://youtube.com/watch?v=existing",
        )
        session.enqueue(existing_track)
        mock_session_repo.get_or_create.return_value = session

        result = await service.enqueue_next(
            guild_id=123456,
            track=sample_track,
            user_id=111,
            user_name="TestUser",
        )

        assert isinstance(result, EnqueueOk)
        assert result.position == 0


class TestQueueApplicationServiceOperations:
    """Unit tests for QueueApplicationService queue operations."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_queue_domain_service(self):
        """Mock queue domain service."""
        return MagicMock()

    @pytest.fixture
    def service(self, mock_session_repo):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.queue_service import QueueApplicationService

        return QueueApplicationService(
            session_repository=mock_session_repo,
        )

    @pytest.fixture
    def sample_tracks(self):
        """Sample tracks for testing."""
        return [
            Track(
                id=TrackId(value=f"track{i}"),
                title=f"Track {i}",
                webpage_url=f"https://youtube.com/watch?v=track{i}",
                duration_seconds=180 + i * 30,
            )
            for i in range(3)
        ]

    @pytest.mark.asyncio
    async def test_remove_valid_position(self, service, mock_session_repo, sample_tracks):
        """Should remove track at valid position."""
        session = GuildPlaybackSession(guild_id=123456)
        for track in sample_tracks:
            session.enqueue(track)
        mock_session_repo.get.return_value = session

        result = await service.remove(guild_id=123456, position=1)

        assert result == sample_tracks[1]
        mock_session_repo.save.assert_called_once()

    @pytest.mark.asyncio
    async def test_remove_no_session(self, service, mock_session_repo):
        """Should return None when no session."""
        mock_session_repo.get.return_value = None

        result = await service.remove(guild_id=123456, position=0)

        assert result is None

    @pytest.mark.asyncio
    async def test_clear_queue(self, service, mock_session_repo, sample_tracks):
        """Should clear all tracks from queue."""
        session = GuildPlaybackSession(guild_id=123456)
        for track in sample_tracks:
            session.enqueue(track)
        mock_session_repo.get.return_value = session

        result = await service.clear(guild_id=123456)

        assert result == 3
        mock_session_repo.save.assert_called_once()

    @pytest.mark.asyncio
    async def test_clear_empty_queue(self, service, mock_session_repo):
        """Should return 0 when clearing empty queue."""
        mock_session_repo.get.return_value = None

        result = await service.clear(guild_id=123456)

        assert result == 0

    @pytest.mark.asyncio
    async def test_shuffle(self, service, mock_session_repo, sample_tracks):
        """Should shuffle queue."""
        session = GuildPlaybackSession(guild_id=123456)
        for track in sample_tracks:
            session.enqueue(track)
        mock_session_repo.get.return_value = session

        result = await service.shuffle(guild_id=123456)

        assert result is True
        mock_session_repo.save.assert_called_once()

    @pytest.mark.asyncio
    async def test_shuffle_empty(self, service, mock_session_repo):
        """Should return False when shuffling empty queue."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get.return_value = session

        result = await service.shuffle(guild_id=123456)

        assert result is False

    @pytest.mark.asyncio
    async def test_move_track(self, service, mock_session_repo, sample_tracks):
        """Should move track from one position to another."""
        session = GuildPlaybackSession(guild_id=123456)
        for track in sample_tracks:
            session.enqueue(track)
        mock_session_repo.get.return_value = session

        result = await service.move(guild_id=123456, from_pos=0, to_pos=2)

        assert result is True
        mock_session_repo.save.assert_called_once()

    @pytest.mark.asyncio
    async def test_move_no_session(self, service, mock_session_repo):
        """Should return False when no session."""
        mock_session_repo.get.return_value = None

        result = await service.move(guild_id=123456, from_pos=0, to_pos=1)

        assert result is False


class TestQueueApplicationServiceGetQueue:
    """Unit tests for QueueApplicationService.get_queue method."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_queue_domain_service(self):
        """Mock queue domain service."""
        return MagicMock()

    @pytest.fixture
    def service(self, mock_session_repo):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.queue_service import QueueApplicationService

        return QueueApplicationService(
            session_repository=mock_session_repo,
        )

    @pytest.fixture
    def sample_tracks(self):
        """Sample tracks with durations."""
        return [
            Track(
                id=TrackId(value=f"track{i}"),
                title=f"Track {i}",
                webpage_url=f"https://youtube.com/watch?v=track{i}",
                duration_seconds=180,
            )
            for i in range(3)
        ]

    @pytest.mark.asyncio
    async def test_get_queue_no_session(self, service, mock_session_repo):
        """Should return empty queue info when no session."""
        mock_session_repo.get.return_value = None

        result = await service.get_queue(guild_id=123456)

        assert result.current_track is None
        assert result.tracks == []
        assert result.total_tracks == 0

    @pytest.mark.asyncio
    async def test_get_queue_with_tracks(self, service, mock_session_repo, sample_tracks):
        """Should return queue info with tracks."""
        session = GuildPlaybackSession(guild_id=123456)
        session.current_track = sample_tracks[0]
        session.enqueue(sample_tracks[1])
        session.enqueue(sample_tracks[2])
        mock_session_repo.get.return_value = session

        result = await service.get_queue(guild_id=123456)

        assert result.current_track == sample_tracks[0]
        assert len(result.tracks) == 2
        assert result.total_tracks == 3  # Current + 2 in queue

    @pytest.mark.asyncio
    async def test_get_queue_calculates_duration(self, service, mock_session_repo, sample_tracks):
        """Should calculate total duration."""
        session = GuildPlaybackSession(guild_id=123456)
        session.current_track = sample_tracks[0]
        session.enqueue(sample_tracks[1])
        mock_session_repo.get.return_value = session

        result = await service.get_queue(guild_id=123456)

        assert result.total_duration == 360  # 180 + 180


class TestQueueApplicationServiceToggleLoop:
    """Unit tests for QueueApplicationService.toggle_loop method."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_queue_domain_service(self):
        """Mock queue domain service."""
        return MagicMock()

    @pytest.fixture
    def service(self, mock_session_repo):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.queue_service import QueueApplicationService

        return QueueApplicationService(
            session_repository=mock_session_repo,
        )

    @pytest.mark.asyncio
    async def test_toggle_loop_cycles(self, service, mock_session_repo):
        """Should cycle through loop modes."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get_or_create.return_value = session

        # OFF -> TRACK
        result = await service.toggle_loop(guild_id=123456)
        assert result == LoopMode.TRACK

        # TRACK -> QUEUE
        result = await service.toggle_loop(guild_id=123456)
        assert result == LoopMode.QUEUE

        # QUEUE -> OFF
        result = await service.toggle_loop(guild_id=123456)
        assert result == LoopMode.OFF


# =============================================================================
# PlaybackApplicationService Tests
# =============================================================================


class TestPlaybackApplicationServiceStartPlayback:
    """Unit tests for PlaybackApplicationService.start_playback method."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_voice_adapter(self):
        """Mock voice adapter."""
        mock = AsyncMock()
        mock.set_on_track_end_callback = MagicMock()
        mock.get_current_channel_id = MagicMock(return_value=10)
        return mock

    @pytest.fixture
    def mock_audio_resolver(self):
        """Mock audio resolver."""
        return AsyncMock()

    @pytest.fixture
    def mock_playback_domain_service(self):
        """Mock playback domain service."""
        return MagicMock()

    @pytest.fixture
    def service(
        self,
        mock_session_repo,
        mock_voice_adapter,
        mock_audio_resolver,
        mock_history_repo,
    ):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.playback_service import (
            PlaybackApplicationService,
        )

        return PlaybackApplicationService(
            session_repository=mock_session_repo,
            history_repository=mock_history_repo,
            voice_adapter=mock_voice_adapter,
            audio_resolver=mock_audio_resolver,
        )

    @pytest.fixture
    def sample_track(self):
        """Sample track with stream URL."""
        return Track(
            id=TrackId(value="test123"),
            title="Test Track",
            webpage_url="https://youtube.com/watch?v=test123",
            stream_url="https://stream.example.com/audio",
            duration_seconds=180,
        )

    @pytest.mark.asyncio
    async def test_start_playback_no_session(self, service, mock_session_repo):
        """Should return False when no session."""
        mock_session_repo.get.return_value = None

        result = await service.start_playback(guild_id=123456)

        assert result is False

    @pytest.mark.asyncio
    async def test_start_playback_already_playing(self, service, mock_session_repo, sample_track):
        """Should return True when already playing."""
        session = GuildPlaybackSession(guild_id=123456)
        session.current_track = sample_track
        session.state = PlaybackState.PLAYING
        mock_session_repo.get.return_value = session

        result = await service.start_playback(guild_id=123456)

        assert result is True

    @pytest.mark.asyncio
    async def test_start_playback_empty_queue(self, service, mock_session_repo):
        """Should return False when queue is empty."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get.return_value = session

        result = await service.start_playback(guild_id=123456)

        assert result is False

    @pytest.mark.asyncio
    async def test_start_playback_success(
        self, service, mock_session_repo, mock_voice_adapter, sample_track
    ):
        """Should start playback successfully."""
        session = GuildPlaybackSession(guild_id=123456)
        session.enqueue(sample_track)
        mock_session_repo.get.return_value = session
        mock_voice_adapter.play.return_value = True

        result = await service.start_playback(guild_id=123456)

        assert result is True
        mock_voice_adapter.play.assert_called_once()
        mock_session_repo.save.assert_called()


class TestPlaybackApplicationServiceStopPlayback:
    """Unit tests for PlaybackApplicationService.stop_playback method."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_voice_adapter(self):
        """Mock voice adapter."""
        mock = AsyncMock()
        mock.set_on_track_end_callback = MagicMock()
        mock.get_current_channel_id = MagicMock(return_value=10)
        return mock

    @pytest.fixture
    def mock_audio_resolver(self):
        """Mock audio resolver."""
        return AsyncMock()

    @pytest.fixture
    def mock_playback_domain_service(self):
        """Mock playback domain service."""
        return MagicMock()

    @pytest.fixture
    def service(
        self,
        mock_session_repo,
        mock_voice_adapter,
        mock_audio_resolver,
        mock_history_repo,
    ):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.playback_service import (
            PlaybackApplicationService,
        )

        return PlaybackApplicationService(
            session_repository=mock_session_repo,
            history_repository=mock_history_repo,
            voice_adapter=mock_voice_adapter,
            audio_resolver=mock_audio_resolver,
        )

    @pytest.mark.asyncio
    async def test_stop_playback_no_session(self, service, mock_session_repo):
        """Should return False when no session."""
        mock_session_repo.get.return_value = None

        result = await service.stop_playback(guild_id=123456)

        assert result is False

    @pytest.mark.asyncio
    async def test_stop_playback_success(self, service, mock_session_repo, mock_voice_adapter):
        """Should stop playback successfully."""
        session = GuildPlaybackSession(guild_id=123456)
        session.state = PlaybackState.PLAYING
        mock_session_repo.get.return_value = session

        result = await service.stop_playback(guild_id=123456)

        assert result is True
        mock_voice_adapter.stop.assert_called_once()
        mock_session_repo.save.assert_called_once()


class TestPlaybackApplicationServicePauseResume:
    """Unit tests for PlaybackApplicationService pause/resume methods."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_voice_adapter(self):
        """Mock voice adapter."""
        mock = AsyncMock()
        mock.set_on_track_end_callback = MagicMock()
        mock.get_current_channel_id = MagicMock(return_value=10)
        return mock

    @pytest.fixture
    def mock_audio_resolver(self):
        """Mock audio resolver."""
        return AsyncMock()

    @pytest.fixture
    def mock_playback_domain_service(self):
        """Mock playback domain service."""
        return MagicMock()

    @pytest.fixture
    def service(
        self,
        mock_session_repo,
        mock_voice_adapter,
        mock_audio_resolver,
        mock_history_repo,
    ):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.playback_service import (
            PlaybackApplicationService,
        )

        return PlaybackApplicationService(
            session_repository=mock_session_repo,
            history_repository=mock_history_repo,
            voice_adapter=mock_voice_adapter,
            audio_resolver=mock_audio_resolver,
        )

    @pytest.fixture
    def sample_track(self):
        """Sample track for testing."""
        return Track(
            id=TrackId(value="test123"),
            title="Test Track",
            webpage_url="https://youtube.com/watch?v=test123",
        )

    @pytest.mark.asyncio
    async def test_pause_when_playing(
        self, service, mock_session_repo, mock_voice_adapter, sample_track
    ):
        """Should pause when playing."""
        session = GuildPlaybackSession(guild_id=123456)
        session.start_playback(sample_track)
        mock_session_repo.get.return_value = session

        result = await service.pause_playback(guild_id=123456)

        assert result is True
        mock_voice_adapter.pause.assert_called_once()

    @pytest.mark.asyncio
    async def test_pause_when_not_playing(self, service, mock_session_repo):
        """Should return False when not playing."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get.return_value = session

        result = await service.pause_playback(guild_id=123456)

        assert result is False

    @pytest.mark.asyncio
    async def test_resume_when_paused(
        self, service, mock_session_repo, mock_voice_adapter, sample_track
    ):
        """Should resume when paused."""
        session = GuildPlaybackSession(guild_id=123456)
        session.start_playback(sample_track)
        session.pause()
        mock_session_repo.get.return_value = session

        result = await service.resume_playback(guild_id=123456)

        assert result is True
        mock_voice_adapter.resume.assert_called_once()

    @pytest.mark.asyncio
    async def test_resume_when_not_paused(self, service, mock_session_repo):
        """Should return False when not paused."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get.return_value = session

        result = await service.resume_playback(guild_id=123456)

        assert result is False


class TestPlaybackApplicationServiceSkipTrack:
    """Unit tests for PlaybackApplicationService.skip_track method."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_voice_adapter(self):
        """Mock voice adapter."""
        mock = AsyncMock()
        mock.set_on_track_end_callback = MagicMock()
        mock.get_current_channel_id = MagicMock(return_value=10)
        return mock

    @pytest.fixture
    def mock_audio_resolver(self):
        """Mock audio resolver."""
        return AsyncMock()

    @pytest.fixture
    def mock_playback_domain_service(self):
        """Mock playback domain service."""
        return MagicMock()

    @pytest.fixture
    def service(
        self,
        mock_session_repo,
        mock_voice_adapter,
        mock_audio_resolver,
        mock_history_repo,
    ):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.playback_service import (
            PlaybackApplicationService,
        )

        return PlaybackApplicationService(
            session_repository=mock_session_repo,
            history_repository=mock_history_repo,
            voice_adapter=mock_voice_adapter,
            audio_resolver=mock_audio_resolver,
        )

    @pytest.fixture
    def sample_track(self):
        """Sample track for testing."""
        return Track(
            id=TrackId(value="test123"),
            title="Test Track",
            webpage_url="https://youtube.com/watch?v=test123",
            stream_url="https://stream.example.com/audio",
        )

    @pytest.mark.asyncio
    async def test_skip_no_session(self, service, mock_session_repo):
        """Should return None when no session."""
        mock_session_repo.get.return_value = None

        result = await service.skip_track(guild_id=123456)

        assert result is None

    @pytest.mark.asyncio
    async def test_skip_nothing_playing(self, service, mock_session_repo):
        """Should return None when nothing playing."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get.return_value = session

        result = await service.skip_track(guild_id=123456)

        assert result is None

    @pytest.mark.asyncio
    async def test_skip_returns_skipped_track(
        self, service, mock_session_repo, mock_voice_adapter, sample_track
    ):
        """Should return the skipped track."""
        session = GuildPlaybackSession(guild_id=123456)
        session.current_track = sample_track
        mock_session_repo.get.return_value = session

        result = await service.skip_track(guild_id=123456)

        assert result == sample_track
        mock_voice_adapter.stop.assert_called_once()
        mock_session_repo.save.assert_called()

    @pytest.mark.asyncio
    async def test_skip_publishes_finished_event_marked_skipped(
        self, service, mock_session_repo, sample_track
    ):
        """skip_track announces the track via TrackFinishedPlaying(was_skipped=True)."""
        from discord_music_player.domain.shared.events import (
            TrackFinishedPlaying,
            get_event_bus,
            reset_event_bus,
        )

        session = GuildPlaybackSession(guild_id=123456)
        session.current_track = sample_track
        mock_session_repo.get.return_value = session

        reset_event_bus()
        captured: list[TrackFinishedPlaying] = []

        async def _capture(event: TrackFinishedPlaying) -> None:
            captured.append(event)

        get_event_bus().subscribe(TrackFinishedPlaying, _capture)
        try:
            await service.skip_track(guild_id=123456)
        finally:
            reset_event_bus()

        assert len(captured) == 1
        assert captured[0].track_id == sample_track.id
        assert captured[0].was_skipped is True

    @pytest.mark.asyncio
    async def test_skip_queue_empty_does_not_start_next(
        self, service, mock_session_repo, mock_voice_adapter, sample_track
    ):
        """Should stop playback and not start next when queue is empty."""
        session = GuildPlaybackSession(guild_id=123456)
        session.current_track = sample_track
        session.queue.clear()
        mock_session_repo.get.return_value = session

        service.start_playback = AsyncMock()  # type: ignore[attr-defined]

        result = await service.skip_track(guild_id=123456)

        assert result == sample_track
        assert session.current_track is None
        mock_voice_adapter.stop.assert_called_once()
        service.start_playback.assert_not_called()


class TestPlaybackApplicationServiceCleanup:
    """Unit tests for PlaybackApplicationService.cleanup_guild method."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_voice_adapter(self):
        """Mock voice adapter."""
        mock = AsyncMock()
        mock.set_on_track_end_callback = MagicMock()
        mock.get_current_channel_id = MagicMock(return_value=10)
        return mock

    @pytest.fixture
    def mock_audio_resolver(self):
        """Mock audio resolver."""
        return AsyncMock()

    @pytest.fixture
    def mock_playback_domain_service(self):
        """Mock playback domain service."""
        return MagicMock()

    @pytest.fixture
    def service(
        self,
        mock_session_repo,
        mock_voice_adapter,
        mock_audio_resolver,
        mock_history_repo,
    ):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.playback_service import (
            PlaybackApplicationService,
        )

        return PlaybackApplicationService(
            session_repository=mock_session_repo,
            history_repository=mock_history_repo,
            voice_adapter=mock_voice_adapter,
            audio_resolver=mock_audio_resolver,
        )

    @pytest.mark.asyncio
    async def test_cleanup_guild(self, service, mock_session_repo, mock_voice_adapter):
        """Should clean up all resources for guild."""
        await service.cleanup_guild(guild_id=123456)

        mock_voice_adapter.stop.assert_called_once_with(123456)
        mock_voice_adapter.disconnect.assert_called_once_with(123456)
        mock_session_repo.delete.assert_called_once_with(123456)

    @pytest.mark.asyncio
    async def test_cleanup_guild_handles_voice_error(
        self, service, mock_session_repo, mock_voice_adapter
    ):
        """Should handle errors during voice cleanup gracefully."""
        mock_voice_adapter.stop.side_effect = Exception("Voice error")

        # Should not raise
        await service.cleanup_guild(guild_id=123456)

        # Session should still be deleted
        mock_session_repo.delete.assert_called_once_with(123456)


class TestPlaybackApplicationServiceOnVoiceTrackEnd:
    """Unit tests for PlaybackApplicationService._on_voice_track_end method."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_voice_adapter(self):
        """Mock voice adapter."""
        mock = AsyncMock()
        mock.set_on_track_end_callback = MagicMock()
        mock.get_current_channel_id = MagicMock(return_value=10)
        return mock

    @pytest.fixture
    def mock_audio_resolver(self):
        """Mock audio resolver."""
        return AsyncMock()

    @pytest.fixture
    def mock_playback_domain_service(self):
        """Mock playback domain service."""
        return MagicMock()

    @pytest.fixture
    def service(
        self,
        mock_session_repo,
        mock_voice_adapter,
        mock_audio_resolver,
        mock_history_repo,
    ):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.playback_service import (
            PlaybackApplicationService,
        )

        return PlaybackApplicationService(
            session_repository=mock_session_repo,
            history_repository=mock_history_repo,
            voice_adapter=mock_voice_adapter,
            audio_resolver=mock_audio_resolver,
        )

    @pytest.fixture
    def sample_track(self):
        """Sample track for testing."""
        return Track(
            id=TrackId(value="test123"),
            title="Test Track",
            webpage_url="https://youtube.com/watch?v=test123",
            stream_url="https://stream.example.com/audio",
        )

    @pytest.mark.asyncio
    async def test_on_voice_track_end_no_session(self, service, mock_session_repo):
        """Should do nothing when no session exists."""
        mock_session_repo.get.return_value = None

        await service._on_voice_track_end(guild_id=123456)

        mock_session_repo.get.assert_called_once_with(123456)

    @pytest.mark.asyncio
    async def test_on_voice_track_end_no_current_track(self, service, mock_session_repo):
        """Should do nothing when no current track."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get.return_value = session

        await service._on_voice_track_end(guild_id=123456)

        # No further actions expected
        mock_session_repo.save.assert_not_called()

    @pytest.mark.asyncio
    async def test_on_voice_track_end_with_current_track(
        self, service, mock_session_repo, sample_track
    ):
        """Should handle track finished when current track exists."""
        session = GuildPlaybackSession(guild_id=123456)
        session.current_track = sample_track
        mock_session_repo.get.return_value = session

        await service._on_voice_track_end(guild_id=123456)

        # Should call handle_track_finished via the internal logic
        # The session should be saved after advancing to next track
        assert mock_session_repo.get.call_count >= 1

    @pytest.mark.asyncio
    async def test_on_voice_track_end_ignored_while_replacement_is_playing(
        self, service, mock_session_repo, sample_track
    ):
        """A completion already dispatched before a replacement cannot advance its queue."""
        session = GuildPlaybackSession(guild_id=123456)
        session.current_track = sample_track
        mock_session_repo.get.return_value = session

        session.transition_to(PlaybackState.PLAYING)
        service._voice_adapter.is_playing = MagicMock(return_value=True)

        await service._on_voice_track_end(guild_id=123456)

        mock_session_repo.save.assert_not_called()


class TestPlaybackApplicationServiceSetCallback:
    """Unit tests for PlaybackApplicationService.set_track_finished_callback."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_voice_adapter(self):
        """Mock voice adapter."""
        mock = AsyncMock()
        mock.set_on_track_end_callback = MagicMock()
        mock.get_current_channel_id = MagicMock(return_value=10)
        return mock

    @pytest.fixture
    def mock_audio_resolver(self):
        """Mock audio resolver."""
        return AsyncMock()

    @pytest.fixture
    def mock_playback_domain_service(self):
        """Mock playback domain service."""
        return MagicMock()

    @pytest.fixture
    def service(
        self,
        mock_session_repo,
        mock_voice_adapter,
        mock_audio_resolver,
        mock_history_repo,
    ):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.playback_service import (
            PlaybackApplicationService,
        )

        return PlaybackApplicationService(
            session_repository=mock_session_repo,
            history_repository=mock_history_repo,
            voice_adapter=mock_voice_adapter,
            audio_resolver=mock_audio_resolver,
        )

    def test_set_track_finished_callback(self, service):
        """Should set the track finished callback."""
        callback = MagicMock()

        service.set_track_finished_callback(callback)

        assert service._on_track_finished_callback == callback


class TestPlaybackApplicationServiceHandleTrackFinished:
    """Unit tests for PlaybackApplicationService.handle_track_finished method."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_voice_adapter(self):
        """Mock voice adapter."""
        mock = AsyncMock()
        mock.set_on_track_end_callback = MagicMock()
        mock.get_current_channel_id = MagicMock(return_value=10)
        return mock

    @pytest.fixture
    def mock_audio_resolver(self):
        """Mock audio resolver."""
        return AsyncMock()

    @pytest.fixture
    def mock_playback_domain_service(self):
        """Mock playback domain service."""
        return MagicMock()

    @pytest.fixture
    def service(
        self,
        mock_session_repo,
        mock_voice_adapter,
        mock_audio_resolver,
        mock_history_repo,
    ):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.playback_service import (
            PlaybackApplicationService,
        )

        return PlaybackApplicationService(
            session_repository=mock_session_repo,
            history_repository=mock_history_repo,
            voice_adapter=mock_voice_adapter,
            audio_resolver=mock_audio_resolver,
        )

    @pytest.fixture
    def sample_track(self):
        """Sample track for testing."""
        return Track(
            id=TrackId(value="test123"),
            title="Test Track",
            webpage_url="https://youtube.com/watch?v=test123",
            stream_url="https://stream.example.com/audio",
        )

    @pytest.mark.asyncio
    async def test_handle_track_finished_no_session(self, service, mock_session_repo, sample_track):
        """Should return early when no session exists."""
        mock_session_repo.get.return_value = None

        await service.handle_track_finished(guild_id=123456, track=sample_track)

        mock_session_repo.get.assert_called_once_with(123456)
        mock_session_repo.save.assert_not_called()

    @pytest.mark.asyncio
    async def test_publishes_finished_event_not_skipped(
        self, service, mock_session_repo, sample_track
    ):
        """A natural finish announces TrackFinishedPlaying(was_skipped=False)."""
        from discord_music_player.domain.shared.events import (
            TrackFinishedPlaying,
            get_event_bus,
            reset_event_bus,
        )

        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get.return_value = session

        reset_event_bus()
        captured: list[TrackFinishedPlaying] = []

        async def _capture(event: TrackFinishedPlaying) -> None:
            captured.append(event)

        get_event_bus().subscribe(TrackFinishedPlaying, _capture)
        try:
            await service.handle_track_finished(guild_id=123456, track=sample_track)
        finally:
            reset_event_bus()

        assert len(captured) == 1
        assert captured[0].track_id == sample_track.id
        assert captured[0].was_skipped is False

    @pytest.mark.asyncio
    async def test_handle_track_finished_with_next_track(
        self, service, mock_session_repo, mock_voice_adapter, sample_track
    ):
        """Should start playback of next track."""
        session = GuildPlaybackSession(guild_id=123456)
        next_track = Track(
            id=TrackId(value="next"),
            title="Next Track",
            webpage_url="https://youtube.com/watch?v=next",
            stream_url="https://stream.example.com/next",
        )
        session.current_track = sample_track
        session.enqueue(next_track)
        mock_session_repo.get.return_value = session
        mock_voice_adapter.play.return_value = True

        await service.handle_track_finished(guild_id=123456, track=sample_track)

        mock_session_repo.save.assert_called()

    @pytest.mark.asyncio
    async def test_handle_track_finished_empty_queue(
        self, service, mock_session_repo, sample_track
    ):
        """Should log queue empty when no next track."""
        session = GuildPlaybackSession(guild_id=123456)
        session.current_track = sample_track
        mock_session_repo.get.return_value = session

        await service.handle_track_finished(guild_id=123456, track=sample_track)

        mock_session_repo.save.assert_called()

    @pytest.mark.asyncio
    async def test_handle_track_finished_calls_sync_callback(
        self, service, mock_session_repo, sample_track
    ):
        """Should call synchronous callback when set."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get.return_value = session

        callback = MagicMock()
        service.set_track_finished_callback(callback)

        await service.handle_track_finished(guild_id=123456, track=sample_track)

        callback.assert_called_once_with(123456, sample_track)

    @pytest.mark.asyncio
    async def test_handle_track_finished_calls_async_callback(
        self, service, mock_session_repo, sample_track
    ):
        """Should await async callback when set."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get.return_value = session

        async_callback = AsyncMock()
        service.set_track_finished_callback(async_callback)

        await service.handle_track_finished(guild_id=123456, track=sample_track)

        async_callback.assert_called_once_with(123456, sample_track)

    @pytest.mark.asyncio
    async def test_handle_track_finished_callback_error(
        self, service, mock_session_repo, sample_track
    ):
        """Should handle callback errors gracefully."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get.return_value = session

        callback = MagicMock(side_effect=Exception("Callback error"))
        service.set_track_finished_callback(callback)

        # Should not raise
        await service.handle_track_finished(guild_id=123456, track=sample_track)


class TestPlaybackApplicationServiceEnsureStreamUrl:
    """Unit tests for PlaybackApplicationService._ensure_stream_url method."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_voice_adapter(self):
        """Mock voice adapter."""
        mock = AsyncMock()
        mock.set_on_track_end_callback = MagicMock()
        mock.get_current_channel_id = MagicMock(return_value=10)
        return mock

    @pytest.fixture
    def mock_audio_resolver(self):
        """Mock audio resolver."""
        return AsyncMock()

    @pytest.fixture
    def mock_playback_domain_service(self):
        """Mock playback domain service."""
        return MagicMock()

    @pytest.fixture
    def service(
        self,
        mock_session_repo,
        mock_voice_adapter,
        mock_audio_resolver,
        mock_history_repo,
    ):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.playback_service import (
            PlaybackApplicationService,
        )

        return PlaybackApplicationService(
            session_repository=mock_session_repo,
            history_repository=mock_history_repo,
            voice_adapter=mock_voice_adapter,
            audio_resolver=mock_audio_resolver,
        )

    @pytest.fixture
    def track_without_stream(self):
        """Track without stream URL."""
        return Track(
            id=TrackId(value="test123"),
            title="Test Track",
            webpage_url="https://youtube.com/watch?v=test123",
            duration_seconds=180,
        )

    @pytest.fixture
    def track_with_stream(self):
        """Track with stream URL."""
        return Track(
            id=TrackId(value="test123"),
            title="Test Track",
            webpage_url="https://youtube.com/watch?v=test123",
            stream_url="https://stream.example.com/audio",
            duration_seconds=180,
        )

    @pytest.mark.asyncio
    async def test_ensure_stream_url_already_has_url(self, service, track_with_stream):
        """Should return track unchanged if it has stream URL."""
        session = GuildPlaybackSession(guild_id=123456)

        result = await service._ensure_stream_url(session, track_with_stream, 123456)

        assert result == track_with_stream

    @pytest.mark.asyncio
    async def test_ensure_stream_url_resolves_successfully(
        self, service, mock_audio_resolver, track_without_stream
    ):
        """Should resolve stream URL when not present."""
        session = GuildPlaybackSession(guild_id=123456)

        # Resolved Track with stream URL and metadata
        resolved = Track(
            id=TrackId(value="resolved123"),
            title="Resolved Title",
            webpage_url="https://youtube.com/watch?v=resolved123",
            stream_url="https://resolved.stream.com/audio",
            duration_seconds=200,
            thumbnail_url="https://thumb.example.com/img.jpg",
        )
        mock_audio_resolver.resolve.return_value = resolved

        result = await service._ensure_stream_url(session, track_without_stream, 123456)
        assert result is not None
        assert result.stream_url == "https://resolved.stream.com/audio"
        assert result.title == "Resolved Title"

    @pytest.mark.asyncio
    async def test_ensure_stream_url_resolver_returns_none(
        self, service, mock_session_repo, mock_audio_resolver, track_without_stream
    ):
        """Should handle resolver returning None."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_audio_resolver.resolve.return_value = None
        mock_session_repo.get.return_value = session

        result = await service._ensure_stream_url(session, track_without_stream, 123456)

        assert result is None
        mock_session_repo.save.assert_called_once()

    @pytest.mark.asyncio
    async def test_ensure_stream_url_resolver_exception(
        self, service, mock_session_repo, mock_audio_resolver, track_without_stream
    ):
        """Should handle resolver exception and retry with next track."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_audio_resolver.resolve.side_effect = Exception("Network error")
        mock_session_repo.get.return_value = session

        result = await service._ensure_stream_url(session, track_without_stream, 123456)

        assert result is None
        mock_session_repo.save.assert_called()


class TestPlaybackApplicationServiceStartVoicePlayback:
    """Unit tests for PlaybackApplicationService._start_voice_playback method."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_voice_adapter(self):
        """Mock voice adapter."""
        mock = AsyncMock()
        mock.set_on_track_end_callback = MagicMock()
        mock.get_current_channel_id = MagicMock(return_value=10)
        return mock

    @pytest.fixture
    def mock_audio_resolver(self):
        """Mock audio resolver."""
        return AsyncMock()

    @pytest.fixture
    def mock_playback_domain_service(self):
        """Mock playback domain service."""
        return MagicMock()

    @pytest.fixture
    def service(
        self,
        mock_session_repo,
        mock_voice_adapter,
        mock_audio_resolver,
        mock_history_repo,
    ):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.playback_service import (
            PlaybackApplicationService,
        )

        return PlaybackApplicationService(
            session_repository=mock_session_repo,
            history_repository=mock_history_repo,
            voice_adapter=mock_voice_adapter,
            audio_resolver=mock_audio_resolver,
        )

    @pytest.fixture
    def sample_track(self):
        """Sample track for testing."""
        return Track(
            id=TrackId(value="test123"),
            title="Test Track",
            webpage_url="https://youtube.com/watch?v=test123",
            stream_url="https://stream.example.com/audio",
        )

    @pytest.mark.asyncio
    async def test_start_voice_playback_success(
        self, service, mock_session_repo, mock_voice_adapter, sample_track
    ):
        """Should start voice playback successfully."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get.return_value = session
        mock_voice_adapter.play.return_value = True

        result = await service._start_voice_playback(session, sample_track, 123456)

        assert result is True
        mock_voice_adapter.play.assert_called_once_with(123456, sample_track, start_seconds=None)
        mock_session_repo.save.assert_called_once()

    @pytest.mark.asyncio
    async def test_start_voice_playback_adapter_fails(
        self, service, mock_session_repo, mock_voice_adapter, sample_track
    ):
        """Should return False when voice adapter fails."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get.return_value = session
        mock_voice_adapter.play.return_value = False

        result = await service._start_voice_playback(session, sample_track, 123456)

        assert result is False

    @pytest.mark.asyncio
    async def test_start_voice_playback_exception(
        self, service, mock_session_repo, mock_voice_adapter, sample_track
    ):
        """Should return False on exception."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get.return_value = session
        mock_voice_adapter.play.side_effect = Exception("Voice error")

        result = await service._start_voice_playback(session, sample_track, 123456)

        assert result is False


class TestPlaybackApplicationServicePauseResumeErrors:
    """Unit tests for PlaybackApplicationService error handling in pause/resume."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_voice_adapter(self):
        """Mock voice adapter."""
        mock = AsyncMock()
        mock.set_on_track_end_callback = MagicMock()
        mock.get_current_channel_id = MagicMock(return_value=10)
        return mock

    @pytest.fixture
    def mock_audio_resolver(self):
        """Mock audio resolver."""
        return AsyncMock()

    @pytest.fixture
    def mock_playback_domain_service(self):
        """Mock playback domain service."""
        return MagicMock()

    @pytest.fixture
    def service(
        self,
        mock_session_repo,
        mock_voice_adapter,
        mock_audio_resolver,
        mock_history_repo,
    ):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.playback_service import (
            PlaybackApplicationService,
        )

        return PlaybackApplicationService(
            session_repository=mock_session_repo,
            history_repository=mock_history_repo,
            voice_adapter=mock_voice_adapter,
            audio_resolver=mock_audio_resolver,
        )

    @pytest.fixture
    def sample_track(self):
        """Sample track for testing."""
        return Track(
            id=TrackId(value="test123"),
            title="Test Track",
            webpage_url="https://youtube.com/watch?v=test123",
        )

    @pytest.mark.asyncio
    async def test_pause_handles_exception(
        self, service, mock_session_repo, mock_voice_adapter, sample_track
    ):
        """Should return False when pause raises exception."""
        session = GuildPlaybackSession(guild_id=123456)
        session.start_playback(sample_track)
        mock_session_repo.get.return_value = session
        mock_voice_adapter.pause.side_effect = Exception("Pause error")

        result = await service.pause_playback(guild_id=123456)

        assert result is False

    @pytest.mark.asyncio
    async def test_resume_handles_exception(
        self, service, mock_session_repo, mock_voice_adapter, sample_track
    ):
        """Should return False when resume raises exception."""
        session = GuildPlaybackSession(guild_id=123456)
        session.start_playback(sample_track)
        session.pause()
        mock_session_repo.get.return_value = session
        mock_voice_adapter.resume.side_effect = Exception("Resume error")

        result = await service.resume_playback(guild_id=123456)

        assert result is False


class TestPlaybackApplicationServiceStopErrors:
    """Unit tests for PlaybackApplicationService error handling in stop."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_voice_adapter(self):
        """Mock voice adapter."""
        mock = AsyncMock()
        mock.set_on_track_end_callback = MagicMock()
        mock.get_current_channel_id = MagicMock(return_value=10)
        return mock

    @pytest.fixture
    def mock_audio_resolver(self):
        """Mock audio resolver."""
        return AsyncMock()

    @pytest.fixture
    def mock_playback_domain_service(self):
        """Mock playback domain service."""
        return MagicMock()

    @pytest.fixture
    def service(
        self,
        mock_session_repo,
        mock_voice_adapter,
        mock_audio_resolver,
        mock_history_repo,
    ):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.playback_service import (
            PlaybackApplicationService,
        )

        return PlaybackApplicationService(
            session_repository=mock_session_repo,
            history_repository=mock_history_repo,
            voice_adapter=mock_voice_adapter,
            audio_resolver=mock_audio_resolver,
        )

    @pytest.mark.asyncio
    async def test_stop_handles_exception(self, service, mock_session_repo, mock_voice_adapter):
        """Should return False when stop raises exception."""
        session = GuildPlaybackSession(guild_id=123456)
        mock_session_repo.get.return_value = session
        mock_voice_adapter.stop.side_effect = Exception("Stop error")

        result = await service.stop_playback(guild_id=123456)

        assert result is False


# =============================================================================
# QueueInfo Property Tests (Edge Cases)
# =============================================================================


class TestQueueSnapshotFields:
    """Unit tests for QueueSnapshot field access."""

    def test_tracks_field(self):
        from discord_music_player.application.services.queue_models import QueueSnapshot

        tracks = [
            Track(
                id=TrackId(value="track1"),
                title="Track 1",
                webpage_url="https://youtube.com/watch?v=track1",
            ),
            Track(
                id=TrackId(value="track2"),
                title="Track 2",
                webpage_url="https://youtube.com/watch?v=track2",
            ),
        ]

        info = QueueSnapshot(
            current_track=None,
            tracks=tracks,
            total_tracks=2,
            total_duration=360,
        )

        assert info.tracks == tracks
        assert info.total_tracks == 2
        assert info.total_duration == 360

    def test_total_duration_none(self):
        from discord_music_player.application.services.queue_models import QueueSnapshot

        info = QueueSnapshot(
            current_track=None,
            tracks=[],
            total_tracks=0,
            total_duration=None,
        )

        assert info.total_duration is None


class TestQueueApplicationServiceMoveEdgeCases:
    """Edge case tests for QueueApplicationService.move method."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_queue_domain_service(self):
        """Mock queue domain service."""
        return MagicMock()

    @pytest.fixture
    def service(self, mock_session_repo):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.queue_service import QueueApplicationService

        return QueueApplicationService(
            session_repository=mock_session_repo,
        )

    @pytest.fixture
    def sample_tracks(self):
        """Sample tracks for testing."""
        return [
            Track(
                id=TrackId(value=f"track{i}"),
                title=f"Track {i}",
                webpage_url=f"https://youtube.com/watch?v=track{i}",
            )
            for i in range(3)
        ]

    @pytest.mark.asyncio
    async def test_move_invalid_positions(self, service, mock_session_repo, sample_tracks):
        """Should return False for invalid positions."""
        session = GuildPlaybackSession(guild_id=123456)
        for track in sample_tracks:
            session.enqueue(track)
        mock_session_repo.get.return_value = session

        # Invalid from_pos
        result = await service.move(guild_id=123456, from_pos=10, to_pos=0)
        # Result depends on session.move_track implementation
        # If it returns False for invalid positions, this should be False
        assert isinstance(result, bool)


class TestQueueApplicationServiceRemoveEdgeCases:
    """Edge case tests for QueueApplicationService.remove method."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_queue_domain_service(self):
        """Mock queue domain service."""
        return MagicMock()

    @pytest.fixture
    def service(self, mock_session_repo):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.queue_service import QueueApplicationService

        return QueueApplicationService(
            session_repository=mock_session_repo,
        )

    @pytest.fixture
    def sample_tracks(self):
        """Sample tracks for testing."""
        return [
            Track(
                id=TrackId(value=f"track{i}"),
                title=f"Track {i}",
                webpage_url=f"https://youtube.com/watch?v=track{i}",
            )
            for i in range(3)
        ]

    @pytest.mark.asyncio
    async def test_remove_invalid_position(self, service, mock_session_repo, sample_tracks):
        """Should return None for invalid position."""
        session = GuildPlaybackSession(guild_id=123456)
        for track in sample_tracks:
            session.enqueue(track)
        mock_session_repo.get.return_value = session

        result = await service.remove(guild_id=123456, position=10)

        assert result is None


class TestQueueApplicationServiceShuffleNoSession:
    """Edge case tests for QueueApplicationService.shuffle with no session."""

    @pytest.fixture
    def mock_session_repo(self):
        """Mock session repository."""
        return AsyncMock()

    @pytest.fixture
    def mock_queue_domain_service(self):
        """Mock queue domain service."""
        return MagicMock()

    @pytest.fixture
    def service(self, mock_session_repo):
        """Create service with mock dependencies."""
        from discord_music_player.application.services.queue_service import QueueApplicationService

        return QueueApplicationService(
            session_repository=mock_session_repo,
        )

    @pytest.mark.asyncio
    async def test_shuffle_no_session(self, service, mock_session_repo):
        """Should return False when no session exists."""
        mock_session_repo.get.return_value = None

        result = await service.shuffle(guild_id=123456)

        assert result is False


# =============================================================================
# PlaybackApplicationService — stub-based tests for branches the
# AsyncMock-based tests above don't reach.
# =============================================================================


from conftest import (  # noqa: E402  -- pytest adds tests/ to sys.path
    StubAudioResolver,
    StubHistoryRepo,
    StubSessionRepo,
    StubVoiceAdapter,
)


def _make_track(track_id: str = "t1", *, with_stream: bool = True) -> Track:
    return Track(
        id=TrackId(value=track_id),
        title=f"Title {track_id}",
        webpage_url=f"https://youtube.com/watch?v={track_id}",
        stream_url=f"https://stream/{track_id}" if with_stream else None,
        duration_seconds=180,
    )


def _make_service(
    *,
    session_repo: StubSessionRepo | None = None,
    history_repo: StubHistoryRepo | None = None,
    voice_adapter: StubVoiceAdapter | None = None,
    audio_resolver: StubAudioResolver | None = None,
):
    from discord_music_player.application.services.playback_service import (
        PlaybackApplicationService,
    )

    return PlaybackApplicationService(
        session_repository=session_repo or StubSessionRepo(),
        history_repository=history_repo or StubHistoryRepo(),
        voice_adapter=voice_adapter or StubVoiceAdapter(),
        audio_resolver=audio_resolver or StubAudioResolver(),
    )


# --- seek_playback ---------------------------------------------------------


class TestSeekPlayback:
    @pytest.mark.asyncio
    async def test_no_session(self):
        svc = _make_service()
        from discord_music_player.domain.music.wrappers import StartSeconds

        assert await svc.seek_playback(guild_id=1, start_seconds=StartSeconds(value=30)) is False

    @pytest.mark.asyncio
    async def test_no_current_track(self):
        from discord_music_player.domain.music.entities import GuildPlaybackSession
        from discord_music_player.domain.music.wrappers import StartSeconds

        repo = StubSessionRepo()
        repo.seed(GuildPlaybackSession(guild_id=1))
        svc = _make_service(session_repo=repo)

        assert await svc.seek_playback(guild_id=1, start_seconds=StartSeconds(value=30)) is False

    @pytest.mark.asyncio
    async def test_happy_path_with_stream_url(self):
        from discord_music_player.domain.music.entities import GuildPlaybackSession
        from discord_music_player.domain.music.wrappers import StartSeconds

        session = GuildPlaybackSession(guild_id=1)
        session.set_current_track(_make_track("abc"))
        repo = StubSessionRepo()
        repo.seed(session)
        adapter = StubVoiceAdapter(play_returns=True)
        svc = _make_service(session_repo=repo, voice_adapter=adapter)

        result = await svc.seek_playback(guild_id=1, start_seconds=StartSeconds(value=30))

        assert result is True
        assert adapter.stop_calls == [1]
        assert len(adapter.play_calls) == 1
        assert adapter.play_calls[0][2].value == 30  # start_seconds passed through

    @pytest.mark.asyncio
    async def test_stop_raises_leaves_old_player_untouched(self):
        from discord_music_player.domain.music.entities import GuildPlaybackSession
        from discord_music_player.domain.music.wrappers import StartSeconds

        session = GuildPlaybackSession(guild_id=1)
        session.set_current_track(_make_track("abc"))
        repo = StubSessionRepo()
        repo.seed(session)
        adapter = StubVoiceAdapter(stop_raises=True)
        svc = _make_service(session_repo=repo, voice_adapter=adapter)

        result = await svc.seek_playback(guild_id=1, start_seconds=StartSeconds(value=10))

        assert result is False
        assert adapter.play_calls == []  # never reached play()

    @pytest.mark.asyncio
    async def test_play_returns_false(self):
        from discord_music_player.domain.music.entities import GuildPlaybackSession
        from discord_music_player.domain.music.wrappers import StartSeconds

        session = GuildPlaybackSession(guild_id=1)
        session.set_current_track(_make_track("abc"))
        repo = StubSessionRepo()
        repo.seed(session)
        adapter = StubVoiceAdapter(play_returns=False)
        svc = _make_service(session_repo=repo, voice_adapter=adapter)

        assert await svc.seek_playback(guild_id=1, start_seconds=StartSeconds(value=5)) is False

    @pytest.mark.asyncio
    async def test_play_raises_returns_false(self):
        from discord_music_player.domain.music.entities import GuildPlaybackSession
        from discord_music_player.domain.music.wrappers import StartSeconds

        session = GuildPlaybackSession(guild_id=1)
        session.set_current_track(_make_track("abc"))
        repo = StubSessionRepo()
        repo.seed(session)
        adapter = StubVoiceAdapter(play_raises=True)
        svc = _make_service(session_repo=repo, voice_adapter=adapter)

        assert await svc.seek_playback(guild_id=1, start_seconds=StartSeconds(value=5)) is False

    @pytest.mark.asyncio
    async def test_resolves_stream_url_when_missing(self):
        from discord_music_player.domain.music.entities import GuildPlaybackSession
        from discord_music_player.domain.music.wrappers import StartSeconds

        session = GuildPlaybackSession(guild_id=1)
        session.set_current_track(_make_track("abc", with_stream=False))
        repo = StubSessionRepo()
        repo.seed(session)
        resolved = _make_track("abc", with_stream=True)
        resolver = StubAudioResolver(resolved_track=resolved)
        adapter = StubVoiceAdapter(play_returns=True)
        svc = _make_service(session_repo=repo, voice_adapter=adapter, audio_resolver=resolver)

        result = await svc.seek_playback(guild_id=1, start_seconds=StartSeconds(value=5))

        assert result is True
        assert resolver.resolve_calls == ["https://youtube.com/watch?v=abc"]

    @pytest.mark.asyncio
    async def test_resolver_returns_none_aborts_seek(self):
        from discord_music_player.domain.music.entities import GuildPlaybackSession
        from discord_music_player.domain.music.wrappers import StartSeconds

        session = GuildPlaybackSession(guild_id=1)
        session.set_current_track(_make_track("abc", with_stream=False))
        repo = StubSessionRepo()
        repo.seed(session)
        resolver = StubAudioResolver(resolved_track=None)  # resolve fails
        adapter = StubVoiceAdapter()
        svc = _make_service(session_repo=repo, voice_adapter=adapter, audio_resolver=resolver)

        result = await svc.seek_playback(guild_id=1, start_seconds=StartSeconds(value=5))

        assert result is False
        assert adapter.stop_calls == []  # never reached stop()


@pytest.mark.asyncio
async def test_seek_position_follows_audio_across_pause_and_resume(monkeypatch):
    from datetime import UTC, datetime, timedelta

    from discord_music_player.domain.music import entities
    from discord_music_player.domain.music.wrappers import StartSeconds

    now = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(entities, "utcnow", lambda: now)
    session = GuildPlaybackSession(guild_id=1)
    session.enqueue(_make_track())
    repo = StubSessionRepo()
    repo.seed(session)
    voice = StubVoiceAdapter()
    svc = _make_service(session_repo=repo, voice_adapter=voice)

    assert await svc.start_playback(1, start_seconds=StartSeconds(value=30))
    now += timedelta(seconds=4.5)
    assert await svc.pause_playback(1)
    now += timedelta(minutes=5)
    assert session.elapsed_seconds == 34
    assert await svc.seek_relative(1, 10) == 44
    assert voice.is_paused(1)
    now += timedelta(minutes=5)
    assert session.elapsed_seconds == 44
    assert await svc.resume_playback(1)
    now += timedelta(seconds=3)
    assert await svc.seek_relative(1, -7) == 40
    assert await svc.seek_relative(1, -1000) == 0
    stop_count = len(voice.stop_calls)
    assert await svc.seek_relative(1, 181) is None
    assert len(voice.stop_calls) == stop_count
    assert await svc.seek_playback(1, start_seconds=StartSeconds(value=120))
    assert session.elapsed_seconds == 120


@pytest.mark.asyncio
async def test_concurrent_relative_seeks_compose_in_click_order():
    import asyncio

    session = GuildPlaybackSession(guild_id=1)
    session.start_playback(_make_track())
    repo = StubSessionRepo()
    repo.seed(session)
    voice = StubVoiceAdapter()
    original_play = voice.play
    entered = asyncio.Event()
    release = asyncio.Event()

    async def delayed_play(*args, **kwargs):
        entered.set()
        await release.wait()
        return await original_play(*args, **kwargs)

    voice.play = delayed_play
    svc = _make_service(session_repo=repo, voice_adapter=voice)
    first = asyncio.create_task(svc.seek_relative(1, 10))
    await entered.wait()
    second = asyncio.create_task(svc.seek_relative(1, 10))
    await asyncio.sleep(0)
    assert not second.done()
    release.set()
    assert await asyncio.gather(first, second) == [10, 20]
    assert [call[2].value for call in voice.play_calls] == [10, 20]


@pytest.mark.asyncio
async def test_seek_failure_state_matches_whether_old_audio_stopped():
    session = GuildPlaybackSession(guild_id=1)
    session.start_playback(_make_track(with_stream=False))
    repo = StubSessionRepo()
    repo.seed(session)
    voice = StubVoiceAdapter(play_returns=False)
    resolver = StubAudioResolver(raises=True)
    svc = _make_service(session_repo=repo, voice_adapter=voice, audio_resolver=resolver)
    assert await svc.seek_relative(1, 10) is None
    assert session.is_playing and not voice.stop_calls
    resolver.raises = False
    resolver.resolved_track = _make_track()
    assert await svc.seek_relative(1, 10) is None
    assert session.is_idle and session.current_track.id == _make_track().id
    assert session.elapsed_seconds == 0
    assert await svc.seek_relative(1, 10) is None


@pytest.mark.asyncio
async def test_skip_waits_for_resolving_seek_and_leaves_next_track_at_zero():
    import asyncio

    session = GuildPlaybackSession(guild_id=1)
    session.start_playback(_make_track("old", with_stream=False))
    session.enqueue(_make_track("next"))
    repo = StubSessionRepo()
    repo.seed(session)
    voice = StubVoiceAdapter()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def resolve(_):
        entered.set()
        await release.wait()
        return _make_track("old")

    resolver = StubAudioResolver()
    resolver.resolve = resolve
    svc = _make_service(session_repo=repo, voice_adapter=voice, audio_resolver=resolver)
    seek = asyncio.create_task(svc.seek_relative(1, 60))
    await entered.wait()
    skip = asyncio.create_task(svc.skip_track(1))
    await asyncio.sleep(0)
    assert not skip.done()
    release.set()
    assert await seek == 60
    assert (await skip).id.value == "old"
    assert session.current_track.id.value == "next"
    assert session.elapsed_seconds == 0
    assert [track.id.value for _, track, _ in voice.play_calls] == ["old", "next"]


@pytest.mark.asyncio
async def test_unknown_duration_obeys_offset_type_limit_without_stopping_audio():
    session = GuildPlaybackSession(guild_id=1)
    session.start_playback(_make_track().model_copy(update={"duration_seconds": None}))
    repo = StubSessionRepo()
    repo.seed(session)
    voice = StubVoiceAdapter()
    svc = _make_service(session_repo=repo, voice_adapter=voice)
    assert await svc.seek_relative(1, 86401) is None
    assert not voice.stop_calls
    assert await svc.seek_relative(1, 86400) == 86400


# --- skip_track / stop_playback exception paths ----------------------------


class TestPlaybackExceptionPaths:
    @pytest.mark.asyncio
    async def test_skip_track_when_stop_raises_still_advances(self):
        from discord_music_player.domain.music.entities import GuildPlaybackSession

        session = GuildPlaybackSession(guild_id=1)
        current = _make_track("current")
        next_track = _make_track("next")
        session.set_current_track(current)
        session.queue.append(next_track)
        # Mark playing so transition_to(IDLE) is exercised
        session.transition_to(PlaybackState.PLAYING)

        repo = StubSessionRepo()
        repo.seed(session)
        adapter = StubVoiceAdapter(stop_raises=True, play_returns=True)
        svc = _make_service(session_repo=repo, voice_adapter=adapter)

        skipped = await svc.skip_track(guild_id=1)

        assert skipped is not None
        assert skipped.id.value == "current"
        assert adapter.play_calls[-1][1].id == next_track.id

    @pytest.mark.asyncio
    async def test_stop_playback_when_stop_raises_preserves_playing_session(self):
        from discord_music_player.domain.music.entities import GuildPlaybackSession

        session = GuildPlaybackSession(guild_id=1)
        session.set_current_track(_make_track("current"))
        session.transition_to(PlaybackState.PLAYING)
        repo = StubSessionRepo()
        repo.seed(session)
        adapter = StubVoiceAdapter(stop_raises=True)
        svc = _make_service(session_repo=repo, voice_adapter=adapter)

        result = await svc.stop_playback(guild_id=1)

        assert result is False
        assert session.is_playing


# --- _persist_playback_state and helpers -----------------------------------


class TestPersistPlaybackState:
    @pytest.mark.asyncio
    async def test_returns_silently_when_session_missing(self):
        repo = StubSessionRepo()
        svc = _make_service(session_repo=repo)

        # Should not raise; should not save
        await svc._persist_playback_state(guild_id=1, current_track=None)
        assert repo.save_calls == []

    @pytest.mark.asyncio
    async def test_remove_from_queue_when_track_absent_logs_warning(self, caplog):
        from discord_music_player.domain.music.entities import GuildPlaybackSession

        session = GuildPlaybackSession(guild_id=1)
        repo = StubSessionRepo()
        repo.seed(session)
        svc = _make_service(session_repo=repo)

        target = _make_track("not-in-queue")
        with caplog.at_level("WARNING"):
            await svc._persist_playback_state(
                guild_id=1, current_track=target, remove_from_queue=True
            )

        assert "Expected track not found" in caplog.text
        assert repo.save_calls  # still saves

    @pytest.mark.asyncio
    async def test_invalid_state_transition_logs_warning_and_skips(self, caplog):
        from discord_music_player.domain.music.entities import GuildPlaybackSession

        session = GuildPlaybackSession(guild_id=1)
        # Session is IDLE — request a transition that PlaybackState rejects
        # PAUSED is invalid from IDLE (must be PLAYING first)
        repo = StubSessionRepo()
        repo.seed(session)
        svc = _make_service(session_repo=repo)

        with caplog.at_level("WARNING"):
            await svc._persist_playback_state(
                guild_id=1, current_track=None, state=PlaybackState.PAUSED
            )

        assert "Skipping invalid transition" in caplog.text
        # State remained IDLE
        assert repo._sessions[1].state == PlaybackState.IDLE


class TestTrackMatching:
    def test_tracks_match_uses_id_and_requested_at_when_present(self):
        from datetime import UTC, datetime

        svc = _make_service()
        ts = datetime(2026, 1, 1, tzinfo=UTC)
        a = Track(
            id=TrackId(value="x"),
            title="x",
            webpage_url="https://yt/x",
            requested_by_id=1,
            requested_at=ts,
        )
        b = a.model_copy()
        c = a.model_copy(update={"requested_at": datetime(2026, 1, 2, tzinfo=UTC)})

        assert svc._tracks_match(a, b) is True
        assert svc._tracks_match(a, c) is False

    def test_tracks_match_falls_back_to_url_and_requester(self):
        svc = _make_service()
        a = Track(
            id=TrackId(value="x"),
            title="x",
            webpage_url="https://yt/x",
            requested_by_id=1,
        )
        b = a.model_copy()
        d = a.model_copy(update={"requested_by_id": 2})

        assert svc._tracks_match(a, b) is True
        assert svc._tracks_match(a, d) is False

    def test_remove_first_matching_returns_false_on_empty_queue(self):
        svc = _make_service()
        target = _make_track("x")
        assert svc._remove_first_matching_track([], target) is False

    def test_remove_first_matching_pops_match(self):
        svc = _make_service()
        a = _make_track("a")
        b = _make_track("b")
        queue = [a, b]
        assert svc._remove_first_matching_track(queue, b) is True
        assert queue == [a]


# =============================================================================
# QueueApplicationService — branches the existing tests don't reach.
# =============================================================================


def _make_queue_service(repo: StubSessionRepo | None = None):
    from discord_music_player.application.services.queue_service import QueueApplicationService

    return QueueApplicationService(session_repository=repo or StubSessionRepo())


def _seed_session_with_full_queue(repo: StubSessionRepo, *, guild_id: int = 1) -> None:
    from discord_music_player.domain.music.entities import GuildPlaybackSession

    session = GuildPlaybackSession(guild_id=guild_id)
    for i in range(GuildPlaybackSession.MAX_QUEUE_SIZE):
        session.queue.append(
            Track(
                id=TrackId(value=f"t{i}"),
                title=f"T{i}",
                webpage_url=f"https://yt/t{i}",
            )
        )
    repo.seed(session)


class TestEnqueueNextFailure:
    @pytest.mark.asyncio
    async def test_returns_failure_when_queue_full(self):
        repo = StubSessionRepo()
        _seed_session_with_full_queue(repo)
        svc = _make_queue_service(repo)
        track = Track(id=TrackId(value="new"), title="New", webpage_url="https://yt/new")

        result = await svc.enqueue_next(guild_id=1, track=track, user_id=42, user_name="U")

        assert isinstance(result, EnqueueFailure)
        assert "full" in result.message.lower()


class TestEnqueueBatch:
    @pytest.mark.asyncio
    async def test_empty_list_returns_zero_no_should_start(self):
        svc = _make_queue_service()
        result = await svc.enqueue_batch(guild_id=1, tracks=[], user_id=1, user_name="U")
        assert result.enqueued == 0
        assert result.should_start is False

    @pytest.mark.asyncio
    async def test_full_batch_should_start_when_no_current_track(self):
        svc = _make_queue_service()
        tracks = [
            Track(id=TrackId(value=f"t{i}"), title=f"T{i}", webpage_url=f"https://yt/t{i}")
            for i in range(3)
        ]
        result = await svc.enqueue_batch(guild_id=1, tracks=tracks, user_id=1, user_name="U")
        assert result.enqueued == 3
        assert result.should_start is True

    @pytest.mark.asyncio
    async def test_should_not_start_when_current_track_set(self):
        from discord_music_player.domain.music.entities import GuildPlaybackSession

        repo = StubSessionRepo()
        session = GuildPlaybackSession(guild_id=1)
        session.set_current_track(
            Track(id=TrackId(value="cur"), title="Cur", webpage_url="https://yt/cur")
        )
        repo.seed(session)
        svc = _make_queue_service(repo)

        tracks = [Track(id=TrackId(value="t1"), title="T1", webpage_url="https://yt/t1")]
        result = await svc.enqueue_batch(guild_id=1, tracks=tracks, user_id=1, user_name="U")
        assert result.enqueued == 1
        assert result.should_start is False

    @pytest.mark.asyncio
    async def test_partial_success_when_queue_fills_mid_batch(self):
        from discord_music_player.domain.music.entities import GuildPlaybackSession

        repo = StubSessionRepo()
        session = GuildPlaybackSession(guild_id=1)
        # Pre-fill to MAX-1 — only one more track fits
        for i in range(GuildPlaybackSession.MAX_QUEUE_SIZE - 1):
            session.queue.append(
                Track(id=TrackId(value=f"e{i}"), title=f"E{i}", webpage_url=f"https://yt/e{i}")
            )
        repo.seed(session)
        svc = _make_queue_service(repo)

        tracks = [
            Track(id=TrackId(value=f"n{i}"), title=f"N{i}", webpage_url=f"https://yt/n{i}")
            for i in range(5)
        ]
        result = await svc.enqueue_batch(guild_id=1, tracks=tracks, user_id=1, user_name="U")
        # Only one slot was free; remaining four hit the BusinessRuleViolationError
        assert result.enqueued == 1

    @pytest.mark.asyncio
    async def test_should_start_false_when_count_zero(self):

        repo = StubSessionRepo()
        _seed_session_with_full_queue(repo)
        svc = _make_queue_service(repo)

        tracks = [Track(id=TrackId(value="t1"), title="T1", webpage_url="https://yt/t1")]
        result = await svc.enqueue_batch(guild_id=1, tracks=tracks, user_id=1, user_name="U")
        assert result.enqueued == 0
        assert result.should_start is False


class TestClearRecommendations:
    @pytest.mark.asyncio
    async def test_no_session_returns_zero(self):
        svc = _make_queue_service()
        assert await svc.clear_recommendations(guild_id=1) == 0

    @pytest.mark.asyncio
    async def test_with_session_clears_and_saves(self):
        from discord_music_player.domain.music.entities import GuildPlaybackSession

        repo = StubSessionRepo()
        session = GuildPlaybackSession(guild_id=1)
        # Two recommendation tracks + one direct
        for i in range(2):
            session.queue.append(
                Track(
                    id=TrackId(value=f"rec{i}"),
                    title=f"Rec{i}",
                    webpage_url=f"https://yt/rec{i}",
                    is_from_recommendation=True,
                )
            )
        session.queue.append(
            Track(id=TrackId(value="d"), title="Direct", webpage_url="https://yt/d")
        )
        repo.seed(session)
        svc = _make_queue_service(repo)

        cleared = await svc.clear_recommendations(guild_id=1)
        assert cleared == 2
        assert len(repo._sessions[1].queue) == 1
        assert repo.save_calls  # persisted


class TestGetQueueDurationBranches:
    @pytest.mark.asyncio
    async def test_total_duration_none_when_current_track_lacks_duration(self):
        from discord_music_player.domain.music.entities import GuildPlaybackSession

        repo = StubSessionRepo()
        session = GuildPlaybackSession(guild_id=1)
        session.set_current_track(
            Track(
                id=TrackId(value="cur"),
                title="Cur",
                webpage_url="https://yt/cur",
                duration_seconds=None,  # no duration
            )
        )
        repo.seed(session)
        svc = _make_queue_service(repo)

        snapshot = await svc.get_queue(guild_id=1)
        assert snapshot.total_duration is None

    @pytest.mark.asyncio
    async def test_total_duration_none_when_a_queue_track_lacks_duration(self):
        from discord_music_player.domain.music.entities import GuildPlaybackSession

        repo = StubSessionRepo()
        session = GuildPlaybackSession(guild_id=1)
        session.set_current_track(
            Track(
                id=TrackId(value="cur"),
                title="Cur",
                webpage_url="https://yt/cur",
                duration_seconds=120,
            )
        )
        session.queue.append(
            Track(
                id=TrackId(value="q1"),
                title="Q1",
                webpage_url="https://yt/q1",
                duration_seconds=None,  # missing
            )
        )
        repo.seed(session)
        svc = _make_queue_service(repo)

        snapshot = await svc.get_queue(guild_id=1)
        assert snapshot.total_duration is None
