"""Slash commands for saving and loading named queue playlists."""

from __future__ import annotations

import discord
from discord import app_commands

from ....domain.shared.constants import PlaylistConstants
from ....utils.playlist_select import select_playlist_items
from ..guards.voice_guards import ensure_voice
from .base_cog import BaseCog


class SavedQueueCog(BaseCog):
    saved = app_commands.Group(
        name="playlist",
        description="Save and load named queue playlists.",
        guild_only=True,
    )

    @saved.command(name="save", description="Save the current queue as a named playlist.")
    @app_commands.describe(name="Playlist name")
    async def save_queue(self, interaction: discord.Interaction, name: str) -> None:
        assert interaction.guild is not None

        session = await self.container.session_repository.get(interaction.guild.id)
        if session is None or not session.has_tracks:
            await interaction.response.send_message(
                "Nothing to save — the queue is empty.", ephemeral=True
            )
            return

        tracks = list(session.queue)
        if session.current_track:
            tracks.insert(0, session.current_track)

        repo = self.container.saved_queue_repository
        success = await repo.save(
            guild_id=interaction.guild.id,
            name=name.strip().lower(),
            tracks=tracks,
            user_id=interaction.user.id,
            user_name=interaction.user.display_name,
        )

        if success:
            await interaction.response.send_message(
                f"Saved **{len(tracks)}** tracks as **{name}**.", ephemeral=True
            )
        else:
            await interaction.response.send_message(
                "Too many saved playlists. Delete one first with `/playlist delete`.",
                ephemeral=True,
            )

    @saved.command(name="load", description="Load a saved playlist into the queue.")
    @app_commands.describe(
        name="Playlist name",
        shuffle="Shuffle the selected tracks before loading",
        count=f"Tracks to load (default {PlaylistConstants.EXTERNAL_PLAYLIST_DEFAULT_COUNT}, max {PlaylistConstants.MAX_PLAYLIST_TRACKS})",
        start="First playlist position to load, starting at 1",
    )
    async def load_queue(
        self,
        interaction: discord.Interaction,
        name: str,
        shuffle: bool = False,
        count: app_commands.Range[int, 1, PlaylistConstants.MAX_PLAYLIST_TRACKS] | None = None,
        start: app_commands.Range[int, 1, 1000] | None = None,
    ) -> None:
        if not await ensure_voice(
            interaction, self.container.voice_warmup_tracker, self.container.voice_adapter
        ):
            return

        assert interaction.guild is not None
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)

        repo = self.container.saved_queue_repository
        saved = await repo.get(interaction.guild.id, name.strip().lower())
        if saved is None:
            await interaction.followup.send(
                f"No playlist named **{name}** found. Use `/playlist list` to see available ones.",
                ephemeral=True,
            )
            return

        tracks, selection = select_playlist_items(
            saved.to_tracks(), start=start, count=count, shuffle=shuffle
        )
        if not tracks:
            await interaction.followup.send(
                f"No tracks to load at position {selection.start}. "
                f"**{name}** has {selection.total} tracks.",
                ephemeral=True,
            )
            return

        result = await self.enqueue_and_start(interaction, tracks)

        shuffle_label = " (shuffled)" if shuffle else ""
        continuation = ""
        if result.enqueued < selection.kept:
            continuation = " Some selected tracks were already queued or the queue was full."
        elif selection.truncated:
            continuation = f" Continue with `start:{selection.start + selection.kept}`."
        await interaction.followup.send(
            f"Loaded **{result.enqueued}** of **{selection.total}** tracks from "
            f"**{name}**{shuffle_label}.{continuation}",
            ephemeral=True,
        )

    @saved.command(name="list", description="List all saved playlists for this server.")
    async def list_queues(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None

        repo = self.container.saved_queue_repository
        queues = await repo.list_all(interaction.guild.id)

        if not queues:
            await interaction.response.send_message(
                "No saved playlists. Use `/playlist save` to create one.",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title=f"Saved Playlists ({len(queues)})",
            color=discord.Color.blurple(),
        )

        for q in queues:
            embed.add_field(
                name=q.name,
                value=f"{q.track_count} tracks — by {q.created_by_name}",
                inline=False,
            )

        await interaction.response.send_message(embed=embed, ephemeral=True)

    @saved.command(name="delete", description="Delete a saved playlist.")
    @app_commands.describe(name="Playlist name to delete")
    async def delete_queue(self, interaction: discord.Interaction, name: str) -> None:
        assert interaction.guild is not None

        repo = self.container.saved_queue_repository
        deleted = await repo.delete(interaction.guild.id, name.strip().lower())

        if deleted:
            await interaction.response.send_message(f"Deleted playlist **{name}**.", ephemeral=True)
        else:
            await interaction.response.send_message(
                f"No playlist named **{name}** found.", ephemeral=True
            )


setup = SavedQueueCog.setup
