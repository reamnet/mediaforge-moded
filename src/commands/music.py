"""BeatDock-style music commands registered on MediaForge's Discord account."""

# discord.py reads FlagConverter annotations from the class namespace on Python 3.14.
from __future__ import annotations

import asyncio
import json
import os
import random
import re
from dataclasses import dataclass
from pathlib import Path

import aiohttp
import discord
from discord.ext import commands
from yarl import URL

import config
from core import database
from core.clogs import logger
from core.music import MusicError, MusicService, discord_audio_url
from core.project import REPOSITORY_URL
from processing.common import NonBugError
from utils.scandiscord import message_urls, recent_messages

MUSIC_FILTERS = {
    "bassboost": ("equalizer", (.2, .15, .08, .03)),
    "bassboost_low": ("equalizer", (.09, .07, .03)),
    "bassboost_high": ("equalizer", (.45, .32, .18, .1)),
    "rock": ("equalizer", (.16, .11, .04, -.08, -.09, -.04, .04, .11, .15, .14)),
    "pop": ("equalizer", (-.04, .03, .07, .13, .13, .09, .04, -.04)),
    "electronic": ("equalizer", (.23, .19, .08, -.02, -.08, -.04, .02, .1, .13)),
    "gaming": ("equalizer", (-.1, -.09, -.06, .02, .11, .17, .12, .08)),
    "classic": ("equalizer", (.1, .08, .05, -.02, -.05, -.02, .06, .11, .15)),
    "fullsound": ("equalizer", (.12, .11, .09, .07, .04, .04, .05, .08, .13, .14)),
    "bettermusic": ("equalizer", (.11, .08, .04, 0, -.04, 0, .06, .08)),
    "nightcore": ("timescale", {"speed": 1.25, "pitch": 1.18, "rate": 1.0}),
    "vaporwave": ("timescale", {"speed": .83, "pitch": .82, "rate": 1.0}),
    "8d": ("rotation", {"rotationHz": .2}),
    "karaoke": ("karaoke", {"level": 1.0, "monoLevel": 1.0, "filterBand": 220, "filterWidth": 100}),
    "tremolo": ("tremolo", {"frequency": 4.0, "depth": .5}),
    "vibrato": ("vibrato", {"frequency": 4.0, "depth": .5}),
    "lowpass": ("lowPass", {"smoothing": 20.0}),
}


@dataclass(frozen=True)
class MusicSettings:
    url: URL | None
    password: str
    public_nodes: bool
    public_hosts: tuple
    spotify: bool
    language: str
    roles: frozenset
    volume: int
    autoplay: bool
    autoplay_count: int
    search_platform: str
    queue_limit: int
    idle_timeout: int
    empty_timeout: int
    token_provider: URL | None

    @classmethod
    def from_config(cls):
        raw_url = os.getenv("MUSIC_LAVALINK_URL", getattr(config, "music_lavalink_url", None) or "")
        password = os.getenv("MUSIC_LAVALINK_PASSWORD", getattr(config, "music_lavalink_password", "") or "")
        public = getattr(config, "music_public_nodes", False)
        if not raw_url and not public:
            return None
        url = URL(raw_url) if raw_url else None
        if url and (url.scheme not in {"http", "https"} or not url.host or url.user is not None
                    or url.path != "/" or url.query or url.fragment or not password):
            raise ValueError("Use a Lavalink HTTP(S) origin and a separate music_lavalink_password.")
        language = getattr(config, "music_language", "en")
        if language not in {"en", "es", "it", "tr", "pt-BR"}:
            raise ValueError("music_language must be en, es, it, tr, or pt-BR.")
        platform = getattr(config, "music_search_platform", "ytmsearch")
        if platform not in {"ytmsearch", "ytsearch", "scsearch", "spsearch"}:
            raise ValueError("Unknown music_search_platform.")
        spotify = (os.getenv("SPOTIFY_ENABLED", "").casefold() == "true"
                   or getattr(config, "music_spotify_enabled", False))
        if platform == "spsearch" and not spotify:
            raise ValueError("Enable Spotify support to use spsearch.")
        raw_provider = os.getenv("MUSIC_BGUTIL_URL", getattr(config, "music_pot_provider_url", None) or "")
        provider = URL(raw_provider) if raw_provider else None
        if provider and (provider.scheme not in {"http", "https"} or not provider.host or provider.user is not None
                         or provider.path != "/" or provider.query or provider.fragment):
            raise ValueError("The music token provider must be an HTTP(S) origin.")
        return cls(url, password, public, tuple(host.lower().rstrip(".") for host in
                                               getattr(config, "music_public_node_hosts", ())),
                   spotify, language, frozenset(getattr(config, "music_allowed_role_ids", ())),
                   min(100, max(0, getattr(config, "music_default_volume", 80))),
                   getattr(config, "music_autoplay_default", False),
                   max(1, getattr(config, "music_autoplay_count", 25)), platform,
                   max(1, getattr(config, "music_queue_limit", 500)),
                   max(5, getattr(config, "music_idle_seconds", 30)),
                   max(5, getattr(config, "music_empty_channel_seconds", 60)), provider)


