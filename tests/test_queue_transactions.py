import asyncio

import pytest
from conftest import StubAudioResolver, StubHistoryRepo, StubVoiceAdapter

from discord_music_player.application.services.playback_service import PlaybackApplicationService
from discord_music_player.application.services.queue_service import QueueApplicationService
from discord_music_player.domain.music.entities import Track
from discord_music_player.domain.music.wrappers import TrackId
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
    )


@pytest.fixture(params=["file", "memory"])
async def database(tmp_path, request):
    db = Database(":memory:" if request.param == "memory" else str(tmp_path / "music.db"))
    await db.initialize()
    try:
        yield db
    finally:
        await db.close()


async def test_concurrent_batches_and_removal_preserve_accepted_tracks(database):
    repo = SQLiteSessionRepository(database)
    queue = QueueApplicationService(session_repository=repo)
    await queue.enqueue_batch(1, [track("seed")], 42, "Alice")
    names = [f"track-{i}" for i in range(8)]
    # Independent service instances share only the database file.
    batches = [
        QueueApplicationService(session_repository=SQLiteSessionRepository(database)).enqueue_batch(
            1, [track(name)], 42, "Alice"
        )
        for name in names
    ]
    removed, *results = await asyncio.gather(queue.remove(1, 0), *batches)
    assert removed.title == "seed"
    assert all(result.enqueued == 1 for result in results)
    assert sorted(item.title for item in (await repo.get(1)).queue) == sorted(names)


async def test_skip_sees_track_enqueued_while_voice_stop_is_pending(database):
    repo = SQLiteSessionRepository(database)
    queue = QueueApplicationService(session_repository=SQLiteSessionRepository(database))
    session = await repo.get_or_create(1)
    session.start_playback(track("previous"))
    await repo.save(session)

    stopping, release = asyncio.Event(), asyncio.Event()

    class SlowStop(StubVoiceAdapter):
        async def stop(self, guild_id):
            stopping.set()
            await release.wait()
            await super().stop(guild_id)

    player = PlaybackApplicationService(
        session_repository=repo,
        voice_adapter=SlowStop(),
        audio_resolver=StubAudioResolver(),
        history_repository=StubHistoryRepo(),
    )
    skip = asyncio.create_task(player.skip_track(1))
    try:
        await asyncio.wait_for(stopping.wait(), timeout=5)
        result = await queue.enqueue_batch(1, [track("accepted")], 42, "Alice")
        assert result.enqueued == 1
    finally:
        release.set()
        await skip
    current = await repo.get(1)
    assert current.current_track.title == "accepted"
    assert current.queue == []


async def test_failed_session_transaction_rolls_back_before_retry(database):
    repo = SQLiteSessionRepository(database)
    with pytest.raises(RuntimeError, match="abort"):
        async with repo.write() as sessions:
            session = await sessions.get_or_create(1)
            session.enqueue(track("uncommitted"))
            await sessions.save(session)
            raise RuntimeError("abort")

    assert await repo.get(1) is None
    queue = QueueApplicationService(session_repository=repo)
    await queue.enqueue_batch(1, [track("retry")], 42, "Alice")
    assert [item.title for item in (await repo.get(1)).queue] == ["retry"]


async def test_delete_if_empty_preserves_pending_and_current_tracks(database):
    repo = SQLiteSessionRepository(database)
    assert await repo.delete_if_empty(1)
    async with repo.write() as sessions:
        session = await sessions.get_or_create(1)
        session.enqueue(track("pending"))
        await sessions.save(session)
    assert not await repo.delete_if_empty(1)
    async with repo.write() as sessions:
        session = await sessions.get(1)
        session.set_current_track(session.dequeue())
        await sessions.save(session)
    assert not await repo.delete_if_empty(1)
    async with repo.write() as sessions:
        session = await sessions.get(1)
        session.set_current_track(None)
        await sessions.save(session)
    assert await repo.delete_if_empty(1)
    assert await repo.get(1) is None


async def test_competing_batches_create_session_and_admit_duplicate_once(database):
    async def enqueue_same_track():
        repo = SQLiteSessionRepository(database)
        service = QueueApplicationService(session_repository=repo)
        return await service.enqueue_batch(1, [track("same")], 42, "Alice")

    results = await asyncio.gather(*(enqueue_same_track() for _ in range(5)))
    assert sum(result.enqueued for result in results) == 1
    session = await SQLiteSessionRepository(database).get(1)
    assert [item.title for item in session.queue] == ["same"]
