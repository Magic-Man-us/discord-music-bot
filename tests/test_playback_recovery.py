from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from conftest import StubAudioResolver, StubHistoryRepo, StubVoiceAdapter

from discord_music_player.application.services import playback_service
from discord_music_player.application.services.playback_service import PlaybackApplicationService
from discord_music_player.domain.music import entities
from discord_music_player.domain.music.entities import Track
from discord_music_player.domain.music.wrappers import StartSeconds, TrackId
from discord_music_player.infrastructure.persistence.database import Database
from discord_music_player.infrastructure.persistence.repositories.session_repository import (
    SQLiteSessionRepository,
)


def track(name):
    return Track(
        id=TrackId(value=name),
        title=name,
        webpage_url=f"https://example.com/{name}",
        stream_url=f"https://stream.example.com/{name}",
        duration_seconds=180,
    )


def service(repo, voice, resolver, history):
    return PlaybackApplicationService(
        session_repository=repo,
        history_repository=history,
        voice_adapter=voice,
        audio_resolver=resolver,
    )


@pytest.mark.parametrize("paused", [False, True])
async def test_recovery_after_48_hours_and_failed_attempt(tmp_path, monkeypatch, paused):
    now = datetime(2026, 11, 1, tzinfo=UTC)
    monkeypatch.setattr(entities, "utcnow", lambda: now)
    monkeypatch.setattr(playback_service, "utcnow", lambda: now)
    path = tmp_path / "recover.db"
    db = Database(str(path))
    await db.initialize()
    history = StubHistoryRepo()
    try:
        repo = SQLiteSessionRepository(db)
        voice = StubVoiceAdapter()
        voice.channel_id = 53
        original = service(repo, voice, StubAudioResolver(), history)
        session = await repo.get_or_create(1)
        session.enqueue(track("current"))
        session.enqueue(track("queued"))
        await repo.save(session)
        assert await original.start_playback(1, start_seconds=StartSeconds(value=30))
        assert (await repo.get(1)).playback_channel_id == 53
        now += timedelta(seconds=13)
        if paused:
            assert await original.pause_playback(1)
            now += timedelta(hours=1)
        assert await original.checkpoint_playback(1, 53)
        expected = await repo.get(1)
        assert expected.elapsed_seconds == 43
    finally:
        await db.close()

    now += timedelta(hours=48)
    db = Database(str(path))
    await db.initialize()
    try:
        repo = SQLiteSessionRepository(db)
        assert await repo.cleanup_stale(older_than=now) == 0
        voice = StubVoiceAdapter()
        voice.channel_id = None
        resolver = StubAudioResolver()
        recovered = service(repo, voice, resolver, history)
        assert not await recovered.recover_playback(expected)
        stored = await repo.get(1)
        assert stored.elapsed_seconds == 43
        assert stored.recovery_identity == expected.recovery_identity
        assert stored.current_track.title == "current"
        assert [entry.title for entry in stored.queue] == ["queued"]

        async def resolve_and_enqueue(url):
            updated = await repo.get(1)
            updated.enqueue(track("new"))
            await repo.save(updated)
            return track("fresh")

        resolver.resolve = resolve_and_enqueue
        now += timedelta(hours=1)
        assert await recovered.recover_playback(expected)
        assert voice.channel_id == 53
        assert len(voice.play_calls) == 1
        assert voice.play_calls[0][2].value == 43
        assert voice.play_calls[0][1].stream_url == track("fresh").stream_url
        assert voice.is_paused(1) == paused
        assert len(history.plays) == 1

        now += timedelta(seconds=3)
        result = await repo.get(1)
        assert result.elapsed_seconds == (43 if paused else 46)
        assert result.playback_checkpoint_at is None
        assert [entry.title for entry in result.queue] == ["queued", "new"]
        assert all(entry.stream_url is None for entry in result.queue)
        assert not await recovered.recover_playback(expected)
        assert len(voice.play_calls) == 1
    finally:
        await db.close()


async def test_crash_recovery_rejects_changed_channel_and_newer_user_action(tmp_path, monkeypatch):
    now = datetime(2026, 11, 1, tzinfo=UTC)
    monkeypatch.setattr(entities, "utcnow", lambda: now)
    db = Database(str(tmp_path / "crash.db"))
    await db.initialize()
    try:
        repo = SQLiteSessionRepository(db)
        voice = StubVoiceAdapter()
        resolver = StubAudioResolver(resolved_track=track("current"))
        playback = service(repo, voice, resolver, StubHistoryRepo())
        session = await repo.get_or_create(1)
        session.enqueue(track("current"))
        await repo.save(session)
        await playback.start_playback(1, start_seconds=StartSeconds(value=30))
        expected = await repo.get(1)
        now += timedelta(days=3)
        await voice.stop(1)
        voice.channel_id = 999
        voice.ensure_connected = AsyncMock(return_value=False)
        assert not await playback.recover_playback(expected)
        voice.ensure_connected.assert_not_awaited()
        voice.channel_id = None
        assert not await playback.recover_playback(expected)
        stored = await repo.get(1)
        assert stored.elapsed_seconds == 30
        assert stored.playback_checkpoint_at == expected.last_activity
        assert stored.recovery_identity == expected.recovery_identity
        await playback.stop_playback(1)
        assert not await playback.recover_playback(expected)
        assert voice.ensure_connected.await_count == 1
    finally:
        await db.close()


@pytest.mark.parametrize("failure", ["pause", "write"])
async def test_recovery_after_audio_start_failure_retains_paused_checkpoint(
    tmp_path, monkeypatch, failure
):
    db = Database(str(tmp_path / "interrupted.db"))
    await db.initialize()
    try:
        repo = SQLiteSessionRepository(db)
        history = StubHistoryRepo()
        voice = StubVoiceAdapter()
        playback = service(repo, voice, StubAudioResolver(resolved_track=track("current")), history)
        session = await repo.get_or_create(1)
        session.enqueue(track("current"))
        await repo.save(session)
        await playback.start_playback(1, start_seconds=StartSeconds(value=60))
        assert await playback.pause_playback(1)
        assert await playback.checkpoint_playback(1, 10)
        expected = await repo.get(1)
        await voice.stop(1)
        with monkeypatch.context() as patch:
            if failure == "pause":
                patch.setattr(voice, "pause", AsyncMock(return_value=False))
                assert not await playback.recover_playback(expected)
            else:
                patch.setattr(
                    repo, "save_recovery_state", AsyncMock(side_effect=OSError("disk full"))
                )
                with pytest.raises(OSError, match="disk full"):
                    await playback.recover_playback(expected)
        assert not voice.is_playing(1) and not voice.is_paused(1)
        stored = await repo.get(1)
        assert stored.playback_checkpoint_at == expected.playback_checkpoint_at
        assert stored.elapsed_seconds == expected.elapsed_seconds == 60
        assert await playback.recover_playback(expected)
        assert voice.is_paused(1)
        assert len(history.plays) == 1
    finally:
        await db.close()