def plain(text, limit=100):
    return discord.utils.escape_mentions(discord.utils.escape_markdown(str(text)))[:limit]


def duration(ms):
    seconds = max(0, ms // 1000)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


class MusicView(discord.ui.View):
    def __init__(self, cog, guild_id, *, owner_id=None):
        super().__init__(timeout=180)
        self.cog = cog
        self.guild_id = guild_id
        self.owner_id = owner_id

    async def interaction_check(self, interaction):
        try:
            if interaction.guild_id != self.guild_id or self.owner_id not in {None, interaction.user.id}:
                raise MusicError("SEARCH_NOT_YOUR_SESSION")
            self.cog.channel_for(interaction.user, interaction.guild)
            async with database.db.execute("SELECT 1 FROM bans WHERE user=?", (interaction.user.id,)) as cursor:
                if await cursor.fetchone() and not await self.cog.bot.is_owner(interaction.user):
                    raise MusicError("NO_PERMISSION")
        except MusicError as exc:
            await interaction.response.send_message(self.cog.t(exc.key), ephemeral=True)
            return False
        return True

    async def on_error(self, interaction, error, item):
        key = error.key if isinstance(error, MusicError) else "LAVALINK_UNAVAILABLE"
        if not isinstance(error, MusicError):
            logger.warning("Music interaction failed (%s).", type(error).__name__)
        if interaction.response.is_done():
            await interaction.followup.send(self.cog.t(key), ephemeral=True)
        else:
            await interaction.response.send_message(self.cog.t(key), ephemeral=True)

    def button(self, label, callback, *, disabled=False):
        item = discord.ui.Button(label=label, disabled=disabled)
        item.callback = callback
        self.add_item(item)

    def select(self, placeholder, labels, callback):
        item = discord.ui.Select(placeholder=placeholder, options=[
            discord.SelectOption(label=label[:100], value=str(i)) for i, label in enumerate(labels)
        ])

        async def choose(interaction):
            await callback(interaction, int(item.values[0]))

        item.callback = choose
        self.add_item(item)


class TrackView(MusicView):
    def __init__(self, cog, guild_id, tracks, *, owner_id=None, player=None):
        super().__init__(cog, guild_id, owner_id=owner_id)
        self.tracks = list(tracks)
        self.player = player
        self.page_size = 9 if player else 5
        if player is None:
            self.timeout = 1800
        self.page = 0
        self.rebuild()

    def rebuild(self):
        self.clear_items()
        visible = self.tracks[self.page * self.page_size:(self.page + 1) * self.page_size]
        key = "QUEUE_SELECT_PLACEHOLDER" if self.player else "SEARCH_SELECT_PLACEHOLDER"
        if visible:
            self.select(self.cog.t(key), [track.title for track in visible], self.choose)
        if len(self.tracks) > self.page_size:
            self.button("◀", self.previous, disabled=self.page == 0)
            self.button("▶", self.next, disabled=(self.page + 1) * self.page_size >= len(self.tracks))
        if self.player is None:
            self.button(self.cog.t("SEARCH_CANCEL"), self.cancel)

    def embed(self):
        offset = self.page * self.page_size
        tracks = self.tracks[offset:offset + self.page_size]
        text = "\n".join(f"{offset + i + 1}. {plain(track.title)} · {plain(track.artist, 50)} · {duration(track.length)}"
                         for i, track in enumerate(tracks))
        title = self.cog.t("QUEUE_HEADER", len(self.tracks)) if self.player else self.cog.t("SEARCH_RESULTS_TITLE")
        embed = discord.Embed(title=title, description=text, color=0x0099FF)
        pages = (len(self.tracks) + self.page_size - 1) // self.page_size
        footer = "QUEUE_PAGE_FOOTER" if self.player else "SEARCH_PAGINATION_FOOTER"
        embed.set_footer(text=self.cog.t(footer, self.page + 1, pages, len(self.tracks)))
        return embed

    async def previous(self, interaction):
        self.page = max(0, self.page - 1)
        self.rebuild()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def next(self, interaction):
        self.page = min((len(self.tracks) - 1) // self.page_size, self.page + 1)
        self.rebuild()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def cancel(self, interaction):
        self.stop()
        await interaction.response.edit_message(content=self.cog.t("SEARCH_CANCELLED"), embed=None, view=None)

    async def choose(self, interaction, index):
        track = self.tracks[self.page * self.page_size + index]
        await interaction.response.defer()
        if self.player:
            await self.cog.action(interaction.user, interaction.guild, "jump", track, expected=self.player)
            text = self.cog.t("QUEUE_JUMPED", plain(track.title))
        else:
            channel = self.cog.channel_for(interaction.user, interaction.guild)
            player = await self.cog.service.enqueue(interaction.guild, channel, interaction.channel, [track])
            if player.controller:
                await self.cog.announce(player)
            text = self.cog.t("SONG_ADDED", plain(track.title))
        self.stop()
        await interaction.edit_original_response(content=text, embed=None, view=None)


class FilterView(MusicView):
    def __init__(self, cog, player):
        super().__init__(cog, player.guild_id)
        self.player = player
        self.equalizers = False
        self.rebuild()

    def rebuild(self):
        self.clear_items()
        self.names = [key for key, (family, _) in MUSIC_FILTERS.items()
                      if (family == "equalizer" and key != "bassboost") == self.equalizers]
        if not self.equalizers:
            self.names.append("reset")
        labels = [name.replace("_", " ").title() for name in self.names]
        self.select(self.cog.t("FILTER_SELECT"), labels, self.choose)
        self.button("Effects" if self.equalizers else "EQ presets", self.switch)

    async def switch(self, interaction):
        self.equalizers = not self.equalizers
        self.rebuild()
        await interaction.response.edit_message(view=self)

    async def choose(self, interaction, index):
        await interaction.response.defer()
        _, key, value = await self.cog.action(interaction.user, interaction.guild, "filter",
                                              self.names[index], expected=self.player)
        await interaction.edit_original_response(content=self.cog.t(key, value), view=self)


class PlayerView(MusicView):
    def __init__(self, cog, player):
        super().__init__(cog, player.guild_id)
        self.player = player
        for name, label in (("back", "⏮"), ("pause", "⏯"), ("skip", "⏭"), ("stop", "⏹"), ("loop", "🔁"),
                            ("shuffle", "🔀"), ("autoplay", "📻"), ("clear", "🗑"), ("queue", "📜"), ("filter", "🎛")):
            async def clicked(interaction, action=name):
                if action in {"queue", "filter"}:
                    player = self.cog.player_for(interaction.user, interaction.guild, expected=self.player)
                    if action == "queue" and player.queue:
                        view = TrackView(self.cog, player.guild_id, player.queue, player=player)
                        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)
                    elif action == "filter":
                        await interaction.response.send_message(view=FilterView(self.cog, player),
                                                                content=self.cog.filter_status(player), ephemeral=True)
                    else:
                        await interaction.response.send_message(self.cog.t("QUEUE_EMPTY"), ephemeral=True)
                    return
                await interaction.response.defer(ephemeral=True, thinking=True)
                player, key, value = await self.cog.action(interaction.user, interaction.guild, action,
                                                           expected=self.player)
                await interaction.followup.send(self.cog.t(key, value), ephemeral=True)
            self.button(label, clicked)


class PlayOptions(commands.FlagConverter, prefix="--", delimiter=" ", case_insensitive=True):
    query: str = commands.flag(positional=True, default="", description="Song, URL or Discord message link.")
    next: bool = commands.flag(default=False, description="Place the result at the front of the queue.")


async def play_source(ctx, file, query, *, service=None):
    query = query.strip().removeprefix("<").removesuffix(">")
    if file is not None:
        if query or not discord_audio_url(file.url):
            raise MusicError("AUDIO_REQUIRED")
        return file.url

    channel = ctx.channel
    message_id = None
    if query:
        link = re.fullmatch(r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/"
                            r"([0-9]{1,20})/([0-9]{1,20})/([0-9]{1,20})/?(?:\?\S*)?", query)
        if not link:
            return query
        guild_id, channel_id, message_id = map(int, link.groups())
        if guild_id != ctx.guild.id:
            raise MusicError("AUDIO_MESSAGE")
        channel = ctx.guild.get_channel_or_thread(channel_id)
    elif ctx.message.reference:
        if ctx.message.reference.channel_id != channel.id or ctx.message.reference.message_id is None:
            raise MusicError("AUDIO_MESSAGE")
        message_id = ctx.message.reference.message_id

    if channel is None or not isinstance(channel, discord.abc.Messageable):
        raise MusicError("AUDIO_MESSAGE")
    permissions = channel.permissions_for(ctx.author)
    if not permissions.view_channel or not permissions.read_message_history:
        raise MusicError("AUDIO_MESSAGE")
    if (isinstance(channel, discord.Thread) and channel.is_private()
            and not permissions.manage_threads and not channel.get_member(ctx.author.id)):
        raise MusicError("AUDIO_MESSAGE")

    def audio_url(message):
        for attachment in message.attachments:
            if discord_audio_url(attachment.url):
                return attachment.url
        for url in message_urls(message):
            if discord_audio_url(url):
                return url
            if service is not None:
                try:
                    return service.identifier(url)
                except MusicError:
                    continue
        return None

    try:
        if message_id is not None:
            if url := audio_url(await channel.fetch_message(message_id)):
                return url
        else:
            async for message in recent_messages(ctx):
                if url := audio_url(message):
                    return url
    except discord.HTTPException:
        raise MusicError("AUDIO_MESSAGE") from None
    raise MusicError("AUDIO_REQUIRED")


class Music(commands.Cog):
    """Play music in Discord voice through Lavalink."""

    def __init__(self, bot, settings):
        self.bot = bot
        self.settings = settings
        self.playloop.app_command.name = "loop"
        self.playvolume.app_command.name = "volume"
        directory = Path(__file__).resolve().parents[2] / "media" / "music-locales"
        self.messages = json.loads((directory / "en.json").read_text(encoding="utf-8"))
        self.messages.update(json.loads((directory / f"{settings.language}.json").read_text(encoding="utf-8")))
        self.service = MusicService(bot, settings, self.announce)

    async def cog_load(self):
        await self.service.start()

    async def cog_unload(self):
        await self.service.close()

    def t(self, key, *values):
        fallback = {
            "QUEUE_LIMIT": "The music queue is full.",
            "GUILD_ONLY": "Use music commands in a server.",
            "VOICE_PERMISSIONS": "I need permission to connect and speak in your voice channel.",
            "FILTER_UNKNOWN": "Choose a filter from the menu or type its preset name.",
        }
        template = self.messages.get(key, fallback.get(key, key))
        for index, value in enumerate(values):
            template = template.replace("{" + str(index) + "}", str(value))
        return template

    async def cog_command_error(self, ctx, error):
        cause = error
        while isinstance(cause, (commands.CommandInvokeError, commands.HybridCommandError,
                                 discord.app_commands.CommandInvokeError)):
            cause = cause.original
        if isinstance(cause, MusicError):
            ctx.error_handled = True
            await ctx.send(self.t(cause.key), ephemeral=bool(ctx.interaction))

    def channel_for(self, member, guild):
        if guild is None:
            raise MusicError("GUILD_ONLY")
        if self.settings.roles and not self.settings.roles.intersection(role.id for role in member.roles):
            raise MusicError("NO_PERMISSION")
        voice = getattr(member, "voice", None)
        if voice is None or voice.channel is None:
            raise MusicError("NOT_IN_VOICE")
        if not isinstance(voice.channel, discord.VoiceChannel):
            raise MusicError("VOICE_PERMISSIONS")
        permissions = voice.channel.permissions_for(guild.me)
        if not permissions.connect or not permissions.speak:
            raise MusicError("VOICE_PERMISSIONS")
        return voice.channel

    def player_for(self, member, guild, *, expected=None):
        channel = self.channel_for(member, guild)
        player = self.service.players.get(guild.id)
        if player is None or (expected is not None and player is not expected):
            raise MusicError("NOTHING_PLAYING")
        if player.channel.id != channel.id:
            raise MusicError("ERROR_SAME_VOICE_CHANNEL")
        return player

    async def announce(self, player, *, failed=False):
        # Keep a single live controller per session, as in BeatDock.
        async with player.controller_lock:
            try:
                if not player.current or self.service.players.get(player.guild_id) is not player:
                    if player.controller:
                        player.controller_view.stop()
                        player.controller_view = None
                        message, player.controller = player.controller, None
                        try:
                            await message.delete()
                        except discord.NotFound:
                            pass
                    if failed:
                        await player.text_channel.send(self.t("PLAYBACK_UNAVAILABLE"))
                    return
                embed = self.player_embed(player)
                if player.controller:
                    try:
                        await player.controller.edit(embed=embed)
                        return
                    except discord.NotFound:
                        player.controller_view.stop()
                        player.controller_view = None
                        player.controller = None
                view = PlayerView(self, player)
                view.timeout = None
                player.controller = await player.text_channel.send(embed=embed, view=view)
                player.controller_view = view
            except discord.HTTPException:
                logger.warning("Could not update the music controls.")

    def player_embed(self, player):
        track = player.current
        embed = discord.Embed(title=self.t("PAUSED" if player.paused else "NOW_PLAYING_TITLE"),
                              description=plain(track.title, 240) if track else self.t("NOTHING_PLAYING"),
                              color=0x0099FF)
        if track:
            embed.add_field(name=self.t("PLAYER_ARTIST"), value=plain(track.artist))
            embed.add_field(name=self.t("PLAYER_DURATION"), value=f"{duration(player.position)} / {duration(track.length)}")
            requester = f"<@{track.requester}>" if track.requester else self.t("AUTOPLAY_REQUESTER")
            embed.add_field(name=self.t("NOWPLAYING_REQUESTED_BY"), value=requester)
            if track.artwork:
                embed.set_thumbnail(url=track.artwork)
        embed.add_field(name=self.t("PLAYER_QUEUE_COUNT"), value=str(len(player.queue)))
        embed.add_field(name=self.t("LOOP_STATUS"), value=self.t({
            "off": "LOOP_DISABLED", "track": "LOOP_TRACK_ENABLED", "queue": "LOOP_QUEUE_ENABLED",
        }[player.repeat]))
        embed.add_field(name=self.t("AUTOPLAY_STATUS"),
                        value=self.t("AUTOPLAY_ENABLED" if player.autoplay else "AUTOPLAY_DISABLED"))
        embed.set_footer(text=self.t("PLAYER_VOLUME", player.volume))
        return embed

    def filter_status(self, player):
        return (f"{self.t('FILTER_ACTIVE')}: {', '.join(player.effects.values())}"
                if player.effects else self.t("FILTER_NONE_ACTIVE"))

    async def action(self, member, guild, name, value=None, *, expected=None):
        player = self.player_for(member, guild, expected=expected)
        async with player.lock:
            self.player_for(member, guild, expected=player)
            key = await self.change(player, name, value)
        if name != "stop" and player.controller:
            await self.announce(player)
        return player, key, value if value is not None else plain(player.current.title) if player.current else ""

    async def change(self, player, name, value):
        if name in {"skip", "back", "jump"}:
            await self.service.change_track(player, name, target=value)
            return {"skip": "SONG_SKIPPED", "back": "PLAYING_PREVIOUS", "jump": "QUEUE_JUMPED"}[name]
        if name == "pause":
            if not player.current:
                raise MusicError("NOTHING_PLAYING")
            await self.service.update(player, paused=not player.paused)
            player.paused = not player.paused
            return "PAUSED" if player.paused else "RESUMED"
        if name == "stop":
            await self.service.remove(player)
            return "STOPPED_PLAYBACK"
        if name == "clear":
            player.queue.clear()
            return "QUEUE_CLEARED"
        if name == "shuffle":
            tracks = list(player.queue)
            random.shuffle(tracks)
            player.queue.clear()
            player.queue.extend(tracks)
            return "QUEUE_SHUFFLED"
        if name == "loop":
            player.repeat = {"off": "track", "track": "queue", "queue": "off"}[player.repeat]
            return {"off": "LOOP_DISABLED", "track": "LOOP_TRACK_ENABLED", "queue": "LOOP_QUEUE_ENABLED"}[player.repeat]
        if name == "autoplay":
            player.autoplay = not player.autoplay
            return "AUTOPLAY_ENABLED" if player.autoplay else "AUTOPLAY_DISABLED"
        if name == "volume":
            await self.service.update(player, volume=value)
            player.volume = value
            return "VOLUME_SET"
        filters, effects = player.filters.copy(), player.effects.copy()
        if value == "reset":
            filters.clear()
            effects.clear()
            key = "FILTER_RESET"
        elif value not in MUSIC_FILTERS:
            raise MusicError("FILTER_UNKNOWN")
        else:
            family, params = MUSIC_FILTERS[value]
            if effects.get(family) == value:
                filters.pop(family)
                effects.pop(family)
                key = "FILTER_REMOVED"
            else:
                filters[family] = [{"band": i, "gain": gain} for i, gain in enumerate(params)] if family == "equalizer" else params
                effects[family] = value
                key = "FILTER_APPLIED"
        await self.service.update(player, filters=filters)
        player.filters, player.effects = filters, effects
        return key

    async def respond_action(self, ctx, name, value=None):
        if ctx.interaction:
            await ctx.defer(ephemeral=True)
        _, key, result = await self.action(ctx.author, ctx.guild, name, value)
        await ctx.send(self.t(key, result), ephemeral=bool(ctx.interaction))

    @commands.hybrid_command()
    @discord.app_commands.describe(file="Audio attachment, such as FLAC or MP3.")
    async def play(self, ctx, file: discord.Attachment | None = None, *, options: PlayOptions):
        """Play an audio attachment, Discord message link, music URL or search. Use --next true to play next."""
        channel = self.channel_for(ctx.author, ctx.guild)
        if ctx.interaction:
            await ctx.defer()
        source = await play_source(ctx, file, options.query, service=self.service)
        if discord_audio_url(source):
            tracks = [await self.service.load_attachment(source, ctx.author.id)]
            playlist = False
        else:
            tracks, playlist = await self.service.load(self.service.identifier(source), ctx.author.id)
        if not tracks:
            raise MusicError("NO_RESULTS")
        player = await self.service.enqueue(ctx.guild, channel, ctx.channel, tracks if playlist else tracks[:1],
                                            first=options.next)
        if player.controller:
            await self.announce(player)
        title = (tracks[0].playlist_name or f"{len(tracks)} tracks") if playlist else tracks[0].title
        key = "PLAYLIST_ADDED" if playlist else "SONG_ADDED"
        await ctx.send(self.t(key + ("_NEXT" if options.next else ""), plain(title)))

    @commands.hybrid_command()
    async def search(self, ctx, *, query: str):
        """Search for tracks and choose what to play."""
        self.channel_for(ctx.author, ctx.guild)
        if ctx.interaction:
            await ctx.defer(ephemeral=True)
        tracks, _ = await self.service.load(self.service.identifier(query), ctx.author.id)
        if not tracks:
            raise MusicError("NO_RESULTS")
        view = TrackView(self, ctx.guild.id, tracks, owner_id=ctx.author.id)
        await ctx.send(embed=view.embed(), view=view, ephemeral=bool(ctx.interaction))

    @commands.hybrid_command()
    async def pause(self, ctx):
        """Toggle pause on the current track."""
        await self.respond_action(ctx, "pause")

    @commands.hybrid_command()
    async def skip(self, ctx):
        """Skip to the next track."""
        await self.respond_action(ctx, "skip")

    @commands.hybrid_command()
    async def back(self, ctx):
        """Play the previous track again."""
        await self.respond_action(ctx, "back")

    @commands.hybrid_command()
    async def stop(self, ctx):
        """Stop the music and leave the voice channel."""
        await self.respond_action(ctx, "stop")

    @commands.hybrid_command()
    async def queue(self, ctx):
        """Show the music queue and jump to a track."""
        player = self.player_for(ctx.author, ctx.guild)
        if not player.queue:
            raise MusicError("QUEUE_EMPTY")
        view = TrackView(self, player.guild_id, player.queue, player=player)
        await ctx.send(embed=view.embed(), view=view, ephemeral=bool(ctx.interaction))

    @commands.hybrid_command()
    async def shuffle(self, ctx):
        """Shuffle the queued tracks."""
        await self.respond_action(ctx, "shuffle")

    @commands.hybrid_command()
    async def clear(self, ctx):
        """Clear the music queue."""
        await self.respond_action(ctx, "clear")

    @commands.hybrid_command()
    async def autoplay(self, ctx):
        """Toggle related tracks when the queue runs out."""
        await self.respond_action(ctx, "autoplay")

    @commands.hybrid_command()
    async def filter(self, ctx, preset: str | None = None):
        """Apply an audio filter, or show the filter menu."""
        if preset:
            await self.respond_action(ctx, "filter", preset.casefold())
        else:
            player = self.player_for(ctx.author, ctx.guild)
            await ctx.send(self.filter_status(player), view=FilterView(self, player), ephemeral=bool(ctx.interaction))

    @commands.hybrid_command()
    async def nowplaying(self, ctx):
        """Show the current track and controls."""
        player = self.player_for(ctx.author, ctx.guild)
        await ctx.send(embed=self.player_embed(player), view=PlayerView(self, player), ephemeral=bool(ctx.interaction))

    @commands.hybrid_command()
    async def lyrics(self, ctx):
        """Find lyrics for the current song using LRCLIB."""
        player = self.player_for(ctx.author, ctx.guild)
        track = player.current
        if not track:
            raise MusicError("NOTHING_PLAYING")
        if ctx.interaction:
            await ctx.defer(ephemeral=True)
        title, artist = track.title, track.artist
        try:
            async with asyncio.timeout(8):
                headers = {"User-Agent": f"MediaForge/2.0 ({REPOSITORY_URL})"}
                params = {"track_name": title, "artist_name": artist}
                if track.length:
                    params["duration"] = round(track.length / 1000)
                async with self.service.public_http.get("https://lrclib.net/api/get", params=params,
                                                        headers=headers, allow_redirects=False) as response:
                    result = await response.json() if response.status == 200 else None
                if result:
                    results = [result]
                else:
                    async with self.service.public_http.get("https://lrclib.net/api/search",
                                                            params={"q": f"{artist} {title}"}, headers=headers,
                                                            allow_redirects=False) as response:
                        results = await response.json() if response.status == 200 else []
        except (aiohttp.ClientError, TimeoutError, NonBugError, ValueError):
            results = []
        if not isinstance(results, list) or not results:
            raise MusicError("LYRICS_NOT_FOUND")
        result = results[0]
        if result.get("instrumental"):
            await ctx.send(self.t("LYRICS_INSTRUMENTAL"), ephemeral=bool(ctx.interaction))
            return
        lyrics = result.get("plainLyrics") or result.get("syncedLyrics")
        if not lyrics:
            raise MusicError("LYRICS_NOT_FOUND")
        await ctx.send(embed=discord.Embed(title=self.t("LYRICS_TITLE"), description=lyrics[:4096]),
                       ephemeral=bool(ctx.interaction))

    @commands.hybrid_group(invoke_without_command=True)
    async def music(self, ctx):
        """Music settings and playback help."""
        await ctx.send("Use play, search, pause, skip, back, stop, queue, shuffle, clear, autoplay, filter, "
                       "nowplaying, or lyrics. Use music loop and music volume for playback settings.",
                       ephemeral=bool(ctx.interaction))

    @commands.hybrid_command()
    async def playloop(self, ctx):
        """Cycle music repeat between off, track and queue."""
        await self.respond_action(ctx, "loop")

    @commands.hybrid_command()
    async def playvolume(self, ctx, level: commands.Range[int, 1, 100]):
        """Set playback volume from 1 to 100."""
        await self.respond_action(ctx, "volume", level)

    @music.command(name="loop")
    async def music_loop(self, ctx):
        """Cycle loop mode through off, track, and queue."""
        await self.respond_action(ctx, "loop")

    @music.command(name="volume")
    async def music_volume(self, ctx, level: commands.Range[int, 1, 100]):
        """Set the playback volume."""
        await self.respond_action(ctx, "volume", level)

    @music.command(name="about")
    async def music_about(self, ctx):
        """Show the music service status."""
        status = "Connected" if self.service.connected else "Disconnected"
        await ctx.send(f"MediaForge music · Lavalink {status} · {len(self.service.players)} voice session(s)\n"
                       f"{REPOSITORY_URL}", ephemeral=bool(ctx.interaction))

    @music.command(name="invite")
    async def music_invite(self, ctx):
        """Get a MediaForge invite with voice permissions."""
        permissions = discord.Permissions(379968)
        permissions.update(connect=True, speak=True)
        url = discord.utils.oauth_url(self.bot.application_id, permissions=permissions)
        await ctx.send(f"<{url}>", ephemeral=bool(ctx.interaction))

    @discord.app_commands.command(name="invite", description="Get a MediaForge invite with voice permissions.")
    async def invite_slash(self, interaction: discord.Interaction):
        permissions = discord.Permissions(379968)
        permissions.update(connect=True, speak=True)
        url = discord.utils.oauth_url(self.bot.application_id, permissions=permissions)
        await interaction.response.send_message(f"<{url}>", ephemeral=True)
