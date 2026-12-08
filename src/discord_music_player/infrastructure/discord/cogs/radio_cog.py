"""Slash-command cog for AI radio functionality."""

from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from ....application.services.queue_models import EnqueueFailure
from ....application.services.radio_models import RadioDisabled
from ....domain.shared.constants import LimitConstants
from ....domain.shared.enums import AutoDJAction, PlaymineAction, RadioAction
from ....domain.shared.events import RadioPoolExhausted, get_event_bus
from ....domain.shared.types import FollowTrackCount
from ..guards.voice_guards import (
    ensure_user_in_voice_and_warm,
    ensure_voice,
    ensure_voice_warmup,
    get_playback_member,
)
from .base_cog import BaseCog

if TYPE_CHECKING:
    from ....application.services.follow_mode import FollowMode
    from ....application.services.radio_models import RadioEnabled
    from ....config.container import Container


def _action_choice(action: RadioAction | AutoDJAction | PlaymineAction) -> app_commands.Choice[str]:
    return app_commands.Choice(name=action.value, value=action)


class RadioCog(BaseCog):
    def __init__(self, bot: commands.Bot, container: Container) -> None:
        super().__init__(bot, container)
        self._bus = get_event_bus()
        self._subscribed = False

    async def cog_load(self) -> None:
        if not self._subscribed:
            self._bus.subscribe(RadioPoolExhausted, self._on_pool_exhausted)
            self._subscribed = True

    async def cog_unload(self) -> None:
        if self._subscribed:
            self._bus.unsubscribe(RadioPoolExhausted, self._on_pool_exhausted)
            self._subscribed = False

    async def _on_pool_exhausted(self, event: RadioPoolExhausted) -> None:
        """Send 'Continue Radio?' prompt to the channel where radio was started."""
        if event.channel_id is None:
            self.logger.warning("RadioPoolExhausted has no channel_id for guild %s", event.guild_id)
            return

        channel = self.bot.get_channel(event.channel_id)
        if channel is None or not isinstance(channel, discord.abc.Messageable):
            return

        from ..views.radio_continue_view import RadioContinueView, build_continue_embed

        state = self.container.radio_service.get_state(event.guild_id)
        tracks_consumed = state.tracks_consumed if state else event.tracks_generated

        embed = build_continue_embed(tracks_consumed)
        view = RadioContinueView(
            guild_id=event.guild_id,
            container=self.container,
        )
        msg = await channel.send(embed=embed, view=view)
        view.set_message(msg)

    radio_group = app_commands.Group(
        name="radio",
        description="AI radio and Auto-DJ.",
        guild_only=True,
    )
    follow_group = app_commands.Group(
        name="follow",
        description="Mirror your live Spotify/Apple Music activity into the queue.",
        guild_only=True,
    )

    @radio_group.command(
        name="start",
        description="AI radio — auto-queues similar songs based on what's playing.",
    )
    @app_commands.describe(
        query="Seed with a specific song instead of what's currently playing",
        count="How many songs to queue (skips the selection menu)",
    )
    async def radio_start(
        self,
        interaction: discord.Interaction,
        query: str | None = None,
        count: app_commands.Range[int, 1, 10] | None = None,
    ) -> None:
        await self._radio(interaction, action=None, count=count, query=query)

    @radio_group.command(name="stop", description="Turn AI radio off.")
    async def radio_stop(self, interaction: discord.Interaction) -> None:
        await self._radio(interaction, action=_action_choice(RadioAction.OFF))

    @radio_group.command(
        name="auto",
        description="Auto-DJ — when on, AI radio kicks in once the queue empties.",
    )
    @app_commands.describe(enabled="Turn Auto-DJ on or off")
    async def radio_auto(self, interaction: discord.Interaction, enabled: bool) -> None:
        action = AutoDJAction.ON if enabled else AutoDJAction.OFF
        await self._dj(interaction, action=_action_choice(action))

    @follow_group.command(
        name="start",
        description="Mirror your live Spotify/Apple Music activity into the queue.",
    )
    @app_commands.describe(
        count="How many songs to follow before auto-stopping (default: 5)",
    )
    async def follow_start(
        self,
        interaction: discord.Interaction,
        count: (app_commands.Range[int, 1, LimitConstants.FOLLOW_TRACKS_HARD_CAP] | None) = None,
    ) -> None:
        await self._playmine(interaction, action=_action_choice(PlaymineAction.ON), count=count)

    @follow_group.command(name="stop", description="Stop mirroring your live activity.")
    async def follow_stop(self, interaction: discord.Interaction) -> None:
        await self._playmine(interaction, action=_action_choice(PlaymineAction.OFF))

    async def _radio(
        self,
        interaction: discord.Interaction,
        action: app_commands.Choice[str] | None = None,
        count: app_commands.Range[int, 1, 10] | None = None,
        query: str | None = None,
    ) -> None:
        assert interaction.guild is not None
        radio_action = RadioAction(action.value) if action else RadioAction.ON
        if radio_action is RadioAction.OFF:
            if not await ensure_user_in_voice_and_warm(
                interaction, self.container.voice_warmup_tracker
            ):
                return
            await self._handle_clear(interaction)
            return

        member = await get_playback_member(interaction, allow_disconnected=True)
        if member is None or not await ensure_voice_warmup(
            interaction, member, self.container.voice_warmup_tracker
        ):
            return

        if count is not None:
            await interaction.response.defer()
            await self.start_radio(interaction, count=count, query=query)
        else:
            await self._show_count_select(interaction, query)

    async def _handle_clear(self, interaction: discord.Interaction) -> None:
        """Disable radio and clear AI recommendations from the queue."""
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        self.container.radio_service.disable_radio(interaction.guild.id)
        count = await self.container.queue_service.clear_recommendations(interaction.guild.id)

        msg = (
            f"Radio disabled. Removed **{count}** AI recommendation(s) from the queue."
            if count > 0
            else "Radio disabled. No AI recommendations were in the queue."
        )
        await interaction.followup.send(msg, ephemeral=True)

    async def _show_count_select(
        self,
        interaction: discord.Interaction,
        query: str | None,
    ) -> None:
        """Show a select menu asking how many songs to queue."""
        assert interaction.guild is not None
        from ..views.radio_count_view import RadioCountView

        async def _start_radio_cb(inter: discord.Interaction, count: int, q: str | None) -> None:
            await self.start_radio(inter, count=count, query=q)

        view = RadioCountView(
            guild_id=interaction.guild.id,
            container=self.container,
            query=query,
            start_radio=_start_radio_cb,
        )
        msg = await interaction.response.send_message(
            "How many songs should radio queue?",
            view=view,
            ephemeral=True,
        )
        if isinstance(msg, discord.InteractionMessage):
            view.set_message(msg)

    async def start_radio(
        self,
        interaction: discord.Interaction,
        *,
        count: int,
        query: str | None = None,
    ) -> None:
        """Start radio with a specific count. Called by both /radio and the count select view."""
        assert interaction.guild is not None
        if not await ensure_voice(
            interaction, self.container.voice_warmup_tracker, self.container.voice_adapter
        ):
            return
        guild_id = interaction.guild.id
        user = interaction.user

        if query:
            seeded = await self._seed_track(interaction, query)
            if not seeded:
                return

        result = await self.container.radio_service.toggle_radio(
            guild_id=guild_id,
            user_id=user.id,
            user_name=user.display_name,
            channel_id=interaction.channel_id,
            count=count,
        )

        if isinstance(result, RadioDisabled):
            msg = result.message or "Couldn't enable radio."
            await interaction.followup.send(msg, ephemeral=True)
            return

        await self._send_radio_enabled(interaction, result)

    async def _seed_track(
        self,
        interaction: discord.Interaction,
        query: str,
    ) -> bool:
        """Resolve and enqueue a seed track directly. Returns True on success."""
        assert interaction.guild is not None
        guild_id = interaction.guild.id

        track = await self.container.audio_resolver.resolve(query)
        if not track:
            await interaction.followup.send(f"Couldn't find a track for: {query}", ephemeral=True)
            return False

        result = await self.container.queue_service.enqueue(
            guild_id=guild_id,
            track=track.model_copy(update={"is_direct_request": True}),
            user_id=interaction.user.id,
            user_name=interaction.user.display_name,
        )

        if isinstance(result, EnqueueFailure):
            await interaction.followup.send(result.message, ephemeral=True)
            return False

        if result.should_start:
            await self.container.playback_service.start_playback(guild_id)

        radio_service = self.container.radio_service
        if radio_service.is_enabled(guild_id):
            radio_service.disable_radio(guild_id)

        return True

    async def _dj(
        self,
        interaction: discord.Interaction,
        action: app_commands.Choice[str],
    ) -> None:
        if not await ensure_user_in_voice_and_warm(
            interaction, self.container.voice_warmup_tracker
        ):
            return

        assert interaction.guild is not None
        auto_dj = self.container.auto_dj
        guild_id = interaction.guild.id

        if AutoDJAction(action.value) is AutoDJAction.OFF:
            auto_dj.disable(guild_id)
            await interaction.response.send_message("Auto-DJ disabled.", ephemeral=True)
            return

        if not await self.container.ai_client.is_available():
            await interaction.response.send_message(
                "Auto-DJ needs AI, but no AI provider is configured.",
                ephemeral=True,
            )
            return
        auto_dj.enable(guild_id)
        await interaction.response.send_message(
            "Auto-DJ enabled. I'll keep the music going once the queue empties.",
            ephemeral=True,
        )

    async def _playmine(
        self,
        interaction: discord.Interaction,
        action: app_commands.Choice[str],
        count: (app_commands.Range[int, 1, LimitConstants.FOLLOW_TRACKS_HARD_CAP] | None) = None,
    ) -> None:
        follow_mode = self.container.follow_mode

        if PlaymineAction(action.value) is PlaymineAction.OFF:
            if not await ensure_user_in_voice_and_warm(
                interaction, self.container.voice_warmup_tracker
            ):
                return
            assert interaction.guild is not None
            guild_id = interaction.guild.id
            follow_mode.disable(guild_id)
            await interaction.response.send_message("Live mirror disabled.", ephemeral=True)
            return

        if not await ensure_voice(
            interaction,
            self.container.voice_warmup_tracker,
            self.container.voice_adapter,
        ):
            return

        await self._handle_playmine_on(interaction, follow_mode, count)

    async def _handle_playmine_on(
        self,
        interaction: discord.Interaction,
        follow_mode: FollowMode,
        count: FollowTrackCount | None,
    ) -> None:
        from ..services.activity import enable_live_mirror

        max_tracks = count if count is not None else LimitConstants.MAX_FOLLOW_TRACKS
        await enable_live_mirror(interaction, follow_mode=follow_mode, max_tracks=max_tracks)

    async def _send_radio_enabled(
        self,
        interaction: discord.Interaction,
        result: RadioEnabled,
    ) -> None:
        """Send the 'Up Next' embed with per-track re-roll buttons."""
        assert interaction.guild is not None
        from ..views.radio_view import RadioView, build_up_next_embed

        queue_info = await self.container.queue_service.get_queue(interaction.guild.id)
        queue_start = max(0, queue_info.total_tracks - len(result.generated_tracks))

        embed = build_up_next_embed(result.generated_tracks, result.seed_title)
        view = RadioView(
            guild_id=interaction.guild.id,
            container=self.container,
            tracks=result.generated_tracks,
            seed_title=result.seed_title,
            queue_start_position=queue_start,
        )
        msg = await interaction.followup.send(embed=embed, view=view, wait=True)
        view.set_message(msg)


setup = RadioCog.setup
