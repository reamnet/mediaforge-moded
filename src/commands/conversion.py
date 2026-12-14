import asyncio
import shlex
import typing
from collections import OrderedDict
from contextlib import asynccontextmanager, suppress
from copy import copy
from functools import partial
from pathlib import Path
from urllib.parse import unquote, urlsplit

import aiohttp
import discord
import emojis
import regex as re
from discord import app_commands
from discord.ext import commands

import config
import processing.ffmpeg.conversion
import processing.ffmpeg.ffprobe
import utils.discordmisc
import utils.web
from core import queue
from core.delivery import prepare_media, send_media
from core.process import process
from processing.common import NonBugError
from processing.ffmpeg.parallel_gif import GifSettings
from processing.mediatype import VIDEO, AUDIO, IMAGE, GIF
from processing.ytdlp import VideoDownloader
from utils import scandiscord
from utils.common import prefix_function
from utils.dpy import UnicodeEmojisConverter
from utils.public_video import PublicResolver, public_http_url, save_public_video


class Conversion(commands.Cog, name="Conversion"):
    """
    Commands to convert media types and download internet-hosted media.
    """

    def __init__(self, bot):
        self.bot = bot
        self.downloader = VideoDownloader()
        self.update_task = None
        self.video_workers = asyncio.Semaphore(max(1, getattr(config, "video_workers", 2)))
        self.gif_diagnostics = OrderedDict()
        self.gif_context_menu = app_commands.ContextMenu(name="Convert to GIF", callback=self.convert_message_to_gif)

    async def cog_load(self):
        self.bot.tree.add_command(self.gif_context_menu)
        if self.downloader.directory is not None:
            self.update_task = asyncio.create_task(self.downloader.maintain())

    async def cog_unload(self):
        self.bot.tree.remove_command(self.gif_context_menu.name, type=discord.AppCommandType.message)
        if self.update_task is not None:
            self.update_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.update_task

    @asynccontextmanager
    async def video_slot(self, ctx):
        guild_ids = getattr(config, "video_allowed_guild_ids", ())
        if guild_ids and (not ctx.guild or ctx.guild.id not in guild_ids):
            raise commands.CheckFailure("Video commands are disabled in this server.")
        if self.video_workers.locked():
            raise NonBugError("The video workers are busy. Try again when another job finishes.")
        try:
            async with self.video_workers, asyncio.timeout(getattr(config, "video_job_timeout", 300)):
                yield
        except TimeoutError:
            raise NonBugError("The video job timed out. Try a shorter clip or smaller file.") from None

    def diagnostics(self, channel_id):
        values = self.gif_diagnostics.setdefault(channel_id, [0, 0, 0])
        self.gif_diagnostics.move_to_end(channel_id)
        if len(self.gif_diagnostics) > 1024:
            self.gif_diagnostics.popitem(last=False)
        return values

    @commands.Cog.listener()
    async def on_message(self, message):
        if not message.author.bot and not message.webhook_id:
            values = self.diagnostics(message.channel.id)
            values[0] += 1
            values[1] += bool(message.content)

    @commands.Cog.listener()
    async def on_command(self, ctx):
        if not ctx.interaction and ctx.command.name in {"gif", "togif", "gifurl", "gifhelp"}:
            self.diagnostics(ctx.channel.id)[2] += 1

    async def convert_message_to_gif(self, interaction: discord.Interaction, message: discord.Message):
        await self.convert_interaction_gif(interaction, scandiscord.video_attachment(message), require_attachment=True)

    @app_commands.command(name="gif", description="Convert an attached video or video URL to a GIF.")
    @app_commands.describe(start="Start time in seconds", duration="Clip length in seconds")
    async def slash_gif(self, interaction: discord.Interaction, video: discord.Attachment | None = None,
                        url: str | None = None,
                        quality: typing.Literal["low", "medium", "high", "original"] = "medium",
                        start: app_commands.Range[float, 0] = 0,
                        duration: app_commands.Range[float, 0] | None = None):
        await self.convert_interaction_gif(interaction, video, quality=quality, start=start, duration=duration, url=url)

    async def convert_interaction_gif(self, interaction, video, *, require_attachment=False,
                                      quality="medium", start=0, duration=None, url=None):
        ctx = await self.bot.get_context(interaction)
        if ctx.message.author.id != interaction.user.id:
            ctx.message = copy(ctx.message)
            ctx.message.author = interaction.user
            ctx.author = interaction.user
        try:
            if not await self.bot.can_run(ctx):
                raise commands.CheckFailure("You cannot run this command here.")
            if require_attachment and video is None:
                raise NonBugError("This message has no video attachment.")
            await self.convert_gif(ctx, video, quality, start, duration, url)
        except commands.CommandError as exc:
            self.bot.dispatch("command_error", ctx, exc)
        except Exception as exc:
            self.bot.dispatch("command_error", ctx, commands.CommandInvokeError(exc))

    async def download_gif_video(self, url):
        direct = await save_public_video(url)
        if direct is not None:
            return direct, Path(unquote(urlsplit(url).path)).stem
        await self.check_video_source(url)
        return await self.downloader.download(url, "video")

    async def convert_gif(self, ctx, video=None, quality=None, start=0, duration=None, url=None):
        if video is not None and url:
            raise NonBugError("Choose either a video attachment or a URL.")
        if video is None and not url:
            if ctx.interaction:
                await ctx.defer()
            video, url = await self.find_gif_source(ctx)
        loader = partial(self.download_gif_video, url) if url else None
        async with self.video_slot(ctx):
            if quality is None and not start and duration is None:
                await process(ctx, processing.ffmpeg.conversion.videotogif, [[VIDEO]], slashfiles=video,
                              video_loader=loader, host_on_missing_permission=True, clip_quality="standard")
                return
            await process(ctx, processing.ffmpeg.conversion.video_clip_to_gif, [[VIDEO]],
                          quality or "medium", start, duration, slashfiles=video, resize=False,
                          video_loader=loader, host_on_missing_permission=True, clip_quality=quality or "medium")

    @commands.hybrid_command(aliases=["filename", "name", "setname"])
    async def rename(self, ctx, filename: str, media: discord.Attachment | None = None):
        """
        Renames media.
        Note: Discord's spoiler feature is dependent on filenames starting with "SPOILER_". renaming files may
        unspoiler them.

        :param ctx: discord context
        :param filename: the new name of the file
        :param media: Any valid media.
        """
        await process(ctx, lambda x: x, [[VIDEO, IMAGE, GIF, AUDIO]], slashfiles=media, name=filename)

    @commands.hybrid_command(aliases=["spoil", "censor", "cw", "tw"])
    async def spoiler(self, ctx, media: discord.Attachment | None = None):
        """
        Spoilers media.

        :param ctx: discord context
        :param media: Any valid media.
        """
        await process(ctx, lambda x: x, [[VIDEO, IMAGE, GIF, AUDIO]], slashfiles=media, spoiler=True)

    @commands.hybrid_command(aliases=["avatar", "pfp", "profilepicture", "profilepic", "ayowhothismf", "av"])
    async def icon(self, ctx, *, body=None):
        """
        Grabs the icon url of a Discord user or server.

        This command works off IDs. user mentions contain the ID
        internally so mentioning a user will work. To get the icon of a guild, copy the guild id and use that as
        the parameter. To get the icon of a webhook message, copy the message ID and ***in the same channel as
        the message*** use the message ID as the parameter. This will also work for normal users though i have no
        idea why you'd do it that way.


        :param ctx: discord context
        :param body: must contain a user, guild, or message ID. if left blank, the author's avatar will be sent.
        """
        if body is None:
            result = [await utils.discordmisc.iconfromsnowflakeid(ctx.author.id, self.bot, ctx)]
        else:
            id_regex = re.compile(r'([0-9]{15,20})')
            tasks = []
            for m in re.finditer(id_regex, body):
                tasks.append(utils.discordmisc.iconfromsnowflakeid(int(m.group(0)), self.bot, ctx))
            result = await asyncio.gather(*tasks)
            result = list(filter(None, result))  # remove Nones
        if result:
            await ctx.reply("\n".join(result)[0:2000])
        else:
            await ctx.send(f"{config.emojis['warning']} No valid user, guild, or message ID found.")

    @commands.hybrid_command(
        aliases=["youtube", "youtubedownload", "youtubedl", "ytdownload", "download", "get", "dl", "vid", "ytdl"])
    async def videodl(self, ctx, videourl: str | None = None, videoformat: typing.Literal["video", "audio"] = "video"):
        """
        Downloads a web hosted video from sites like youtube.
        Any site here works: https://ytdl-org.github.io/youtube-dl/supportedsites.html

        :param ctx: discord context
        :param videourl: A URL or search term. Leave empty to use media from the conversation.
        :param videoformat: download audio or video.
        """
        if ctx.interaction and not videourl:
            await ctx.defer()
        videourl = videourl.strip().strip("<>") if videourl else await scandiscord.video_download_source(ctx)
        if not videourl:
            raise NonBugError("Paste a video URL, attach a video, or reply to a message containing one.")
        async with self.video_slot(ctx):
            await self.deliver_video(ctx, videourl, videoformat)

    @staticmethod
    async def check_video_source(source):
        if "://" in source:
            url = public_http_url(source)
            try:
                async with asyncio.timeout(15):
                    await PublicResolver().resolve(url.raw_host, url.port)
            except (OSError, TimeoutError):
                raise NonBugError("The video host could not be reached.") from None

    async def deliver_video(self, ctx, videourl, videoformat):
        msg = await ctx.reply(f"{config.emojis['working']} Downloading from site...", mention_author=False)

        async def download():
            await self.check_video_source(videourl)
            result, title = await self.downloader.download(videourl, videoformat)
            if videoformat == "video":
                result = await processing.ffmpeg.conversion.discord_mp4(result)
            return await prepare_media(ctx, result), title

        try:
            async with utils.tempfiles.TempFileSession():
                result, title = await queue.enqueue(download())
                await msg.edit(content=f"{config.emojis['working']} Preparing delivery...")
                filename = "".join(char if char.isalnum() or char in " .-_" else "_" for char in title).strip(". ")
                source_path = urlsplit(videourl).path if "://" in videourl else ""
                spoiler = unquote(source_path).rsplit("/", 1)[-1].startswith("SPOILER_")
                await send_media(ctx, result, message=msg if ctx.interaction else None,
                                 filename=(filename or "video") + Path(result).suffix, spoiler=spoiler,
                                 video_preview=videoformat == "video" and result.endswith(".mp4"))
        finally:
            if not ctx.interaction:
                with suppress(discord.HTTPException):
                    await msg.delete()

    @commands.hybrid_command(aliases=["downloadinfo"])
    async def videoinfo(self, ctx, url: str | None = None):
        """Shows source video metadata without downloading the media."""
        if ctx.interaction:
            await ctx.defer()
        source = (url.strip().strip("<>") if url else await scandiscord.video_download_source(ctx))
        if not source:
            raise NonBugError("Paste a video URL or reply to a message containing one.")
        async with self.video_slot(ctx):
            await self.check_video_source(source)
            data = await queue.enqueue(self.downloader.info(source))
        embed = discord.Embed(title=str(data.get("title") or "Video")[:256], color=discord.Color.blue())
        embed.add_field(name="Uploader", value=str(data.get("uploader") or data.get("channel") or "Unknown")[:1024])
        embed.add_field(name="Site", value=str(data.get("extractor") or "Unknown")[:1024])
        duration = data.get("duration")
        embed.add_field(name="Duration", value=f"{int(duration)} seconds" if duration else "Unknown")
        await ctx.reply(embed=embed)

    @commands.hybrid_command(aliases=["videotogif"])
    async def togif(self, ctx, video: discord.Attachment | None = None,
                    quality: typing.Literal["low", "medium", "high", "original"] | None = None,
                    start: commands.Range[float, 0, None] = 0,
                    duration: commands.Range[float, 0, None] | None = None,
                    url: str | None = None):
        """
        Converts a video to a GIF with optional quality and trimming.

        :param ctx: discord context
        :param video: A video attachment or a video from the conversation.
        :param quality: GIF quality preset. Omit to use MediaForge's standard conversion.
        :param start: Start time in seconds.
        :param duration: Clip length in seconds.
        :param url: Public video file or page supported by yt-dlp.
        """
        await self.convert_gif(ctx, video, quality or ("medium" if url else None), start, duration, url)

    @staticmethod
    async def find_gif_source(ctx):
        source = await scandiscord.video_source(ctx)
        if source is None:
            raise NonBugError("No matching video found. Attach a video, paste a video URL, or reply to one.")
        return (None, source) if isinstance(source, str) else (source, None)

    @commands.command()
    async def gif(self, ctx, *, options: str = ""):
        """Converts a video with optional quality, URL, start, and duration."""
        presets = {"low", "medium", "high", "original"}
        parsed = {}
        try:
            tokens = shlex.split(options)
            if any(token.casefold() in {"help", "--help", "-h"} for token in tokens):
                return await ctx.invoke(self.gifhelp)
            for token in tokens:
                key, equals, value = token.partition("=")
                key = key.casefold()
                if not equals or key not in {"quality", "start", "duration"}:
                    value = token.strip("<>")
                    if value.casefold() in presets:
                        key = "quality"
                    elif value.lower().startswith(("http://", "https://")):
                        key = "url"
                    else:
                        key = "duration" if "start" in parsed else "start"
                if key in parsed:
                    raise ValueError
                if key == "quality":
                    value = value.casefold()
                    if value not in presets:
                        raise ValueError
                elif key in {"start", "duration"}:
                    value = float(value)
                parsed[key] = value
        except ValueError:
            raise commands.BadArgument("Use gif [quality] [URL] [start=seconds] [duration=seconds].") from None
        parsed.setdefault("quality", "medium")
        if "url" in parsed:
            video = scandiscord.video_attachment(ctx.message)
        else:
            video, url = await self.find_gif_source(ctx)
            if url:
                parsed["url"] = url
        await self.convert_gif(ctx, video, **parsed)

    @commands.hybrid_command()
    async def gifurl(self, ctx, url: str, quality: typing.Literal["low", "medium", "high", "original"] = "medium",
                     start: commands.Range[float, 0, None] = 0,
                     duration: commands.Range[float, 0, None] | None = None):
        """Converts a public video file or a page supported by yt-dlp to a GIF."""
        await self.convert_gif(ctx, quality=quality, start=start, duration=duration, url=url)

    @commands.hybrid_command()
    async def gifhelp(self, ctx):
        """Shows examples for attachment and URL GIF commands."""
        prefix = await prefix_function(self.bot, ctx.message, True)
        await ctx.reply("Use !gif or $gif with an attachment, a link, or a reply. "
                        f"Otherwise I look for the latest video in the last {scandiscord.HISTORY_LIMIT} messages. "
                        f"Try {prefix}gif <URL> high 12 6 for a 6-second clip starting at 12 seconds. "
                        "Video links can be direct files or pages supported by yt-dlp. "
                        "Quality: low, medium (default), high, original. "
                        "Slash users can use /gif or /togif. Right-click a video message and choose Apps → Convert to GIF.")

    @commands.hybrid_command()
    async def gifstatus(self, ctx):
        """Reports the current channel configuration and GIF command availability."""
        prefix = await prefix_function(self.bot, ctx.message, True)
        permissions = ctx.channel.permissions_for(ctx.me) if ctx.guild else discord.Permissions.all()
        can_send = permissions.send_messages_in_threads if isinstance(ctx.channel, discord.Thread) else permissions.send_messages
        events, text_events, recognized = self.gif_diagnostics.get(ctx.channel.id, (0, 0, 0))
        settings = GifSettings.from_config()
        guild_ids = getattr(config, "video_allowed_guild_ids", ())
        allowed = not guild_ids or (ctx.guild is not None and ctx.guild.id in guild_ids)
        await ctx.send(f"GIF prefixes: {', '.join(dict.fromkeys((prefix, '!', '$')))}\n"
                       f"GIF workers per clip: up to {min(settings.gif_workers, settings.ffmpeg_threads)} "
                       f"({settings.ffmpeg_threads} FFmpeg threads)\n"
                       f"Message Content intent: {self.bot.intents.message_content}\n"
                       f"Read history: {permissions.read_message_history}\nSend messages: {can_send}\n"
                       f"Attach files: {permissions.attach_files}\n"
                       f"Hosted fallback: {self.bot.media_host is not None}\n"
                       f"Video commands allowed here: {allowed}\n"
                       f"Channel messages: {events} ({text_events} with text)\n"
                       f"Recognized prefix GIF commands: {recognized}", ephemeral=True)

    @commands.hybrid_command()
    async def cleanup(self, ctx, confirmation: str = ""):
        """Removes hosted downloads when a configured storage administrator confirms."""
        if ctx.author.id not in getattr(config, "media_host_admin_ids", ()):
            raise commands.CheckFailure("Only a configured storage administrator can clean up hosted videos.")
        host = self.bot.media_host
        if host is None:
            raise NonBugError("Media hosting is disabled.")
        if confirmation.casefold() != "yes":
            await ctx.reply("Run cleanup yes to remove hosted downloader videos and break their links.")
            return
        if ctx.interaction:
            await ctx.defer(ephemeral=True)
        count = await host.cleanup_videos()
        await ctx.reply(f"Removed {count} hosted video(s). Active transfers were kept.", ephemeral=True)

    # discord fucks apng uploads, not much i can do about that
    # @commands.hybrid_command(aliases=["apng", "videotoapng", "giftoapng"])
    # async def toapng(self, ctx):
    #     """
    #     Converts a video or gif to an animated png.
    #
    #     :param ctx: discord context
    #     :param video: A video or gif.
    #     """
    #     await process(ctx, processing.ffmpeg.conversion.toapng, [[VIDEO, GIF]], resize=False)

    @commands.hybrid_command(aliases=["audio", "mp3", "tomp3", "aac", "toaac"])
    async def toaudio(self, ctx, video: discord.Attachment | None = None):
        """
        Converts a video to only audio.

        :param ctx: discord context
        :param video: A video.
        """
        await process(ctx, processing.ffmpeg.conversion.toaudio, [[VIDEO, AUDIO]], slashfiles=video)

    @commands.hybrid_command(aliases=["tenorgif", "tenormp4", "rawtenor", "tenorurl", "gifv"])
    async def gifvurl(self, ctx):
        """
        Sends the raw url for a "gifv" (a gif from a site like Tenor that is actually an mp4)
        mp4 compression is nearly invisible compared to GIF compression which is very visible

        :param ctx: discord context
        """
        file = await scandiscord.imagesearch(ctx, gifv_only=True)
        if file:
            await ctx.send(file[0])
        else:
            await ctx.send(f"{config.emojis['x']} No media found.")

    @commands.hybrid_command(aliases=["video", "giftovideo", "tomp4", "mp4"])
    async def tovideo(self, ctx, gif: discord.Attachment | None = None):
        """
        Converts a GIF to a video.

        :param ctx: discord context
        :param gif: A gif.
        """
        await process(ctx, processing.ffmpeg.conversion.giftomp4, [[GIF]], slashfiles=gif)

    @commands.hybrid_command(aliases=["png", "mediatopng"])
    async def topng(self, ctx, media: discord.Attachment | None = None):
        """
        Converts media to PNG

        :param ctx: discord context
        :param media: A video, gif, or image.
        """
        await process(ctx, processing.ffmpeg.conversion.mediatopng, [[VIDEO, GIF, IMAGE]], slashfiles=media)

    @commands.hybrid_command(aliases=["apng", "mediatoapng"])
    async def toapng(self, ctx, media: discord.Attachment | None = None):
        """
        Converts media to APNG (animated PNG)

        Note: returns a stupid ".animatedpng" extension because if MediaForge upload .png or .apng, discord seems to
        automatically trim off the animated part of the apng for no good reason.

        :param ctx: discord context
        :param media: A video or gif.
        """
        await process(ctx, processing.ffmpeg.conversion.toapng, [[VIDEO, GIF]], slashfiles=media)

    @commands.command(aliases=["emoji", "emojiimage", "emote", "emoteurl"])  # TODO: hybrid
    async def emojiurl(self, ctx, *custom_emojis: discord.PartialEmoji):
        """
        Sends the raw image for a custom Discord emoji.
        Each emoji is sent as a separate message intentionally to allow replying with a media command.

        :param ctx: discord context
        :param custom_emojis: Custom emojis to send the URL of. Be sure to put a space between them.
        """
        if emojis:
            out = []
            for emoji in custom_emojis[:5]:
                if emoji.is_custom_emoji():
                    out.append(str(emoji.url))
            await ctx.send("\n".join(out))
        else:
            raise commands.BadArgument(f"Your message doesn't contain any custom emojis!")

    @commands.hybrid_command()
    async def twemoji(self, ctx: commands.Context, *, twemojis: UnicodeEmojisConverter):
        """
        Sends the twemoji image for an emoji.
        Twemoji is the open source emoji set that discord desktop and twitter use. https://twemoji.twitter.com/

        :param ctx: discord context
        :param twemojis: Up to 5 default discord/unicode emojis
        """
        if ctx.message.reference:
            msg = ctx.message.reference.resolved.content
        urls = []
        if twemojis:
            for emoj in twemojis[:5]:
                chars = []
                for char in emoj:
                    chars.append(f"{ord(char):x}")  # get hex code of char
                chars = "-".join(chars).replace("/", "")
                urls.append(f"https://raw.githubusercontent.com/twitter/twemoji/master/assets/72x72/{chars}.png")
        else:
            raise commands.BadArgument(f"No default emojis found!")

        async def upload_url(url: str):
            try:
                await send_media(ctx, await prepare_media(ctx, await utils.web.saveurl(url)))
            except aiohttp.ClientResponseError as e:
                await ctx.reply(f"Failed to upload {url}: Code {e.status}: {e.message}")

        if urls:
            async with utils.tempfiles.TempFileSession():
                await asyncio.gather(*[upload_url(url) for url in urls])
        else:
            raise commands.BadArgument("No emoji URLs found")
