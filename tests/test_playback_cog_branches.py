"""Targeted branch coverage for PlaybackCog — fills gaps in test_music_cog.py.

Focused on:
  - module helpers (_suggest_save_name, _format_slice_status)
  - cog_load / cog_unload event-bus subscribe / unsubscribe
  - _ensure_voice_ready rejection branches
  - _find_auto_post_channel + _auto_post_candidates
  - _on_track_started_auto_post branches
  - _on_track_finished branches
  - _on_requester_left + _on_requester_rejoined
  - voice-guard rejection on /stop, /pause, /resume, /leave, /seek, /playnext
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from conftest import (  # noqa: E402  -- pytest adds tests/ to sys.path
    FakeContainer,
    FakeVoiceAdapter,
    FakeVoiceWarmupTracker,
    make_interaction,
    make_member,
    make_voice_channel,
    make_voice_state,
)

from discord_music_player.application.services.queue_models import (
    BatchEnqueueResult,
    EnqueueFailure,
    QueueSnapshot,
)
from discord_music_player.domain.music.entities import Track
from discord_music_player.domain.music.wrappers import StartSeconds, TrackId
from discord_music_player.infrastructure.discord.cogs.playback_cog import (
    PlaybackCog,
    _format_slice_status,
    _suggest_save_name,
)
from discord_music_player.infrastructure.discord.services.activity import (
    APPLE_MUSIC_APP_ID,
    SPOTIFY_APP_ID,
    extract_listening_query,
)

# =============================================================================
# Helper functions
# =============================================================================


class TestSuggestSaveName:
    def test_falls_back_to_source_label_when_raw_empty(self):
        assert _suggest_save_name(None, "Source Label") == "source-label"

    def test_falls_back_when_raw_only_whitespace(self):
        assert _suggest_save_name("   ", "MY SOURCE") == "my-source"

    def test_uses_lowercased_raw_when_present(self):
        assert _suggest_save_name("My Playlist", "Fallback") == "my playlist"


class TestFormatSliceStatus:
    def _slice(self, **overrides):
        from discord_music_player.utils.playlist_select import PlaylistSlice

        defaults = {
            "kept": 5,
            "total": 10,
            "start": 1,
            "shuffled": False,
            "truncated": 0,
            "tracks": [],
            "items_indices": [],
            "requested_count": 5,
        }
        defaults.update(overrides)
        return PlaylistSlice(**defaults)

    def test_basic_status(self):
        status = _format_slice_status("YouTube", self._slice(), count_override=None)
        assert "5" in status and "10" in status and "YouTube" in status

    def test_includes_start_offset(self):
        status = _format_slice_status("YT", self._slice(start=3), count_override=None)
        assert "starting at #3" in status

    def test_includes_shuffled_marker(self):
        status = _format_slice_status("YT", self._slice(shuffled=True), count_override=None)
        assert "shuffled" in status.lower()

    def test_truncation_hint_when_default_count_truncates(self):
        status = _format_slice_status("YT", self._slice(truncated=2), count_override=None)
        assert "Default" in status

    def test_no_truncation_hint_when_count_override_set(self):
        status = _format_slice_status("YT", self._slice(truncated=2), count_override=10)
        assert "Default" not in status


# =============================================================================
# Fixtures
# =============================================================================


def _track(track_id: str = "abc") -> Track:
    return Track(
        id=TrackId(value=track_id),
        title=f"T-{track_id}",
        webpage_url=f"https://yt/{track_id}",
        duration_seconds=180,
    )


def _container(**overrides) -> FakeContainer:
    """Build a fake container with sensible defaults for cog tests."""
    playback_service = MagicMock()
    playback_service.set_track_finished_callback = MagicMock()
    playback_service.start_playback = AsyncMock()
    playback_service.pause_playback = AsyncMock(return_value=True)
    playback_service.resume_playback = AsyncMock(return_value=True)
    playback_service.stop_playback = AsyncMock(return_value=True)
    playback_service.seek_playback = AsyncMock(return_value=True)
    playback_service.seek_relative = AsyncMock(return_value=None)
    playback_service.skip_track = AsyncMock(return_value=None)
    playback_service.cleanup_guild = AsyncMock()

    auto_skip = MagicMock()
    auto_skip.set_on_requester_left_callback = MagicMock()
    auto_skip.set_on_requester_rejoined_callback = MagicMock()

    msm = MagicMock()
    state = MagicMock()
    state.now_playing = None
    state.now_playing_reserved_at = None
    msm.get_state = MagicMock(return_value=state)
    msm.reservation_active = MagicMock(return_value=False)
    msm.clear_all = MagicMock()
    msm.reserve_now_playing = MagicMock()
    msm.clear_now_playing_reservation = MagicMock()
    msm.track_now_playing = MagicMock()
    msm.post_now_playing_if_absent = AsyncMock(return_value=True)
    msm.on_track_finished = AsyncMock()
    msm.promote_next_track = AsyncMock()
    msm.update_next_up = AsyncMock()
    msm.reset = AsyncMock()

    queue_service = MagicMock()
    queue_service.get_queue = AsyncMock(
        return_value=QueueSnapshot(
            current_track=_track("cur"),
            tracks=[],
            total_tracks=1,
            total_duration=180,
        )
    )
    queue_service.enqueue = AsyncMock(return_value=MagicMock(success=True, should_start=False))
    queue_service.enqueue_next = AsyncMock(return_value=MagicMock(success=True))
    queue_service.enqueue_batch = AsyncMock(return_value=BatchEnqueueResult())
    queue_service.clear = AsyncMock(return_value=0)

    session_repository = MagicMock()
    session_repository.get = AsyncMock(return_value=None)

    settings = MagicMock()
    settings.discord.dj_role_id = None

    voice_warmup_tracker = FakeVoiceWarmupTracker(remaining=0)
    voice_adapter = FakeVoiceAdapter(connected=True)

    audio_resolver = MagicMock()
    audio_resolver.resolve = AsyncMock(return_value=None)
    audio_resolver.is_url = MagicMock(return_value=False)
    audio_resolver.is_playlist = MagicMock(return_value=False)

    radio_service = MagicMock()
    radio_service.is_enabled = MagicMock(return_value=False)
    radio_service.disable_radio = MagicMock()

    auto_dj = MagicMock()
    auto_dj.disable = MagicMock()

    follow_mode = MagicMock()
    follow_mode.enable = MagicMock()
    follow_mode.disable = MagicMock()
    follow_mode.on_track_change = AsyncMock(return_value=True)
    follow_mode.set_next_track_queued_callback = MagicMock()

    container = FakeContainer(
        playback_service=playback_service,
        auto_skip_on_requester_leave=auto_skip,
        message_state_manager=msm,
        queue_service=queue_service,
        session_repository=session_repository,
        voice_warmup_tracker=voice_warmup_tracker,
        voice_adapter=voice_adapter,
        audio_resolver=audio_resolver,
        radio_service=radio_service,
        auto_dj=auto_dj,
        follow_mode=follow_mode,
        settings=settings,
        ai_enabled=False,
    )
    for k, v in overrides.items():
        setattr(container, k, v)
    return container


def _make_cog(container=None, *, bot=None) -> PlaybackCog:
    bot = bot or MagicMock()
    return PlaybackCog(bot, container or _container())


def _interaction_in_voice(*, guild_id=42):
    member = make_member(member_id=1)
    member.voice = make_voice_state(channel=make_voice_channel(channel_id=10, members=[member]))
    interaction = make_interaction(user=member, guild_id=guild_id)
    return member, interaction


# =============================================================================
# cog_load / cog_unload — event bus subscription
# =============================================================================


class TestCogLifecycle:
    @pytest.mark.asyncio
    async def test_cog_load_subscribes_to_track_started(self):
        cog = _make_cog()
        await cog.cog_load()
        # Four callbacks set, plus event subscription stored
        cog.container.playback_service.set_track_finished_callback.assert_called_once()
        leave_callbacks = cog.container.auto_skip_on_requester_leave
        leave_callbacks.set_on_requester_left_callback.assert_called_once()
        leave_callbacks.set_on_requester_rejoined_callback.assert_called_once()
        cog.container.follow_mode.set_next_track_queued_callback.assert_called_once_with(
            cog._on_follow_mode_next_track_queued
        )
        assert hasattr(cog, "_event_bus")

    @pytest.mark.asyncio
    async def test_cog_unload_unsubscribes_when_loaded(self):
        cog = _make_cog()
        await cog.cog_load()
        await cog.cog_unload()
        cog.container.playback_service.set_track_finished_callback.assert_called_with(None)
        leave_callbacks = cog.container.auto_skip_on_requester_leave
        leave_callbacks.set_on_requester_left_callback.assert_called_with(None)
        cog.container.follow_mode.set_next_track_queued_callback.assert_called_with(None)
        cog.container.message_state_manager.clear_all.assert_called_once()

    @pytest.mark.asyncio
    async def test_cog_unload_without_load_does_not_unsubscribe_events(self):
        cog = _make_cog()
        await cog.cog_unload()
        cog.container.message_state_manager.clear_all.assert_called_once()

    @pytest.mark.asyncio
    async def test_follow_mode_next_track_callback_updates_embed(self):
        cog = _make_cog()
        track = _track("next")
        current = _track("cur")

        session = MagicMock()
        session.current_track = current
        session.peek = MagicMock(return_value=track)
        cog.container.session_repository.get = AsyncMock(return_value=session)

        await cog._on_follow_mode_next_track_queued(42, track)

        cog.container.message_state_manager.update_next_up.assert_awaited_once_with(
            42, current_track=current, next_track=track
        )


# =============================================================================
# _ensure_voice_ready — five rejection branches
# =============================================================================


class TestEnsureVoiceReady:
    @pytest.mark.asyncio
    async def test_returns_none_when_member_missing(self):
        cog = _make_cog()
        interaction = make_interaction(has_guild=False)
        result = await cog._ensure_voice_ready(interaction)
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_none_when_user_not_in_voice(self):
        cog = _make_cog()
        interaction = make_interaction(user=make_member(voice=None))
        result = await cog._ensure_voice_ready(interaction)
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_none_when_warmup_remaining(self):
        # Two members in channel so is_solo_in_channel = False, warmup applies
        a = make_member(member_id=1)
        b = make_member(member_id=2)
        channel = make_voice_channel(channel_id=10, members=[a, b])
        a.voice = make_voice_state(channel=channel)
        interaction = make_interaction(user=a)

        container = _container()
        container.voice_warmup_tracker = FakeVoiceWarmupTracker(remaining=15)
        cog = _make_cog(container)
        result = await cog._ensure_voice_ready(interaction)
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_none_when_voice_connect_fails(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.voice_adapter = FakeVoiceAdapter(connected=False, connect_succeeds=False)
        cog = _make_cog(container)
        result = await cog._ensure_voice_ready(interaction)
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_member_on_happy_path_already_connected(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.voice_adapter = FakeVoiceAdapter(connected=True)
        cog = _make_cog(container)
        result = await cog._ensure_voice_ready(interaction)
        assert result is member

    @pytest.mark.asyncio
    async def test_connects_on_happy_path_when_not_yet_connected(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        adapter = FakeVoiceAdapter(connected=False, connect_succeeds=True)
        container.voice_adapter = adapter
        cog = _make_cog(container)
        result = await cog._ensure_voice_ready(interaction)
        assert result is member
        assert adapter.ensure_connected_calls == [(42, 10)]


# =============================================================================
# _find_auto_post_channel + _auto_post_candidates
# =============================================================================


class TestFindAutoPostChannel:
    def test_returns_none_when_guild_not_found(self):
        bot = MagicMock()
        bot.get_guild = MagicMock(return_value=None)
        cog = _make_cog(bot=bot)
        assert cog._find_auto_post_channel(42) is None

    def test_returns_first_writable_candidate(self):
        bot = MagicMock()
        guild = MagicMock(spec=discord.Guild)
        guild.me = MagicMock()
        guild.voice_client = None
        guild.system_channel = None

        # First candidate is unwritable; second is writable
        bad = MagicMock(spec=discord.TextChannel)
        bad.permissions_for = MagicMock(return_value=MagicMock(send_messages=False))
        good = MagicMock(spec=discord.TextChannel)
        good.permissions_for = MagicMock(return_value=MagicMock(send_messages=True))
        guild.text_channels = [bad, good]

        bot.get_guild = MagicMock(return_value=guild)
        cog = _make_cog(bot=bot)
        assert cog._find_auto_post_channel(42) is good

    def test_returns_none_when_no_writable_channel(self):
        bot = MagicMock()
        guild = MagicMock(spec=discord.Guild)
        guild.me = MagicMock()
        guild.voice_client = None
        guild.system_channel = None
        unwritable = MagicMock(spec=discord.TextChannel)
        unwritable.permissions_for = MagicMock(return_value=MagicMock(send_messages=False))
        guild.text_channels = [unwritable]
        bot.get_guild = MagicMock(return_value=guild)
        cog = _make_cog(bot=bot)
        assert cog._find_auto_post_channel(42) is None


# =============================================================================
# _on_track_started_auto_post
# =============================================================================


class TestOnTrackStartedAutoPost:
    def _event(self, **overrides):
        from discord_music_player.domain.shared.events import TrackStartedPlaying

        defaults = {
            "guild_id": 42,
            "track_id": TrackId(value="abc"),
            "track_title": "Title",
            "track_url": "https://yt/abc",
            "duration_seconds": 180,
        }
        defaults.update(overrides)
        return TrackStartedPlaying(**defaults)

    @pytest.mark.asyncio
    async def test_skips_post_when_reserved_and_no_existing_message(self):
        container = _container()
        container.message_state_manager.reservation_active = MagicMock(return_value=True)
        session = MagicMock()
        session.current_track = _track("abc")
        session.peek = MagicMock(return_value=None)
        container.session_repository.get = AsyncMock(return_value=session)
        cog = _make_cog(container)
        await cog._on_track_started_auto_post(self._event(track_title="T-abc"))
        # Reserved + no existing message → defer to /play; don't post or promote.
        container.message_state_manager.track_now_playing.assert_not_called()
        container.message_state_manager.promote_next_track.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_promotes_when_existing_now_playing_message(self):
        container = _container()
        container.message_state_manager.get_state.return_value.now_playing = MagicMock()
        session = MagicMock()
        session.current_track = _track("abc")
        session.peek = MagicMock(return_value=None)
        container.session_repository.get = AsyncMock(return_value=session)
        cog = _make_cog(container)
        await cog._on_track_started_auto_post(self._event(track_title="T-abc"))
        # Existing message → update it in place rather than posting a duplicate.
        container.message_state_manager.promote_next_track.assert_awaited_once()
        container.message_state_manager.track_now_playing.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_when_event_lacks_title_or_url(self):
        container = _container()
        cog = _make_cog(container)
        await cog._on_track_started_auto_post(self._event(track_title=None))
        container.session_repository.get.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_skips_when_session_or_current_track_missing(self):
        container = _container()
        container.session_repository.get = AsyncMock(return_value=None)
        cog = _make_cog(container)
        await cog._on_track_started_auto_post(self._event())
        container.session_repository.get.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_skips_when_session_current_title_does_not_match(self):
        container = _container()
        session = MagicMock()
        session.current_track = _track("other")
        session.peek = MagicMock(return_value=None)
        container.session_repository.get = AsyncMock(return_value=session)
        cog = _make_cog(container)
        await cog._on_track_started_auto_post(self._event(track_title="Title"))

    @pytest.mark.asyncio
    async def test_skips_when_no_writable_channel(self):
        container = _container()
        session = MagicMock()
        session.current_track = _track("abc")
        session.current_track = Track(
            id=TrackId(value="abc"),
            title="Matching",
            webpage_url="https://yt/abc",
            duration_seconds=180,
        )
        session.peek = MagicMock(return_value=None)
        container.session_repository.get = AsyncMock(return_value=session)
        bot = MagicMock()
        bot.get_guild = MagicMock(return_value=None)
        cog = _make_cog(container, bot=bot)
        await cog._on_track_started_auto_post(self._event(track_title="Matching"))

    @staticmethod
    def _writable_guild_bot() -> MagicMock:
        bot = MagicMock()
        guild = MagicMock(spec=discord.Guild)
        guild.me = MagicMock()
        guild.voice_client = None
        guild.system_channel = None
        channel = MagicMock(spec=discord.TextChannel)
        channel.permissions_for = MagicMock(return_value=MagicMock(send_messages=True))
        guild.text_channels = [channel]
        bot.get_guild = MagicMock(return_value=guild)
        return bot

    def _matching_session(self) -> MagicMock:
        session = MagicMock()
        session.current_track = Track(
            id=TrackId(value="abc"),
            title="Matching",
            webpage_url="https://yt/abc",
            duration_seconds=180,
        )
        session.peek = MagicMock(return_value=None)
        return session

    @pytest.mark.asyncio
    async def test_swallows_post_exception(self):
        container = _container()
        container.message_state_manager.post_now_playing_if_absent = AsyncMock(
            side_effect=RuntimeError("boom")
        )
        container.session_repository.get = AsyncMock(return_value=self._matching_session())

        cog = _make_cog(container, bot=self._writable_guild_bot())
        cog.logger = MagicMock()
        # Must not raise; failure is swallowed and no in-place promote follows.
        await cog._on_track_started_auto_post(self._event(track_title="Matching"))
        container.message_state_manager.promote_next_track.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reposts_when_promote_finds_message_gone(self):
        # The existing now-playing message was deleted externally: promote_next_track
        # clears it, so the auto-poster must repost rather than leave no embed.
        container = _container()
        state = container.message_state_manager.get_state.return_value
        state.now_playing = MagicMock()

        async def _clear(*_args, **_kwargs):
            state.now_playing = None

        container.message_state_manager.promote_next_track = AsyncMock(side_effect=_clear)
        container.message_state_manager.post_now_playing_if_absent = AsyncMock(return_value=True)
        container.session_repository.get = AsyncMock(return_value=self._matching_session())

        cog = _make_cog(container, bot=self._writable_guild_bot())
        await cog._on_track_started_auto_post(self._event(track_title="Matching"))

        container.message_state_manager.promote_next_track.assert_awaited_once()
        container.message_state_manager.post_now_playing_if_absent.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_promotes_when_concurrent_handler_posted_first(self):
        # post_now_playing_if_absent returns False → a concurrent handler already posted;
        # update that message in place instead of leaving a duplicate.
        container = _container()
        container.message_state_manager.post_now_playing_if_absent = AsyncMock(return_value=False)
        container.session_repository.get = AsyncMock(return_value=self._matching_session())

        cog = _make_cog(container, bot=self._writable_guild_bot())
        await cog._on_track_started_auto_post(self._event(track_title="Matching"))
        container.message_state_manager.promote_next_track.assert_awaited_once()


# =============================================================================
# _on_track_finished
# =============================================================================


class TestOnTrackFinished:
    @pytest.mark.asyncio
    async def test_no_promotion_when_session_missing(self):
        container = _container()
        container.session_repository.get = AsyncMock(return_value=None)
        cog = _make_cog(container)
        await cog._on_track_finished(42, _track("a"))
        container.message_state_manager.on_track_finished.assert_awaited_once()
        container.message_state_manager.promote_next_track.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_promotion_when_no_next_track(self):
        container = _container()
        session = MagicMock()
        session.current_track = None
        container.session_repository.get = AsyncMock(return_value=session)
        cog = _make_cog(container)
        await cog._on_track_finished(42, _track("a"))
        container.message_state_manager.promote_next_track.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_posts_finished_line_without_promoting(self):
        # The embed update is now owned by the TrackStartedPlaying auto-poster;
        # _on_track_finished only posts the auto-deleting "Finished playing" line.
        container = _container()
        cog = _make_cog(container)
        await cog._on_track_finished(42, _track("a"))
        container.message_state_manager.on_track_finished.assert_awaited_once()
        container.message_state_manager.promote_next_track.assert_not_awaited()


# =============================================================================
# _on_requester_left + _on_requester_rejoined
# =============================================================================


class TestOnRequesterLeftAndRejoined:
    @pytest.mark.asyncio
    async def test_uses_now_playing_channel_when_available(self):
        container = _container()
        msg_channel = MagicMock(spec=discord.TextChannel)
        msg_channel.send = AsyncMock(return_value=MagicMock())
        state = MagicMock()
        state.now_playing = MagicMock(channel_id=123)
        container.message_state_manager.get_state = MagicMock(return_value=state)
        bot = MagicMock()
        bot.get_channel = MagicMock(return_value=msg_channel)

        cog = _make_cog(container, bot=bot)
        await cog._on_requester_left(42, 999, _track("a"))
        msg_channel.send.assert_awaited_once()
        assert 42 in cog._requester_left_views

    @pytest.mark.asyncio
    async def test_falls_back_to_system_channel_when_now_playing_missing(self):
        container = _container()
        state = MagicMock()
        state.now_playing = None
        container.message_state_manager.get_state = MagicMock(return_value=state)

        bot = MagicMock()
        guild = MagicMock(spec=discord.Guild)
        sys_channel = MagicMock(spec=discord.TextChannel)
        sys_channel.send = AsyncMock(return_value=MagicMock())
        guild.system_channel = sys_channel
        bot.get_guild = MagicMock(return_value=guild)
        bot.get_channel = MagicMock(return_value=None)

        cog = _make_cog(container, bot=bot)
        await cog._on_requester_left(42, 999, _track("a"))
        sys_channel.send.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_auto_skips_when_no_channel_available(self):
        container = _container()
        state = MagicMock()
        state.now_playing = None
        container.message_state_manager.get_state = MagicMock(return_value=state)

        bot = MagicMock()
        bot.get_guild = MagicMock(return_value=None)
        bot.get_channel = MagicMock(return_value=None)

        cog = _make_cog(container, bot=bot)
        cog.logger = MagicMock()
        await cog._on_requester_left(42, 999, _track("a"))
        container.playback_service.skip_track.assert_awaited_once_with(42)

    @pytest.mark.asyncio
    async def test_rejoined_dismisses_active_view(self):
        cog = _make_cog()
        view = MagicMock()
        view.dismiss = AsyncMock()
        cog._requester_left_views[42] = view
        await cog._on_requester_rejoined(42, 999)
        view.dismiss.assert_awaited_once()
        assert 42 not in cog._requester_left_views

    @pytest.mark.asyncio
    async def test_rejoined_noop_when_no_view(self):
        cog = _make_cog()
        # No view registered — should not raise
        await cog._on_requester_rejoined(42, 999)


# =============================================================================
# Voice-guard rejection paths on simple commands
# =============================================================================


class TestVoiceGuardRejection:
    @pytest.mark.asyncio
    async def test_stop_voice_guard_fail(self):
        cog = _make_cog()
        await cog.stop.callback(cog, make_interaction(user=make_member(voice=None)))
        cog.container.playback_service.stop_playback.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pause_voice_guard_fail(self):
        cog = _make_cog()
        await cog.pause.callback(cog, make_interaction(user=make_member(voice=None)))
        cog.container.playback_service.pause_playback.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_resume_voice_guard_fail(self):
        cog = _make_cog()
        await cog.resume.callback(cog, make_interaction(user=make_member(voice=None)))
        cog.container.playback_service.resume_playback.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_leave_voice_guard_fail(self):
        cog = _make_cog()
        await cog.leave.callback(cog, make_interaction(user=make_member(voice=None)))
        cog.container.playback_service.cleanup_guild.assert_not_awaited()


# =============================================================================
# /seek branches
# =============================================================================


class TestSeekCommand:
    @pytest.mark.asyncio
    async def test_invalid_timestamp_format(self):
        member, interaction = _interaction_in_voice()
        cog = _make_cog()
        await cog.seek.callback(cog, interaction, timestamp="not-a-time")
        cog.container.playback_service.seek_playback.assert_not_awaited()
        # An error message was sent via response.send_message
        interaction.response.send_message.assert_awaited()

    @pytest.mark.asyncio
    async def test_voice_guard_fail(self):
        cog = _make_cog()
        await cog.seek.callback(
            cog, make_interaction(user=make_member(voice=None)), timestamp="0:30"
        )
        cog.container.playback_service.seek_playback.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("timestamp", ["1:30", "+10m"])
    async def test_seek_from_other_room_is_refused_before_playback(self, timestamp):
        member = make_member()
        member.voice = make_voice_state(channel=make_voice_channel(10, members=[member]))
        interaction = make_interaction(user=member, guild_id=42, bot_voice_channel_id=20)
        cog = _make_cog()

        await cog.seek.callback(cog, interaction, timestamp=timestamp)

        assert "Join my voice channel" in interaction.response.send_message.call_args.args[0]
        interaction.response.defer.assert_not_awaited()
        cog.container.playback_service.seek_relative.assert_not_awaited()
        cog.container.playback_service.seek_playback.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_happy_path_calls_seek_service(self):
        member, interaction = _interaction_in_voice()
        cog = _make_cog()
        await cog.seek.callback(cog, interaction, timestamp="1:30")
        cog.container.playback_service.seek_playback.assert_awaited_once()
        kwargs = cog.container.playback_service.seek_playback.call_args.kwargs
        assert kwargs["start_seconds"] == StartSeconds(value=90)


# =============================================================================
# /playnext branches
# =============================================================================


class TestPlaynextCommand:
    @pytest.mark.asyncio
    async def test_voice_guard_fail(self):
        cog = _make_cog()
        await cog._playnext(make_interaction(user=make_member(voice=None)), query="song")
        cog.container.queue_service.enqueue_next.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_resolver_returns_none(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.audio_resolver.resolve = AsyncMock(return_value=None)
        cog = _make_cog(container)
        await cog._playnext(interaction, query="missing")
        msg = interaction.followup.send.call_args.args[0]
        assert "Couldn't find" in msg

    @pytest.mark.asyncio
    async def test_enqueue_next_failure(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        resolved = _track("rsvd")
        container.audio_resolver.resolve = AsyncMock(return_value=resolved)
        container.queue_service.enqueue_next = AsyncMock(
            return_value=EnqueueFailure(message="queue is full")
        )
        cog = _make_cog(container)
        await cog._playnext(interaction, query="any")
        msg = interaction.followup.send.call_args.args[0]
        assert msg == "queue is full"

    @pytest.mark.asyncio
    async def test_happy_path_sends_up_next(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        resolved = _track("rsvd")
        container.audio_resolver.resolve = AsyncMock(return_value=resolved)
        result = MagicMock(success=True, track=resolved)
        container.queue_service.enqueue_next = AsyncMock(return_value=result)
        sent = MagicMock()
        sent.delete = AsyncMock()
        interaction.followup.send = AsyncMock(return_value=sent)
        cog = _make_cog(container)
        await cog._playnext(interaction, query="any")
        # First positional is the "Up next:" message
        first_call_args = interaction.followup.send.call_args_list[0].args
        assert "Up next" in first_call_args[0]
        # /playnext changes what plays next, so the now-playing "Next Up" must refresh.
        container.message_state_manager.update_next_up.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_swallows_resolver_exception(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.audio_resolver.resolve = AsyncMock(side_effect=RuntimeError("boom"))
        cog = _make_cog(container)
        cog.logger = MagicMock()
        await cog._playnext(interaction, query="any")
        # Generic failure message
        msg = interaction.followup.send.call_args.args[0]
        assert "Command failed" in msg


class TestSeekZeroAndOutcomes:
    @pytest.mark.asyncio
    async def test_zero_timestamp_restarts_current_track(self):
        _, interaction = _interaction_in_voice()
        cog = _make_cog()
        await cog.seek.callback(cog, interaction, timestamp="0")
        cog.container.playback_service.seek_playback.assert_awaited_once_with(
            42, start_seconds=StartSeconds(value=0)
        )
        interaction.followup.send.assert_awaited_once_with("Seeked to **0:00**.", ephemeral=True)

    @pytest.mark.asyncio
    async def test_seek_returns_false_message(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.playback_service.seek_playback = AsyncMock(return_value=False)
        cog = _make_cog(container)
        await cog.seek.callback(cog, interaction, timestamp="0:30")
        msg = interaction.followup.send.call_args.args[0]
        assert "Couldn’t seek" in msg

    @pytest.mark.asyncio
    async def test_seek_success_message(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.playback_service.seek_playback = AsyncMock(return_value=True)
        cog = _make_cog(container)
        await cog.seek.callback(cog, interaction, timestamp="1:30")
        msg = interaction.followup.send.call_args.args[0]
        assert "Seeked to" in msg

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("value", "offset", "target", "display"),
        [
            ("+10m", 600, 795, "13:15"),
            ("+10:00", 600, 795, "13:15"),
            ("-10m", -600, 0, "0:00"),
            ("-10:00", -600, 120, "2:00"),
        ],
    )
    async def test_signed_offset_confirms_actual_position(self, value, offset, target, display):
        _, interaction = _interaction_in_voice()
        cog = _make_cog()
        service = cog.container.playback_service
        service.seek_relative.return_value = target
        await cog.seek.callback(cog, interaction, timestamp=value)
        interaction.response.defer.assert_awaited_once_with(ephemeral=True)
        service.seek_relative.assert_awaited_once_with(42, offset)
        service.seek_playback.assert_not_awaited()
        interaction.followup.send.assert_awaited_once_with(
            f"Seeked to **{display}**.", ephemeral=True
        )

    @pytest.mark.asyncio
    async def test_unavailable_relative_seek_does_not_claim_success(self):
        _, interaction = _interaction_in_voice()
        cog = _make_cog()
        await cog.seek.callback(cog, interaction, timestamp="-10m")
        assert "Couldn’t seek" in interaction.followup.send.call_args.args[0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("timestamp", ["++10", "+1:-10", "-10m30", "+0s", "86401", "-25h"])
    async def test_invalid_seek_does_not_restart_playback(self, timestamp):
        _, interaction = _interaction_in_voice()
        cog = _make_cog()
        await cog.seek.callback(cog, interaction, timestamp=timestamp)
        cog.container.playback_service.seek_relative.assert_not_awaited()
        cog.container.playback_service.seek_playback.assert_not_awaited()
        interaction.response.send_message.assert_awaited_once()


class TestSimpleCommandSuccessMessages:
    @pytest.mark.asyncio
    async def test_stop_success(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.playback_service.stop_playback = AsyncMock(return_value=True)
        cog = _make_cog(container)
        await cog.stop.callback(cog, interaction)
        container.playback_service.stop_playback.assert_awaited_once_with(42)

    @pytest.mark.asyncio
    async def test_pause_success(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.playback_service.pause_playback = AsyncMock(return_value=True)
        cog = _make_cog(container)
        await cog.pause.callback(cog, interaction)
        container.playback_service.pause_playback.assert_awaited_once_with(42)

    @pytest.mark.asyncio
    async def test_resume_success(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.playback_service.resume_playback = AsyncMock(return_value=True)
        cog = _make_cog(container)
        await cog.resume.callback(cog, interaction)
        container.playback_service.resume_playback.assert_awaited_once_with(42)

    @pytest.mark.asyncio
    async def test_leave_success(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.playback_service.cleanup_guild = AsyncMock()
        cog = _make_cog(container)
        await cog.leave.callback(cog, interaction)
        container.playback_service.cleanup_guild.assert_awaited_once_with(42)


# =============================================================================
# /play — timestamp parsing branches
# =============================================================================


class TestPlayCommandTimestamp:
    @pytest.mark.asyncio
    async def test_play_from_other_room_cannot_move_bot_or_enqueue(self):
        member = make_member()
        member.voice = make_voice_state(channel=make_voice_channel(10, members=[member]))
        interaction = make_interaction(
            user=member, guild_id=42, bot_voice_channel_id=20, response_done=True
        )
        cog = _make_cog()

        await cog.play.callback(cog, interaction, query="a song")

        assert "Join my voice channel" in interaction.followup.send.call_args.args[0]
        cog.container.audio_resolver.resolve.assert_not_awaited()
        assert cog.container.voice_adapter.ensure_connected_calls == []

    @pytest.mark.asyncio
    async def test_invalid_timestamp_rejects(self):
        member, interaction = _interaction_in_voice()
        cog = _make_cog()
        await cog.play.callback(cog, interaction, query="some song", timestamp="garbage")
        msg = interaction.response.send_message.call_args.args[0]
        assert "Invalid timestamp" in msg

    @pytest.mark.asyncio
    async def test_valid_timestamp_proceeds_to_execute_play(self):
        member, interaction = _interaction_in_voice()
        cog = _make_cog()
        cog._execute_play = AsyncMock()
        await cog.play.callback(cog, interaction, query="song", timestamp="1:30")
        cog._execute_play.assert_awaited_once()
        # Verify start_seconds was passed
        kwargs = cog._execute_play.call_args.kwargs
        assert kwargs["start_seconds"] is not None
        assert kwargs["start_seconds"].value == 90


# =============================================================================
# _execute_play branches: spotify rejection, external URL extract, playlist
# routing, warmup retry view, voice connect failure
# =============================================================================


class TestExecutePlayBranches:
    @pytest.mark.asyncio
    async def test_no_member_returns(self):
        cog = _make_cog()
        i = make_interaction(has_guild=False)
        await cog._execute_play(i, "any")
        cog.container.queue_service.enqueue.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_user_not_in_voice_returns(self):
        cog = _make_cog()
        i = make_interaction(user=make_member(voice=None))
        await cog._execute_play(i, "any")

    @pytest.mark.asyncio
    async def test_voice_connect_failure_returns(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.voice_adapter = FakeVoiceAdapter(connected=False, connect_succeeds=False)
        cog = _make_cog(container)
        await cog._execute_play(interaction, "any query")
        # Must not have attempted enqueue
        container.queue_service.enqueue.assert_not_awaited()


class TestExecutePlayWarmup:
    @pytest.mark.asyncio
    async def test_warmup_remaining_shows_retry_view(self):
        # Two members in channel so warmup applies
        a = make_member(member_id=1)
        b = make_member(member_id=2)
        channel = make_voice_channel(channel_id=10, members=[a, b])
        a.voice = make_voice_state(channel=channel)
        interaction = make_interaction(user=a)

        container = _container()
        container.voice_warmup_tracker = FakeVoiceWarmupTracker(remaining=20)
        sent = MagicMock()
        interaction.followup.send = AsyncMock(return_value=sent)

        cog = _make_cog(container)
        await cog._execute_play(interaction, "song")

        # The followup should have been called with the warmup message
        msg = interaction.followup.send.call_args.args[0]
        assert "20s" in msg

    @pytest.mark.asyncio
    async def test_spotify_playlist_url_rejected(self):
        member, interaction = _interaction_in_voice()
        cog = _make_cog()
        await cog._execute_play(interaction, "https://open.spotify.com/playlist/abcdef")
        # An ephemeral was sent indicating Spotify isn't supported
        # Guard already responded; the rejection comes via send_ephemeral
        # Since the response is fresh, response.send_message handles it
        sent = interaction.response.send_message.call_args.args[0]
        assert "Spotify" in sent

    @pytest.mark.asyncio
    async def test_playlist_url_routes_to_handle_playlist(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.audio_resolver.is_url = MagicMock(return_value=True)
        container.audio_resolver.is_playlist = MagicMock(return_value=True)
        cog = _make_cog(container)
        cog._handle_playlist = AsyncMock()
        await cog._execute_play(interaction, "https://yt/playlist")
        cog._handle_playlist.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_single_track_routes_to_play_track(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.audio_resolver.is_url = MagicMock(return_value=False)
        container.audio_resolver.is_playlist = MagicMock(return_value=False)
        cog = _make_cog(container)
        cog._play_track = AsyncMock()
        await cog._execute_play(interaction, "some query")
        cog._play_track.assert_awaited_once()


# =============================================================================
# _play_track branches
# =============================================================================


class TestPlayTrack:
    @pytest.mark.asyncio
    async def test_no_guild_returns(self):
        cog = _make_cog()
        i = make_interaction(has_guild=False)
        await cog._play_track(i, "song", channel_id=123)
        cog.container.queue_service.enqueue.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_resolver_returns_none(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.audio_resolver.resolve = AsyncMock(return_value=None)
        cog = _make_cog(container)
        await cog._play_track(interaction, "missing", channel_id=member.voice.channel.id)
        msg = interaction.followup.send.call_args.args[0]
        assert "Couldn't find" in msg

    @pytest.mark.asyncio
    async def test_long_track_vote_intercepts(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.audio_resolver.resolve = AsyncMock(return_value=_track("long"))
        cog = _make_cog(container)
        cog._start_long_track_vote = AsyncMock(return_value=True)
        await cog._play_track(interaction, "any", channel_id=member.voice.channel.id)
        # Should have stopped before enqueue
        container.queue_service.enqueue.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_enqueue_failure_shows_message(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.audio_resolver.resolve = AsyncMock(return_value=_track("song"))
        container.queue_service.enqueue = AsyncMock(
            return_value=EnqueueFailure(message="queue is full")
        )
        cog = _make_cog(container)
        cog._start_long_track_vote = AsyncMock(return_value=False)
        await cog._play_track(interaction, "any", channel_id=member.voice.channel.id)
        msg = interaction.followup.send.call_args.args[0]
        assert msg == "queue is full"

    @pytest.mark.asyncio
    async def test_should_start_starts_playback_and_sends_now_playing(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        resolved = _track("rsvd")
        container.audio_resolver.resolve = AsyncMock(return_value=resolved)
        container.queue_service.enqueue = AsyncMock(
            return_value=MagicMock(success=True, should_start=True, track=resolved, position=0)
        )
        cog = _make_cog(container)
        cog._start_long_track_vote = AsyncMock(return_value=False)
        cog._send_now_playing = AsyncMock()
        cog._send_queued = AsyncMock()
        await cog._play_track(interaction, "any", channel_id=member.voice.channel.id)
        container.playback_service.start_playback.assert_awaited_once()
        cog._send_now_playing.assert_awaited_once()
        cog._send_queued.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_should_start_routes_to_send_queued(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        resolved = _track("rsvd")
        container.audio_resolver.resolve = AsyncMock(return_value=resolved)
        container.queue_service.enqueue = AsyncMock(
            return_value=MagicMock(success=True, should_start=False, track=resolved, position=2)
        )
        cog = _make_cog(container)
        cog._start_long_track_vote = AsyncMock(return_value=False)
        cog._send_now_playing = AsyncMock()
        cog._send_queued = AsyncMock()
        await cog._play_track(interaction, "any", channel_id=member.voice.channel.id)
        cog._send_queued.assert_awaited_once()
        cog._send_now_playing.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_swallows_exception(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.audio_resolver.resolve = AsyncMock(side_effect=RuntimeError("boom"))
        cog = _make_cog(container)
        cog.logger = MagicMock()
        await cog._play_track(interaction, "any", channel_id=member.voice.channel.id)
        msg = interaction.followup.send.call_args.args[0]
        assert "Command failed" in msg


# =============================================================================
# force override
# =============================================================================


class TestForceOverride:
    @pytest.mark.asyncio
    async def test_force_skips_long_track_vote(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.audio_resolver.resolve = AsyncMock(return_value=_track("long"))
        cog = _make_cog(container)
        cog._start_long_track_vote = AsyncMock(return_value=True)
        await cog._play_track(interaction, "any", channel_id=member.voice.channel.id, force=True)
        cog._start_long_track_vote.assert_not_awaited()
        container.queue_service.enqueue.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_force_skips_warmup_wait(self):
        a = make_member(member_id=1)
        b = make_member(member_id=2)
        channel = make_voice_channel(channel_id=10, members=[a, b])
        a.voice = make_voice_state(channel=channel)
        interaction = make_interaction(user=a)

        container = _container()
        container.voice_warmup_tracker = FakeVoiceWarmupTracker(remaining=20)
        container.audio_resolver.is_url = MagicMock(return_value=False)
        container.audio_resolver.is_playlist = MagicMock(return_value=False)
        cog = _make_cog(container)
        cog._play_track = AsyncMock(return_value=True)

        await cog._execute_play(interaction, "song", force=True)

        cog._play_track.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_play_rejects_force_from_non_admin(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.settings.discord.owner_ids = ()
        cog = _make_cog(container)
        cog._execute_play = AsyncMock()

        await cog.play.callback(cog, interaction, "song", force=True)

        cog._execute_play.assert_not_awaited()
        msg = interaction.response.send_message.call_args.args[0]
        assert "Only admins" in msg

    @pytest.mark.asyncio
    async def test_play_forwards_force_from_admin(self):
        admin = make_member(member_id=1, administrator=True)
        admin.voice = make_voice_state(channel=make_voice_channel(channel_id=10, members=[admin]))
        interaction = make_interaction(user=admin)
        container = _container()
        container.settings.discord.owner_ids = ()
        cog = _make_cog(container)
        cog._execute_play = AsyncMock()

        await cog.play.callback(cog, interaction, "song", force=True)

        assert cog._execute_play.call_args.kwargs["force"] is True


# =============================================================================
# _start_long_track_vote
# =============================================================================


class TestStartLongTrackVote:
    @pytest.mark.asyncio
    async def test_short_track_returns_false(self):
        member, interaction = _interaction_in_voice()
        cog = _make_cog()
        result = await cog._start_long_track_vote(
            interaction,
            Track(
                id=TrackId(value="x"),
                title="Short",
                webpage_url="https://yt/x",
                duration_seconds=60,
            ),
        )
        assert result is False

    @pytest.mark.asyncio
    async def test_no_duration_returns_false(self):
        member, interaction = _interaction_in_voice()
        cog = _make_cog()
        result = await cog._start_long_track_vote(
            interaction,
            Track(
                id=TrackId(value="x"),
                title="Unknown",
                webpage_url="https://yt/x",
                duration_seconds=None,
            ),
        )
        assert result is False

    @pytest.mark.asyncio
    async def test_few_listeners_returns_false(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.voice_adapter.get_listeners = AsyncMock(return_value=[1])
        cog = _make_cog(container)
        long_track = Track(
            id=TrackId(value="lt"),
            title="Long",
            webpage_url="https://yt/lt",
            duration_seconds=3600,  # very long
        )
        result = await cog._start_long_track_vote(interaction, long_track)
        assert result is False

    @pytest.mark.asyncio
    async def test_no_channel_id_returns_true_with_error(self):
        member, interaction = _interaction_in_voice()
        interaction.channel_id = None
        container = _container()
        container.voice_adapter.get_listeners = AsyncMock(return_value=[1, 2, 3, 4, 5, 6, 7, 8])
        cog = _make_cog(container)
        long_track = Track(
            id=TrackId(value="lt"),
            title="Long",
            webpage_url="https://yt/lt",
            duration_seconds=3600,
        )
        result = await cog._start_long_track_vote(interaction, long_track)
        assert result is True
        msg = interaction.followup.send.call_args.args[0]
        assert "no channel context" in msg.lower()

    @pytest.mark.asyncio
    async def test_starts_vote_when_channel_messageable(self):
        member, interaction = _interaction_in_voice()
        interaction.channel_id = 555
        container = _container()
        container.voice_adapter.get_listeners = AsyncMock(return_value=[1, 2, 3, 4, 5, 6, 7, 8])
        bot = MagicMock()
        channel = MagicMock(spec=discord.TextChannel)
        channel.send = AsyncMock(return_value=MagicMock())
        bot.get_channel = MagicMock(return_value=channel)
        cog = _make_cog(container, bot=bot)
        long_track = Track(
            id=TrackId(value="lt"),
            title="Long",
            webpage_url="https://yt/lt",
            duration_seconds=3600,
        )
        result = await cog._start_long_track_vote(interaction, long_track)
        assert result is True
        channel.send.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_non_messageable_channel_returns_true_with_error(self):
        member, interaction = _interaction_in_voice()
        interaction.channel_id = 555
        container = _container()
        container.voice_adapter.get_listeners = AsyncMock(return_value=[1, 2, 3, 4, 5, 6, 7, 8])
        bot = MagicMock()
        bot.get_channel = MagicMock(return_value=object())  # not Messageable
        cog = _make_cog(container, bot=bot)
        long_track = Track(
            id=TrackId(value="lt"),
            title="Long",
            webpage_url="https://yt/lt",
            duration_seconds=3600,
        )
        result = await cog._start_long_track_vote(interaction, long_track)
        assert result is True
        msg = interaction.followup.send.call_args.args[0]
        assert "Could not find a channel" in msg


# =============================================================================
# _handle_playlist + _auto_enqueue_youtube_playlist
# =============================================================================


class TestHandlePlaylist:
    @pytest.mark.asyncio
    async def test_empty_preview_message(self):
        from discord_music_player.domain.music.entities import PlaylistPreview

        member, interaction = _interaction_in_voice()
        container = _container()
        container.audio_resolver.preview_playlist = AsyncMock(
            return_value=PlaylistPreview(entries=[], title="Empty")
        )
        cog = _make_cog(container)
        await cog._handle_playlist(interaction, "https://yt/pl")
        container.audio_resolver.preview_playlist.assert_awaited_once_with(
            "https://yt/pl", start=1, count=10
        )
        msg = interaction.followup.send.call_args.args[0]
        assert "empty" in msg.lower()

    @pytest.mark.parametrize(
        ("options", "button", "first", "size", "shuffled"),
        [
            ({}, "Add All", 1, 10, False),
            ({}, "Shuffle All", 1, 10, True),
            ({"start": 11}, None, 11, 10, False),
            ({"shuffle": True}, None, 1, 10, True),
            ({"start": 17, "count": 25}, None, 17, 25, False),
            ({"count": 50}, None, 1, 50, False),
        ],
    )
    async def test_play_imports_only_requested_page(
        self, options, button, first, size, shuffled, monkeypatch
    ):
        from discord_music_player.domain.music.entities import PlaylistEntry, PlaylistPreview

        _, interaction = _interaction_in_voice()
        interaction.response.edit_message = AsyncMock()
        container = _container()
        resolver = container.audio_resolver
        resolver.is_url.return_value = True
        resolver.is_playlist.return_value = True
        entries = [
            PlaylistEntry(title=f"Track {i}", url=f"https://yt/{i}")
            for i in range(first, first + 120)
        ]
        resolver.preview_playlist = AsyncMock(return_value=PlaylistPreview(entries=entries))
        resolver.resolve_many = AsyncMock(
            side_effect=lambda urls: [_track(url.rsplit("/", 1)[-1]) for url in urls]
        )
        monkeypatch.setattr(
            "discord_music_player.utils.playlist_select.random.shuffle", list.reverse
        )
        cog = _make_cog(container)
        url = "https://www.youtube.com/playlist?list=PLexample"
        await cog.play.callback(cog, interaction, query=url, **options)
        resolver.preview_playlist.assert_awaited_once_with(url, start=first, count=size)

        if button:
            resolver.resolve_many.assert_not_awaited()
            preview = interaction.followup.send.await_args.kwargs
            rows = [line for field in preview["embed"].fields for line in field.value.splitlines()]
            assert len(rows) == size
            assert all(entry.title in row for entry, row in zip(entries[:size], rows, strict=True))
            control = next(
                item
                for item in preview["view"].children
                if isinstance(item, discord.ui.Button) and item.label == button
            )
            await control.callback(interaction)

        selected = entries[:size]
        if shuffled:
            selected.reverse()
        resolver.resolve_many.assert_awaited_once_with([entry.url for entry in selected])
        tracks = container.queue_service.enqueue_batch.await_args.kwargs["tracks"]
        assert [track.webpage_url for track in tracks] == [entry.url for entry in selected]


class TestAutoEnqueueYouTubePlaylist:
    @pytest.mark.asyncio
    async def test_empty_selection_warns_about_start_offset(self):
        from discord_music_player.domain.music.entities import PlaylistPreview

        member, interaction = _interaction_in_voice()
        container = _container()
        cog = _make_cog(container)
        container.audio_resolver.preview_playlist = AsyncMock(
            return_value=PlaylistPreview(entries=[])
        )
        await cog._handle_playlist(interaction, "https://yt/pl", start=999)
        container.audio_resolver.preview_playlist.assert_awaited_once_with(
            "https://yt/pl", start=999, count=10
        )
        assert "position 999" in interaction.followup.send.call_args.args[0]

    @pytest.mark.asyncio
    async def test_success_routes_to_finalize_playlist_import(self):
        from discord_music_player.domain.music.entities import (
            PlaylistEntry,
            PlaylistPreview,
        )

        member, interaction = _interaction_in_voice()
        container = _container()
        cog = _make_cog(container)
        cog._finalize_playlist_import = AsyncMock()

        preview = PlaylistPreview(
            entries=[PlaylistEntry(title=f"E{i}", url=f"https://yt/e{i}") for i in range(3)],
            title="Mix",
        )
        await cog._auto_enqueue_youtube_playlist(
            interaction, preview=preview, count=2, start=1, shuffle=False
        )
        cog._finalize_playlist_import.assert_awaited_once()


# =============================================================================
# _finalize_playlist_import
# =============================================================================


class TestFinalizePlaylistImport:
    @pytest.mark.asyncio
    async def test_no_resolved_tracks(self):
        member, interaction = _interaction_in_voice()
        container = _container()
        container.audio_resolver.resolve_many = AsyncMock(return_value=[])
        cog = _make_cog(container)
        await cog._finalize_playlist_import(
            interaction,
            resolver_queries=["https://yt/a", "https://yt/b"],
            source_label="Test",
            suggested_name="test",
        )
        msg = interaction.followup.send.call_args.args[0]
        assert "Couldn't resolve" in msg

    @pytest.mark.asyncio
    async def test_zero_enqueued_skips_save_prompt(self):
        member, interaction = _interaction_in_voice()
        tracks = [_track("a"), _track("b")]
        container = _container()
        container.audio_resolver.resolve_many = AsyncMock(return_value=tracks)
        cog = _make_cog(container)
        cog.enqueue_and_start = AsyncMock(return_value=BatchEnqueueResult())
        await cog._finalize_playlist_import(
            interaction,
            resolver_queries=["https://yt/a", "https://yt/b"],
            source_label="Test",
            suggested_name="test",
        )
        # Two followup.send calls: status, "Queued 0/2"; no save-prompt
        assert interaction.followup.send.await_count == 1

    @pytest.mark.asyncio
    async def test_saved_import_contains_only_tracks_accepted_by_queue(
        self, session_repository, saved_queue_repository
    ):
        from discord_music_player.application.services.queue_service import QueueApplicationService

        member, interaction = _interaction_in_voice()
        member.display_name = "Listener"
        tracks = [_track("a"), _track("a"), _track("c")]
        container = _container(
            queue_service=QueueApplicationService(session_repository=session_repository),
            session_repository=session_repository,
            saved_queue_repository=saved_queue_repository,
        )
        container.audio_resolver.resolve_many = AsyncMock(return_value=tracks)
        interaction.followup.send = AsyncMock(return_value=AsyncMock())
        interaction.response.send_modal = AsyncMock()
        cog = _make_cog(container)
        await cog._finalize_playlist_import(
            interaction,
            resolver_queries=[track.webpage_url for track in tracks],
            source_label="Test",
            suggested_name="test-pl",
        )
        assert "2/3" in interaction.followup.send.await_args_list[0].args[0]
        view = interaction.followup.send.await_args.kwargs["view"]
        await view.save_button.callback(interaction)
        modal = interaction.response.send_modal.await_args.args[0]
        modal.name_input._refresh_state(interaction, {"value": "test-pl"})
        await modal.on_submit(interaction)

        saved = await saved_queue_repository.get(interaction.guild.id, "test-pl")
        assert saved is not None
        assert [track.id.value for track in saved.to_tracks()] == ["a", "c"]


# =============================================================================
# _send_queued
# =============================================================================


class TestSendQueued:
    @pytest.mark.asyncio
    async def test_sends_queued_message_and_tracks(self):
        member, interaction = _interaction_in_voice()
        interaction.channel_id = 555
        container = _container()
        msm = container.message_state_manager
        msm.track_queued = MagicMock()
        msm.update_next_up = AsyncMock()

        sent = MagicMock()
        sent.id = 9001
        sent.delete = AsyncMock()
        interaction.followup.send = AsyncMock(return_value=sent)

        # Session that exposes peek
        session = MagicMock()
        session.peek = MagicMock(return_value=None)
        container.session_repository.get = AsyncMock(return_value=session)

        cog = _make_cog(container)
        await cog._send_queued(interaction, _track("q"))

        msm.track_queued.assert_called_once()
        msm.update_next_up.assert_awaited_once()


# =============================================================================
# extract_listening_query — Spotify + Apple Music + nothing
# =============================================================================


class TestExtractListeningQuery:
    def test_returns_none_for_user_without_member_attrs(self):
        # discord.User has no .activities, treated as no-activity
        user = MagicMock(spec=discord.User)
        assert extract_listening_query(user) is None

    def test_returns_none_for_member_with_no_activities(self):
        member = MagicMock(spec=discord.Member)
        member.activities = []
        assert extract_listening_query(member) is None

    def test_extracts_from_spotify_typed_activity(self):
        spotify = MagicMock(spec=discord.Spotify)
        spotify.type = discord.ActivityType.listening
        spotify.title = "Song Title"
        spotify.artist = "Artist Name"
        spotify.album = "Album"
        spotify.track_id = "track123"

        member = MagicMock(spec=discord.Member)
        member.activities = [spotify]

        assert extract_listening_query(member) == "Artist Name - Song Title"

    def test_extracts_from_apple_music_generic_activity_by_app_id(self):
        apple = MagicMock(spec=discord.Activity)
        apple.type = discord.ActivityType.listening
        apple.application_id = APPLE_MUSIC_APP_ID
        apple.name = "Apple Music"
        apple.details = "Spent A Quarter Ticket (Intro)"
        apple.state = "Bally Baby & Hoodrich Keem"

        member = MagicMock(spec=discord.Member)
        member.activities = [apple]

        assert (
            extract_listening_query(member)
            == "Bally Baby & Hoodrich Keem - Spent A Quarter Ticket (Intro)"
        )

    def test_extracts_from_spotify_generic_activity_by_app_id(self):
        spotify = MagicMock(spec=discord.Activity)
        spotify.type = discord.ActivityType.listening
        spotify.application_id = SPOTIFY_APP_ID
        spotify.name = "Spotify"
        spotify.details = "Song Title"
        spotify.state = "Artist Name"

        member = MagicMock(spec=discord.Member)
        member.activities = [spotify]

        assert extract_listening_query(member) == "Artist Name - Song Title"

    def test_extracts_from_spotify_generic_activity_by_name(self):
        spotify = MagicMock(spec=discord.Activity)
        spotify.type = discord.ActivityType.listening
        spotify.application_id = None
        spotify.name = "Spotify"
        spotify.details = "Song Title"
        spotify.state = "Artist Name"

        member = MagicMock(spec=discord.Member)
        member.activities = [spotify]

        assert extract_listening_query(member) == "Artist Name - Song Title"

    def test_extracts_apple_music_when_app_id_missing_but_name_matches(self):
        # app_id can be None for some integrations — fall back to name match
        apple = MagicMock(spec=discord.Activity)
        apple.type = discord.ActivityType.listening
        apple.application_id = None
        apple.name = "Apple Music"
        apple.details = "Track"
        apple.state = "Artist"

        member = MagicMock(spec=discord.Member)
        member.activities = [apple]

        assert extract_listening_query(member) == "Artist - Track"

    def test_skips_non_listening_activities(self):
        playing = MagicMock(spec=discord.Activity)
        playing.type = discord.ActivityType.playing
        playing.application_id = APPLE_MUSIC_APP_ID
        playing.name = "Apple Music"
        playing.details = "Track"
        playing.state = "Artist"

        member = MagicMock(spec=discord.Member)
        member.activities = [playing]

        assert extract_listening_query(member) is None

    def test_skips_listening_activity_from_other_apps(self):
        other = MagicMock(spec=discord.Activity)
        other.type = discord.ActivityType.listening
        other.application_id = 9999
        other.name = "SomeOtherMusicApp"
        other.details = "Track"
        other.state = "Artist"

        member = MagicMock(spec=discord.Member)
        member.activities = [other]

        assert extract_listening_query(member) is None

    def test_picks_first_recognised_among_many(self):
        custom = MagicMock(spec=discord.CustomActivity)
        custom.type = discord.ActivityType.custom
        custom.name = None
        custom.emoji = None
        spotify = MagicMock(spec=discord.Spotify)
        spotify.type = discord.ActivityType.listening
        spotify.title = "Spot Title"
        spotify.artist = "Spot Artist"
        spotify.album = "Spot Album"
        spotify.track_id = "spot123"

        member = MagicMock(spec=discord.Member)
        member.activities = [custom, spotify]

        assert extract_listening_query(member) == "Spot Artist - Spot Title"
