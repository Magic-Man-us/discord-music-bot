"""Regression test for the slash-command layout: groups, names, and removed commands."""

from __future__ import annotations

from unittest.mock import MagicMock

from discord import app_commands

from discord_music_player.infrastructure.discord.cogs.analytics_cog import AnalyticsCog
from discord_music_player.infrastructure.discord.cogs.info_cog import InfoCog
from discord_music_player.infrastructure.discord.cogs.now_playing_cog import NowPlayingCog
from discord_music_player.infrastructure.discord.cogs.playback_cog import PlaybackCog
from discord_music_player.infrastructure.discord.cogs.queue_cog import QueueCog
from discord_music_player.infrastructure.discord.cogs.radio_cog import RadioCog

EXPECTED = {
    QueueCog: {
        "loop",
        "queue view",
        "queue shuffle",
        "queue remove",
        "queue move",
        "queue clear",
        "queue requeue",
        "queue requeue-user",
    },
    NowPlayingCog: {"nowplaying", "history recent", "history user"},
    AnalyticsCog: {"stats server", "stats top", "stats me", "stats activity"},
    RadioCog: {"radio start", "radio stop", "radio auto", "follow start", "follow stop"},
    InfoCog: {"info server", "info user", "info avatar"},
}

REMOVED = {"playnext", "current", "played", "user_history", "shuffle_history", "dj", "playmine"}


def _leaf_names(cog_cls: type) -> set[str]:
    cog = cog_cls(MagicMock(), MagicMock())
    names = {
        cmd.qualified_name
        for cmd in cog.walk_app_commands()
        if isinstance(cmd, app_commands.Command)
    }
    # Hybrid commands expose their slash side through .app_command.
    for hybrid in cog.walk_commands():
        app_command = getattr(hybrid, "app_command", None)
        if isinstance(app_command, app_commands.Command):
            names.add(app_command.qualified_name)
    return names


def test_command_layout() -> None:
    for cog_cls, expected in EXPECTED.items():
        assert _leaf_names(cog_cls) == expected, cog_cls.__name__


def test_playback_commands() -> None:
    names = _leaf_names(PlaybackCog)
    assert {"play", "seek", "stop", "pause", "resume", "leave"} <= names
    assert not names & REMOVED


def test_play_has_when_option() -> None:
    cog = PlaybackCog(MagicMock(), MagicMock())
    play = next(c for c in cog.walk_app_commands() if c.qualified_name == "play")
    when = next(p for p in play.parameters if p.name == "when")
    assert [c.value for c in when.choices] == ["end", "next"]
