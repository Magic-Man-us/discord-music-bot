"""Slash-command cog for core playback: play, pause, resume, stop, leave."""

from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from ....application.services.queue_models import EnqueueFailure
from ....domain.music.entities import PlaylistPreview, Track
from ....domain.shared.constants import AudioConstants, PlaylistConstants, UIConstants
from ....domain.shared.types import (
    ChannelIdField,
    DiscordSnowflake,
    HttpUrlStr,
    PlaylistImportCount,
    PlaylistStartIndex,
)
from ....utils.reply import (
    extract_youtube_timestamp,
    format_duration,
    parse_seek_offset,
    parse_timestamp,
    truncate,
)
from ..guards.voice_guards import (
    can_force_skip,
    ensure_dj_role,
    ensure_user_in_voice_and_warm,
    ensure_voice,
    get_playback_member,
    is_solo_in_channel,
    send_ephemeral,
)
from ..services.embed_builder import (
    build_now_playing_embed,
    format_now_playing_line,
    format_queued_line,
)
from .base_cog import BaseCog

if TYPE_CHECKING:
    from ....config.container import Container
    from ....domain.music.wrappers import StartSeconds
    from ....domain.shared.events import TrackStartedPlaying
    from ....utils.playlist_select import PlaylistSlice
    from ..views.requester_left_view import RequesterLeftView


def _suggest_save_name(raw: str | None, source_label: str) -> str:
    """Pre-filled Modal name. Falls back to source label when remote title is missing."""
    if raw:
        cleaned = raw.strip().lower()
        if cleaned:
            return cleaned
    return source_label.lower().replace(" ", "-")


def _format_slice_status(
    source_label: str,
    info: PlaylistSlice,
    count_override: PlaylistImportCount | None,
) -> str:
    """Render the "Queueing … from <source>" status message for an import."""
    parts = [f"Queueing **{info.kept}** of **{info.total}** tracks from {source_label}"]
    if info.start > 1:
        parts.append(f"starting at #{info.start}")
    if info.shuffled:
        parts.append("(shuffled)")
    status = ", ".join(parts)
    if count_override is None and info.truncated > 0:
        status += (
            f". Default — pass `count:` up to "
            f"{PlaylistConstants.MAX_PLAYLIST_TRACKS} to queue more."
        )
    else:
        status += "."
    return status + " Resolving on YouTube…"


