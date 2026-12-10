import asyncio
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from conftest import (
    FakeContainer,
    FakeVoiceWarmupTracker,
    StubVoiceAdapter,
    make_interaction,
    make_member,
    make_voice_channel,
    make_voice_state,
)

from discord_music_player.application.services.playback_service import PlaybackApplicationService
from discord_music_player.application.services.queue_service import QueueApplicationService
from discord_music_player.infrastructure.discord.cogs.playback_cog import PlaybackCog


class GuildVoiceAdapter(StubVoiceAdapter):
    def __init__(self, guild, *, play_returns):
        super().__init__(play_returns=play_returns)
        self.guild = guild
        self.connected_to = []

    def is_connected(self, guild_id):
        return self.guild.voice_client is not None

    def get_current_channel_id(self, guild_id):
        client = self.guild.voice_client
        return client.channel.id if client is not None else None

    async def disconnect(self, guild_id):
        self.guild.voice_client = None
        return await super().disconnect(guild_id)

    async def ensure_connected(self, guild_id, channel_id):
        self.connected_to.append(channel_id)
        self.guild.voice_client = MagicMock(spec=discord.VoiceClient)
        self.guild.voice_client.channel = make_voice_channel(channel_id)
        return True

    async def play(self, guild_id, track, *, start_seconds=None):
        if not self.is_connected(guild_id):
            return False
        return await super().play(guild_id, track, start_seconds=start_seconds)


@pytest.mark.parametrize(
    "outcome", ["reconnected", "audio_failure", "requester_moved", "bot_moved"]
)
async def test_first_play_after_idle_disconnect_during_resolution(
    session_repository, history_repository, sample_track, outcome
):
    room = make_voice_channel(10)
    other_room = make_voice_channel(20)
    member = make_member(voice=make_voice_state(room))
    member.display_name = "Listener"
    room.members = [member]
    interaction = make_interaction(user=member, response_done=True)
    guild = interaction.guild
    guild.get_member.return_value = member
    guild.get_channel.side_effect = {room.id: room, other_room.id: other_room}.get
    voice = GuildVoiceAdapter(guild, play_returns=outcome != "audio_failure")

    resolving, resolved = asyncio.Event(), asyncio.Event()

    async def resolve(query):
        resolving.set()
        await resolved.wait()
        return sample_track

    resolver = MagicMock()
    resolver.is_url.return_value = False
    resolver.resolve = AsyncMock(side_effect=resolve)
    playback = PlaybackApplicationService(
        session_repository=session_repository,
        history_repository=history_repository,
        voice_adapter=voice,
        audio_resolver=resolver,
    )
    container = FakeContainer(
        queue_service=QueueApplicationService(session_repository=session_repository),
        playback_service=playback,
        voice_adapter=voice,
        audio_resolver=resolver,
        voice_warmup_tracker=FakeVoiceWarmupTracker(),
        message_state_manager=MagicMock(),
    )
    container.message_state_manager.get_state.return_value.now_playing = None
    cog = PlaybackCog(interaction.client, container)
    cog._send_now_playing = AsyncMock()

    async with asyncio.timeout(5):
        request = asyncio.create_task(cog.play.callback(cog, interaction, "my song"))
        try:
            await resolving.wait()
            assert await playback.cleanup_guild(guild.id, only_if_idle=True)
            assert guild.voice_client is None
            if outcome == "requester_moved":
                member.voice = make_voice_state(other_room)
            elif outcome == "bot_moved":
                guild.voice_client = MagicMock(spec=discord.VoiceClient)
                guild.voice_client.channel = other_room
        finally:
            resolved.set()
            await request

    if outcome == "reconnected":
        assert voice.connected_to == [room.id]
        assert voice.is_playing(guild.id)
        stored = await session_repository.get(guild.id)
        assert stored.is_playing
        assert stored.current_track.title == sample_track.title
        cog._send_now_playing.assert_awaited_once()
    else:
        cog._send_now_playing.assert_not_awaited()
        interaction.followup.send.assert_awaited()
        assert not voice.is_playing(guild.id)
        if outcome == "audio_failure":
            assert voice.play_calls
            container.message_state_manager.clear_now_playing_reservation.assert_called_with(
                guild.id
            )
        else:
            assert not voice.connected_to
            assert not voice.play_calls