class PlaybackCog(BaseCog):
    def __init__(self, bot: commands.Bot, container: Container) -> None:
        super().__init__(bot, container)
        self._requester_left_views: dict[DiscordSnowflake, RequesterLeftView] = {}
        from ....domain.shared.events import get_event_bus

        self._event_bus = get_event_bus()

    async def cog_load(self) -> None:
        self.container.playback_service.set_track_finished_callback(self._on_track_finished)
        self.container.follow_mode.set_next_track_queued_callback(
            self._on_follow_mode_next_track_queued
        )
        auto_skip = self.container.auto_skip_on_requester_leave
        auto_skip.set_on_requester_left_callback(self._on_requester_left)
        auto_skip.set_on_requester_rejoined_callback(self._on_requester_rejoined)
        from ....domain.shared.events import TrackStartedPlaying

        self._event_bus.subscribe(TrackStartedPlaying, self._on_track_started_auto_post)

    async def cog_unload(self) -> None:
        self.container.playback_service.set_track_finished_callback(None)
        self.container.follow_mode.set_next_track_queued_callback(None)
        auto_skip = self.container.auto_skip_on_requester_leave
        auto_skip.set_on_requester_left_callback(None)
        auto_skip.set_on_requester_rejoined_callback(None)
        self.container.message_state_manager.clear_all()
        from ....domain.shared.events import TrackStartedPlaying

        self._event_bus.unsubscribe(TrackStartedPlaying, self._on_track_started_auto_post)

    # ─────────────────────────────────────────────────────────────────
    # Play
    # ─────────────────────────────────────────────────────────────────

    @app_commands.command(
        name="play",
        description="Play a song — paste a YouTube link or type a song.",
    )
    @app_commands.guild_only()
    @app_commands.describe(
        query="YouTube URL or search query",
        timestamp='Start position within a single track (e.g. "1:30" or "90")',
        count=(
            "How many tracks to import from a playlist "
            f"(default {PlaylistConstants.EXTERNAL_PLAYLIST_DEFAULT_COUNT}, "
            f"max {PlaylistConstants.MAX_PLAYLIST_TRACKS})"
        ),
        start="1-based position in the playlist to start importing from",
        shuffle="Randomise the selected tracks before queuing",
        force="Admins only — skip the warmup wait and the long-track vote",
        when="Where to put it: end of the queue (default) or right after the current track",
    )
    @app_commands.choices(
        when=[
            app_commands.Choice(name="end of queue", value="end"),
            app_commands.Choice(name="next", value="next"),
        ]
    )
    async def play(
        self,
        interaction: discord.Interaction,
        query: str,
        timestamp: str | None = None,
        count: app_commands.Range[int, 1, PlaylistConstants.MAX_PLAYLIST_TRACKS] | None = None,
        start: app_commands.Range[int, 1, 1000] | None = None,
        shuffle: bool = False,
        when: app_commands.Choice[str] | None = None,
        force: bool = False,
    ) -> None:
        from ....domain.music.wrappers import StartSeconds

        if force and not self._can_force(interaction):
            await interaction.response.send_message("Only admins can use `force`.", ephemeral=True)
            return

        if when is not None and when.value == "next":
            await self._playnext(interaction, query)
            return

        raw_seconds: int | None = None
        if timestamp is not None:
            raw_seconds = parse_timestamp(timestamp)
            if raw_seconds is None:
                await interaction.response.send_message(
                    "Invalid timestamp format. Use `1:30`, `1:30:00`, or seconds like `90`.",
                    ephemeral=True,
                )
                return
        else:
            raw_seconds = extract_youtube_timestamp(query)

        seek = StartSeconds.from_optional(raw_seconds)

        await interaction.response.defer()

        await self._execute_play(
            interaction,
            query,
            start_seconds=seek,
            count=count,
            start=start,
            shuffle=shuffle,
            force=force,
        )

    def _can_force(self, interaction: discord.Interaction) -> bool:
        user = interaction.user
        return isinstance(user, discord.Member) and can_force_skip(
            user, self.container.settings.discord.owner_ids
        )

    async def _ensure_voice_ready(
        self,
        interaction: discord.Interaction,
    ) -> discord.Member | None:
        """Validate voice state, warmup, and connection. Returns member or None on failure."""
        if not await ensure_voice(
            interaction, self.container.voice_warmup_tracker, self.container.voice_adapter
        ):
            return None
        assert isinstance(interaction.user, discord.Member)
        return interaction.user

    async def _execute_play(
        self,
        interaction: discord.Interaction,
        query: str,
        *,
        start_seconds: StartSeconds | None = None,
        count: PlaylistImportCount | None = None,
        start: PlaylistStartIndex | None = None,
        shuffle: bool = False,
        force: bool = False,
    ) -> bool:
        """Full play flow: voice checks, warmup with retry view, connect, play.

        Expects the interaction to already be deferred.

        ``count``, ``start``, and ``shuffle`` only apply when ``query`` is a
        playlist URL (Apple Music or YouTube). They are ignored for single
        tracks and search queries.

        ``force`` is admin-gated by the caller and bypasses the warmup wait and
        the long-track vote.
        """
        member = await get_playback_member(interaction, allow_disconnected=True)
        if member is None:
            return False
        assert (
            interaction.guild is not None
            and member.voice is not None
            and member.voice.channel is not None
        )

        if not force and not is_solo_in_channel(member):
            remaining = self.container.voice_warmup_tracker.remaining_seconds(
                guild_id=interaction.guild.id,
                user_id=member.id,
            )
            if remaining > 0:
                from ..views.warmup_retry_view import WarmupRetryState, WarmupRetryView

                async def _replay(retry_interaction: discord.Interaction) -> None:
                    await self._execute_play(
                        retry_interaction,
                        query,
                        start_seconds=start_seconds,
                        count=count,
                        start=start,
                        shuffle=shuffle,
                    )

                view = WarmupRetryView(
                    WarmupRetryState(
                        remaining_seconds=remaining,
                        query=query,
                        replay=_replay,
                    )
                )
                msg = await interaction.followup.send(
                    (
                        "You must be in the voice channel for "
                        f"{remaining}s before you can use commands."
                    ),
                    view=view,
                    ephemeral=True,
                    wait=True,
                )
                view.set_message(msg)
                return False

        voice_adapter = self.container.voice_adapter
        channel_id = member.voice.channel.id

        if not voice_adapter.is_connected(interaction.guild.id):
            success = await voice_adapter.ensure_connected(interaction.guild.id, channel_id)
            if not success:
                await send_ephemeral(interaction, "I couldn't join your voice channel.")
                return False

        # Apple Music playlist / album → expand to N YouTube searches and
        # batch-enqueue. Spotify playlists stay unsupported for now.
        from ....utils.url_extractor import (
            is_apple_music_url,
            is_external_music_url,
            is_spotify_playlist_url,
        )

        if is_spotify_playlist_url(query):
            await send_ephemeral(
                interaction,
                "Spotify playlists aren't supported (no public scraping API). "
                "Paste individual track URLs or use a YouTube playlist link.",
            )
            return False

        if is_apple_music_url(query):
            handled = await self._handle_apple_music_url(
                interaction,
                query,
                count_override=count,
                start=start,
                shuffle=shuffle,
            )
            if handled:
                return True
            # Not handled (e.g. song URL) → fall through to single-track search.

        if is_external_music_url(query):
            from ....utils.url_extractor import extract_search_query_from_url

            search_query = await extract_search_query_from_url(query)
            if search_query:
                self.logger.info("Resolved external URL to search query: %s", search_query)
                query = search_query
            else:
                await send_ephemeral(
                    interaction,
                    "Couldn't extract track info from that URL. Try pasting the song name instead.",
                )
                return False

        # Detect playlist URLs and show selection UI
        resolver = self.container.audio_resolver
        if resolver.is_url(query) and resolver.is_playlist(query):
            await self._handle_playlist(
                interaction, query, count=count, start=start, shuffle=shuffle
            )
            return True

        return await self._play_track(
            interaction, query, channel_id=channel_id, start_seconds=start_seconds, force=force
        )

    async def _handle_apple_music_url(
        self,
        interaction: discord.Interaction,
        url: str,
        *,
        count_override: PlaylistImportCount | None,
        start: PlaylistStartIndex | None,
        shuffle: bool,
    ) -> bool:
        """Expand an Apple Music playlist/album URL and enqueue a slice.

        Returns True when handled as a multi-track resource; False when the
        caller should keep processing the URL as a single track (song or
        album?i=track)."""
        from ....infrastructure.audio.apple_music import (
            AppleMusicError,
            AppleResourceType,
            parse_apple_music_url,
        )
        from ....utils.playlist_select import select_playlist_items

        assert interaction.guild is not None

        resource = parse_apple_music_url(url)
        if resource is None or resource.resource_type is AppleResourceType.SONG:
            return False

        try:
            playlist = await self.container.apple_music_client.get_playlist(url)
        except AppleMusicError as exc:
            self.logger.warning("Apple Music lookup failed for %s: %s", url, exc)
            await send_ephemeral(
                interaction,
                "Couldn't fetch that Apple Music playlist. "
                "Try again in a moment or paste individual song URLs.",
            )
            return True

        if not playlist.queries:
            await send_ephemeral(interaction, "That Apple Music playlist is empty.")
            return True

        queries, slice_info = select_playlist_items(
            playlist.queries,
            start=start,
            count=count_override,
            shuffle=shuffle,
        )

        if not queries:
            await send_ephemeral(
                interaction,
                f"`start={slice_info.start}` is past the end of the playlist "
                f"({slice_info.total} tracks).",
            )
            return True

        source_label = f"Apple Music {resource.resource_type.value[:-1]}"
        self.logger.info(
            "Apple Music %s: enqueuing %d/%d tracks (start=%d shuffle=%s) for guild %s",
            resource.resource_type.value,
            len(queries),
            slice_info.total,
            slice_info.start,
            slice_info.shuffled,
            interaction.guild.id,
        )

        status_msg = await interaction.followup.send(
            _format_slice_status(source_label, slice_info, count_override),
            ephemeral=True,
            wait=True,
        )

        await self._finalize_playlist_import(
            interaction,
            resolver_queries=queries,
            source_label=source_label,
            suggested_name=_suggest_save_name(playlist.name, source_label),
            status_message=status_msg,
        )
        return True

    async def _send_or_edit_status(
        self,
        interaction: discord.Interaction,
        status_message: discord.WebhookMessage | None,
        content: str,
    ) -> None:
        """Edit an existing status followup in place, or send a fresh one.

        Falls back to a new followup if the edit raises (e.g. the original
        was deleted or the interaction token expired).
        """
        if status_message is not None:
            try:
                await status_message.edit(content=content)
                return
            except discord.HTTPException:
                self.logger.debug("Status message edit failed; sending fresh followup")
        await interaction.followup.send(content, ephemeral=True)

    async def _finalize_playlist_import(
        self,
        interaction: discord.Interaction,
        *,
        resolver_queries: list[str],
        source_label: str,
        suggested_name: str,
        status_message: discord.WebhookMessage | None = None,
    ) -> None:
        """Resolve → batch-enqueue → confirmation → save-prompt.

        Single completion point for every playlist-style import so the save
        prompt fires consistently across Apple Music, YouTube auto-enqueue,
        and ``PlaylistView``.

        ``status_message``: an existing ephemeral followup (e.g. the
        "Queueing X of Y… Resolving on YouTube…" one) that should be edited
        with the final result instead of dropping a second message. Falls
        back to a fresh followup if missing or the edit fails.
        """
        from ..views.save_playlist_prompt_view import SavePlaylistPromptView

        assert interaction.guild is not None

        tracks = await self.container.audio_resolver.resolve_many(resolver_queries)
        if not tracks:
            await self._send_or_edit_status(
                interaction,
                status_message,
                "Couldn't resolve any of those tracks on YouTube.",
            )
            return

        result = await self.enqueue_and_start(interaction, tracks)
        await self._send_or_edit_status(
            interaction,
            status_message,
            f"Queued **{result.enqueued}/{len(resolver_queries)}** tracks from {source_label}.",
        )

        if not result.accepted_tracks:
            return

        prompt = SavePlaylistPromptView(
            container=self.container,
            tracks=list(result.accepted_tracks),
            suggested_name=suggested_name,
            requester_id=interaction.user.id,
        )
        msg = await interaction.followup.send(
            f"I noticed this was a playlist. Save it as a named playlist "
            f"for later? I'll pre-fill the name with **{suggested_name}**.",
            view=prompt,
            ephemeral=True,
            wait=True,
        )
        prompt.set_message(msg)

    async def _play_track(
        self,
        interaction: discord.Interaction,
        query: str,
        *,
        channel_id: ChannelIdField,
        start_seconds: StartSeconds | None = None,
        force: bool = False,
    ) -> bool:
        """Resolve track, enqueue, start playback, and send response."""
        if not interaction.guild:
            return False

        try:
            track = await self.container.audio_resolver.resolve(query)
            if not track:
                await interaction.followup.send(
                    f"Couldn't find a track for: {query}", ephemeral=True
                )
                return False

            member = await get_playback_member(interaction, allow_disconnected=True)
            if member is None:
                return False
            if (
                member.voice is None
                or member.voice.channel is None
                or member.voice.channel.id != channel_id
            ):
                await send_ephemeral(interaction, "Your voice channel changed. Run /play again.")
                return False

            # Long track → community vote instead of direct enqueue
            if not force and await self._start_long_track_vote(interaction, track):
                return False

            result = await self.container.queue_service.enqueue(
                guild_id=interaction.guild.id,
                track=track.model_copy(update={"is_direct_request": True}),
                user_id=interaction.user.id,
                user_name=interaction.user.display_name,
            )

            if isinstance(result, EnqueueFailure):
                await interaction.followup.send(result.message, ephemeral=True)
                return False

            self.logger.info(
                "Enqueue result: position=%s, should_start=%s",
                result.position,
                result.should_start,
            )
            reuse_now_playing = False
            if result.should_start:
                self.logger.info("Calling start_playback for guild %s", interaction.guild.id)
                msm = self.container.message_state_manager
                # An existing now-playing message gets edited in place by the
                # TrackStartedPlaying auto-poster; posting our own embed here
                # would duplicate it.
                reuse_now_playing = msm.get_state(interaction.guild.id).now_playing is not None
                if not reuse_now_playing:
                    msm.reserve_now_playing(interaction.guild.id)
                started = await self.container.playback_service.start_playback(
                    interaction.guild.id, channel_id=channel_id, start_seconds=start_seconds
                )
                if not started:
                    self.container.message_state_manager.clear_now_playing_reservation(
                        interaction.guild.id
                    )
                    await interaction.followup.send(
                        "I couldn’t start playback in your voice channel.", ephemeral=True
                    )
                    return False

            resolved_track = result.track or track

            if result.should_start:
                if reuse_now_playing:
                    await self._confirm_now_playing(interaction, resolved_track)
                else:
                    await self._send_now_playing(interaction, resolved_track)
            else:
                await self._send_queued(interaction, resolved_track)
            return True

        except Exception:
            self.logger.exception("Error in play command")
            # Drop any reservation we set above so a failed now-playing send
            # doesn't suppress the auto-poster for the rest of the session.
            self.container.message_state_manager.clear_now_playing_reservation(interaction.guild.id)
            await interaction.followup.send("Command failed. See logs.", ephemeral=True)
            return False

    async def _start_long_track_vote(
        self,
        interaction: discord.Interaction,
        track: Track,
    ) -> bool:
        """If the track exceeds the duration threshold and there are enough listeners,
        start a community vote. Returns True if a vote was initiated (caller should return).
        """
        from ....domain.shared.constants import LimitConstants
        from ....domain.voting.services import VotingDomainService

        assert interaction.guild is not None

        if (
            not track.duration_seconds
            or track.duration_seconds <= LimitConstants.LONG_TRACK_THRESHOLD_SECONDS
        ):
            return False

        listeners = await self.container.voice_adapter.get_listeners(interaction.guild.id)
        if len(listeners) <= LimitConstants.LONG_TRACK_VOTE_BYPASS_LISTENERS:
            return False

        if not interaction.channel_id:
            await interaction.followup.send(
                "Cannot start vote: no channel context.", ephemeral=True
            )
            return True

        from ..views.long_track_vote_view import LongTrackVoteView

        user = interaction.user
        view = LongTrackVoteView(
            guild_id=interaction.guild.id,
            track=track,
            requester_id=user.id,
            requester_name=user.display_name,
            container=self.container,
        )

        threshold = VotingDomainService.calculate_threshold(len(listeners))
        channel = self.bot.get_channel(interaction.channel_id)
        if isinstance(channel, discord.abc.Messageable):
            try:
                vote_msg = await channel.send(
                    embed=view.build_vote_embed(0, 0, threshold, len(listeners)),
                    view=view,
                )
            except discord.Forbidden:
                await interaction.followup.send(
                    f"I don't have permission to play in <#{interaction.channel_id}>.",
                    ephemeral=True,
                )
                return True
            view.set_message(vote_msg)
            await interaction.followup.send(
                "Started vote for long track: "
                f"**{truncate(track.title, UIConstants.TITLE_TRUNCATION)}**",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                "Could not find a channel to post the vote. Please try again.",
                ephemeral=True,
            )
        return True

    async def _confirm_now_playing(
        self,
        interaction: discord.Interaction,
        track: Track,
    ) -> None:
        """Acknowledge /play with an auto-deleting one-liner when the existing
        now-playing embed is being updated in place."""
        sent = await interaction.followup.send(format_now_playing_line(track), wait=True)
        if sent is not None:
            await sent.delete(delay=UIConstants.QUEUED_DELETE_AFTER)

    async def _send_now_playing(
        self,
        interaction: discord.Interaction,
        track: Track,
    ) -> None:
        """Send the Now Playing embed with interactive view."""
        assert interaction.guild is not None
        msm = self.container.message_state_manager
        guild_id = interaction.guild.id

        session = await self.container.session_repository.get(guild_id)
        upcoming = session.peek() if session else None

        embed = build_now_playing_embed(track, next_track=upcoming)

        from ..views.now_playing_view import NowPlayingView

        view = NowPlayingView.for_track(track, guild_id=guild_id, container=self.container)
        sent = await interaction.followup.send(embed=embed, view=view, wait=True)
        view.set_message(sent)

        if interaction.channel_id is not None:
            msm.track_now_playing(
                guild_id=guild_id,
                track=track,
                channel_id=interaction.channel_id,
                message_id=sent.id,
            )
        else:
            # No channel to track against — release the reservation so the
            # auto-poster isn't left permanently suppressed.
            msm.clear_now_playing_reservation(guild_id)

    async def _send_queued(
        self,
        interaction: discord.Interaction,
        track: Track,
    ) -> None:
        """Send the 'added to queue' message and update the Now Playing embed."""
        assert interaction.guild is not None
        msm = self.container.message_state_manager
        guild_id = interaction.guild.id

        content = format_queued_line(track)
        sent = await interaction.followup.send(
            content=content,
            wait=True,
        )
        if sent is not None:
            await sent.delete(delay=UIConstants.QUEUED_DELETE_AFTER)

            if interaction.channel_id is not None:
                msm.track_queued(
                    guild_id=guild_id,
                    track=track,
                    channel_id=interaction.channel_id,
                    message_id=sent.id,
                )

        await self._refresh_next_up(guild_id)

    # ─────────────────────────────────────────────────────────────────
    # Seek
    # ─────────────────────────────────────────────────────────────────

    @app_commands.command(
        name="seek",
        description="Jump to a timestamp or move forward or back in the current track.",
    )
    @app_commands.guild_only()
    @app_commands.describe(
        timestamp="Position (90, 1:30, 1:30:00) or signed offset (+10:00, +10m, -30s)."
    )
    async def seek(self, interaction: discord.Interaction, timestamp: str) -> None:
        if not await ensure_user_in_voice_and_warm(
            interaction, self.container.voice_warmup_tracker
        ):
            return

        assert interaction.guild is not None

        timestamp = timestamp.strip()
        relative = timestamp.startswith(("+", "-"))
        seconds = parse_seek_offset(timestamp) if relative else parse_timestamp(timestamp)
        if seconds is None:
            await interaction.response.send_message(
                "Invalid timestamp. Use an absolute time like `1:30` or `90`, "
                "or a signed offset like `+10:00`, `+10m`, or `-30s`.",
                ephemeral=True,
            )
            return
        if abs(seconds) > AudioConstants.MAX_SEEK_SECONDS:
            await interaction.response.send_message(
                f"The maximum seek time is {format_duration(AudioConstants.MAX_SEEK_SECONDS)}.",
                ephemeral=True,
            )
            return
        if relative and seconds == 0:
            await interaction.response.send_message("Choose a nonzero offset.", ephemeral=True)
            return

        from ....domain.music.wrappers import StartSeconds

        await interaction.response.defer(ephemeral=True)
        playback_service = self.container.playback_service
        if relative:
            position = await playback_service.seek_relative(interaction.guild.id, seconds)
        else:
            success = await playback_service.seek_playback(
                interaction.guild.id, start_seconds=StartSeconds(value=seconds)
            )
            position = seconds if success else None

        if position is None:
            await interaction.followup.send(
                "Couldn’t seek there. Check that a track is playing and the target "
                "is within the track.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(
            f"Seeked to **{format_duration(position)}**.", ephemeral=True
        )

    # ─────────────────────────────────────────────────────────────────
    # Play Next
    # ─────────────────────────────────────────────────────────────────

    async def _playnext(self, interaction: discord.Interaction, query: str) -> None:
        await interaction.response.defer()
        await self._execute_playnext(interaction, query)

    async def _execute_playnext(self, interaction: discord.Interaction, query: str) -> None:
        member = await self._ensure_voice_ready(interaction)
        if member is None or interaction.guild is None:
            return

        try:
            track = await self.container.audio_resolver.resolve(query)
            if not track:
                await interaction.followup.send(
                    f"Couldn't find a track for: {query}", ephemeral=True
                )
                return

            result = await self.container.queue_service.enqueue_next(
                guild_id=interaction.guild.id,
                track=track.model_copy(update={"is_direct_request": True}),
                user_id=interaction.user.id,
                user_name=interaction.user.display_name,
            )

            if isinstance(result, EnqueueFailure):
                await interaction.followup.send(result.message, ephemeral=True)
                return

            resolved_track = result.track or track
            title = truncate(resolved_track.title, UIConstants.TITLE_TRUNCATION)
            sent = await interaction.followup.send(f"Up next: **{title}**", wait=True)
            if sent is not None:
                await sent.delete(delay=UIConstants.QUEUED_DELETE_AFTER)

            await self._refresh_next_up(interaction.guild.id)

        except Exception:
            self.logger.exception("Error in playnext command")
            await interaction.followup.send("Command failed. See logs.", ephemeral=True)

    # ─────────────────────────────────────────────────────────────────
    # Playlist
    # ─────────────────────────────────────────────────────────────────

    async def _handle_playlist(
        self,
        interaction: discord.Interaction,
        url: HttpUrlStr,
        *,
        count: PlaylistImportCount | None = None,
        start: PlaylistStartIndex | None = None,
        shuffle: bool = False,
    ) -> None:
        """Extract playlist preview.

        When any of ``count``, ``start``, or ``shuffle`` is supplied the
        selection UI is skipped and the slice is auto-enqueued; otherwise
        the existing ``PlaylistView`` is shown.
        """
        resolver = self.container.audio_resolver
        auto_enqueue = count is not None or start is not None or shuffle
        limit = count or PlaylistConstants.EXTERNAL_PLAYLIST_DEFAULT_COUNT
        preview = await resolver.preview_playlist(url, start=start or 1, count=limit)

        if not preview.entries:
            message = (
                f"No tracks found at playlist position {start}."
                if start
                else "That playlist appears to be empty."
            )
            await interaction.followup.send(message, ephemeral=True)
            return

        if auto_enqueue:
            await self._auto_enqueue_youtube_playlist(
                interaction,
                preview=preview,
                count=count,
                start=start,
                shuffle=shuffle,
            )
            return

        from ..views.playlist_view import PlaylistView, build_playlist_embed

        embed = build_playlist_embed(preview.entries)
        view = PlaylistView(
            entries=preview.entries,
            playlist_title=preview.title,
            interaction=interaction,
            container=self.container,
            on_finalize=self._finalize_playlist_import,
        )
        msg = await interaction.followup.send(embed=embed, view=view, wait=True)
        view.set_message(msg)

    async def _auto_enqueue_youtube_playlist(
        self,
        interaction: discord.Interaction,
        *,
        preview: PlaylistPreview,
        count: PlaylistImportCount | None,
        start: PlaylistStartIndex | None,
        shuffle: bool,
    ) -> None:
        from ....utils.playlist_select import select_playlist_items

        assert interaction.guild is not None

        selected, _ = select_playlist_items(preview.entries, count=count, shuffle=shuffle)
        status_msg = await interaction.followup.send(
            f"Queueing **{len(selected)}** tracks from YouTube starting at #{start or 1}. "
            "Resolving on YouTube…",
            ephemeral=True,
            wait=True,
        )

        await self._finalize_playlist_import(
            interaction,
            resolver_queries=[entry.url for entry in selected],
            source_label="YouTube playlist",
            suggested_name=_suggest_save_name(preview.title, "YouTube playlist"),
            status_message=status_msg,
        )

    # ─────────────────────────────────────────────────────────────────
    # Callbacks
    # ─────────────────────────────────────────────────────────────────

    async def _on_track_started_auto_post(self, event: TrackStartedPlaying) -> None:
        """Single source of truth for the now-playing embed.

        Posts it the first time a track plays and edits it in place on every
        subsequent TrackStartedPlaying, so every transition (skip, follow-cut,
        natural end) reflects the current track without each path re-implementing it.
        """
        guild_id = event.guild_id
        msm = self.container.message_state_manager

        # Use event payload directly to avoid stale DB reads under rapid track changes
        if event.track_title is None or event.track_url is None:
            return

        session = await self.container.session_repository.get(guild_id)
        if session is None or session.current_track is None:
            return

        track = session.current_track
        # Verify the session's current track matches the event to avoid acting on a
        # stale event under rapid skips.
        if track.title != event.track_title:
            return

        upcoming = session.peek()
        state = msm.get_state(guild_id)

        # Existing message → update it in place (the centralized update path).
        if state.now_playing is not None:
            await msm.promote_next_track(
                guild_id, track, container=self.container, upcoming_track=upcoming
            )
            # promote_next_track clears now_playing when the message is gone
            # (deleted externally); only then fall through to repost a fresh one.
            if msm.get_state(guild_id).now_playing is not None:
                return

        # A reservation means the /play command is about to post its own embed.
        if msm.reservation_active(guild_id):
            return

        # Find the best text channel to post in
        channel = self._find_auto_post_channel(guild_id)
        if channel is None:
            return

        embed = build_now_playing_embed(track, next_track=upcoming)

        from ..views.now_playing_view import NowPlayingView

        view = NowPlayingView.for_track(track, guild_id=guild_id, container=self.container)

        try:
            posted = await msm.post_now_playing_if_absent(
                guild_id, track=track, channel=channel, embed=embed, view=view
            )
        except Exception:
            self.logger.debug("Failed to auto-post now-playing for guild %s", guild_id)
            return

        # A concurrent TrackStartedPlaying handler posted first — update that
        # message in place instead of leaving a duplicate.
        if not posted:
            await msm.promote_next_track(
                guild_id, track, container=self.container, upcoming_track=upcoming
            )

    def _find_auto_post_channel(self, guild_id: DiscordSnowflake) -> discord.TextChannel | None:
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return None

        for candidate in self._auto_post_candidates(guild):
            if candidate.permissions_for(guild.me).send_messages:
                return candidate
        return None

    @staticmethod
    def _auto_post_candidates(guild: discord.Guild) -> list[discord.TextChannel]:
        """Yield candidate text channels in priority order."""
        candidates: list[discord.TextChannel] = []

        vc = guild.voice_client
        if vc is not None and isinstance(vc.channel, discord.VoiceChannel | discord.StageChannel):
            category = vc.channel.category
            if category is not None:
                candidates.extend(category.text_channels)

        if guild.system_channel:
            candidates.append(guild.system_channel)

        candidates.extend(guild.text_channels)
        return candidates

    async def _on_requester_left(
        self, guild_id: DiscordSnowflake, user_id: DiscordSnowflake, track: Track
    ) -> None:
        from ..views.requester_left_view import RequesterLeftView

        msm = self.container.message_state_manager

        channel: discord.abc.Messageable | None = None
        state = msm.get_state(guild_id)
        if state.now_playing is not None:
            candidate = self.bot.get_channel(state.now_playing.channel_id)
            if isinstance(candidate, discord.abc.Messageable):
                channel = candidate

        if channel is None:
            guild = self.bot.get_guild(guild_id)
            if guild is not None and isinstance(guild.system_channel, discord.abc.Messageable):
                channel = guild.system_channel

        if channel is None:
            self.logger.warning(
                "Could not find text channel for requester-left prompt in guild %s, auto-skipping",
                guild_id,
            )
            await self.container.playback_service.skip_track(guild_id)
            return

        requester_name = f"<@{user_id}>"
        view = RequesterLeftView(
            guild_id=guild_id,
            playback_service=self.container.playback_service,
            auto_skip_service=self.container.auto_skip_on_requester_leave,
            track_title=track.title,
            requester_name=requester_name,
        )
        content = (
            f"**{requester_name}** has left the voice channel. "
            "Do you want to continue playing "
            f"**{truncate(track.title, UIConstants.TITLE_TRUNCATION)}**?"
        )
        message = await channel.send(content, view=view)
        view.set_message(message)
        self._requester_left_views[guild_id] = view

    async def _on_requester_rejoined(
        self, guild_id: DiscordSnowflake, user_id: DiscordSnowflake
    ) -> None:
        view = self._requester_left_views.pop(guild_id, None)
        if view is not None:
            await view.dismiss()

    async def _on_follow_mode_next_track_queued(
        self, guild_id: DiscordSnowflake, track: Track
    ) -> None:
        """Refresh the visible Next Up field after /follow queues behind current."""
        await self._refresh_next_up(guild_id)

    async def _on_track_finished(self, guild_id: DiscordSnowflake, track: Track) -> None:
        # Post the auto-deleting "Finished playing" line. The now-playing embed itself
        # is updated by the TrackStartedPlaying auto-poster when the next track starts.
        await self.container.message_state_manager.on_track_finished(guild_id, track)

    # ─────────────────────────────────────────────────────────────────
    # Playback Controls
    # ─────────────────────────────────────────────────────────────────

    @app_commands.command(name="stop", description="Stop the music and clear the entire queue.")
    @app_commands.guild_only()
    async def stop(self, interaction: discord.Interaction) -> None:
        if not await ensure_user_in_voice_and_warm(
            interaction, self.container.voice_warmup_tracker
        ):
            return

        if not await ensure_dj_role(interaction, self.container.settings.discord.dj_role_id):
            return

        assert interaction.guild is not None

        playback_service = self.container.playback_service
        queue_service = self.container.queue_service

        self.container.radio_service.disable_radio(interaction.guild.id)
        self.container.auto_dj.disable(interaction.guild.id)
        self.container.follow_mode.disable(interaction.guild.id)
        stopped = await playback_service.stop_playback(interaction.guild.id)
        cleared = await queue_service.clear(interaction.guild.id)

        if stopped or cleared > 0:
            await self.container.message_state_manager.reset(interaction.guild.id)
            await interaction.response.send_message(
                "Stopped playback and cleared the queue.", ephemeral=True
            )
        else:
            await interaction.response.send_message("Nothing is playing.", ephemeral=True)

    @app_commands.command(name="pause", description="Pause the current track.")
    @app_commands.guild_only()
    async def pause(self, interaction: discord.Interaction) -> None:
        if not await ensure_user_in_voice_and_warm(
            interaction, self.container.voice_warmup_tracker
        ):
            return

        assert interaction.guild is not None

        playback_service = self.container.playback_service
        paused = await playback_service.pause_playback(interaction.guild.id)

        if paused:
            await interaction.response.send_message("Paused playback.", ephemeral=True)
        else:
            await interaction.response.send_message(
                "Nothing is playing or already paused.", ephemeral=True
            )

    @app_commands.command(name="resume", description="Resume paused playback.")
    @app_commands.guild_only()
    async def resume(self, interaction: discord.Interaction) -> None:
        if not await ensure_user_in_voice_and_warm(
            interaction, self.container.voice_warmup_tracker
        ):
            return

        assert interaction.guild is not None

        playback_service = self.container.playback_service
        resumed = await playback_service.resume_playback(interaction.guild.id)

        if resumed:
            await interaction.response.send_message("Resumed playback.", ephemeral=True)
        else:
            await interaction.response.send_message("Nothing is paused.", ephemeral=True)

    # ─────────────────────────────────────────────────────────────────
    # Leave
    # ─────────────────────────────────────────────────────────────────

    @app_commands.command(name="leave", description="Disconnect the bot from the voice channel.")
    @app_commands.guild_only()
    async def leave(self, interaction: discord.Interaction) -> None:
        if not await ensure_user_in_voice_and_warm(
            interaction, self.container.voice_warmup_tracker
        ):
            return

        assert interaction.guild is not None

        voice_adapter = self.container.voice_adapter
        playback_service = self.container.playback_service

        self.container.radio_service.disable_radio(interaction.guild.id)
        self.container.auto_dj.disable(interaction.guild.id)
        self.container.follow_mode.disable(interaction.guild.id)
        was_connected = voice_adapter.is_connected(interaction.guild.id)
        await playback_service.cleanup_guild(interaction.guild.id)
        await self.container.message_state_manager.reset(interaction.guild.id)

        if was_connected:
            await interaction.response.send_message(
                "Disconnected from voice channel.", ephemeral=True
            )
        else:
            await interaction.response.send_message(
                "Not connected to a voice channel.", ephemeral=True
            )


setup = PlaybackCog.setup
