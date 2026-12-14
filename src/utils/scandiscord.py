"""Find compatible media in the invoking message, a reply, or recent channel history."""

import asyncio
import mimetypes
from urllib.parse import urlsplit

import discord
import regex as re
from discord.ext import commands

from processing.mediatype import AUDIO, GIF, IMAGE, VIDEO
from utils.tempfiles import GifvUrl


HISTORY_LIMIT = 50
VIDEO_EXTENSIONS = (".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v", ".mpeg", ".mpg",
                    ".ts", ".mts", ".m2ts", ".3gp", ".wmv", ".flv", ".ogv")


def recent_messages(ctx):
    return ctx.channel.history(limit=HISTORY_LIMIT, before=ctx.message)


async def source_messages(ctx, *, multiple=False):
    """Yield newest first. A reply selects a specific source, even if it is unavailable."""
    message = ctx.message
    yield message
    if ctx.guild:
        permissions = ctx.channel.permissions_for(ctx.author)
        if not permissions.view_channel or not permissions.read_message_history:
            return
    reference = message.reference
    reply_id = None
    try:
        if (reference and getattr(reference, "type", discord.MessageReferenceType.default)
                == discord.MessageReferenceType.default):
            if reference.channel_id != ctx.channel.id or reference.message_id is None:
                return
            reply_id = reference.message_id
            yield await ctx.channel.fetch_message(reply_id)
            if not multiple:
                return
        async for previous in recent_messages(ctx):
            if reply_id is None or previous.id != reply_id:
                yield previous
    except discord.HTTPException:
        return


def media_kind(filename, mime=None):
    name = filename.lower()
    mime = (mime or "").partition(";")[0].lower()
    if not mime or mime == "application/octet-stream":
        mime = mimetypes.guess_type(name)[0] or ""
    if mime.startswith("audio/") or name.endswith((".flac", ".m4a", ".opus", ".ogg", ".aac")):
        return AUDIO
    if mime.startswith("video/") or name.endswith(VIDEO_EXTENSIONS):
        return VIDEO
    if mime in {"image/gif", "image/apng"} or name.endswith((".gif", ".apng")):
        return GIF
    if mime.startswith("image/"):
        return IMAGE
    return None


def message_media(message, ignore):
    """Use Discord metadata to skip unrelated files without downloading them."""
    if getattr(message, "type", None) == discord.MessageType.thread_starter_message:
        message = message.reference.resolved if message.reference else None
        if not isinstance(message, discord.Message):
            return
    for attachment in message.attachments:
        if attachment not in ignore:
            kind = media_kind(attachment.filename, attachment.content_type)
            if kind:
                yield attachment.url, kind
    for embed in message.embeds:
        if embed.video and embed.video.url and embed.video.proxy_url:
            if embed.type == "gifv":
                yield GifvUrl(embed.video.url), GIF
            else:
                yield embed.video.url, VIDEO
        elif embed.image and embed.image.proxy_url:
            url = embed.image.url
            yield url, media_kind(urlsplit(url).path) or IMAGE
        elif embed.type == "image" and embed.thumbnail and embed.thumbnail.proxy_url:
            url = embed.thumbnail.url
            yield url, media_kind(urlsplit(url).path) or IMAGE
    for sticker in getattr(message, "stickers", ()):
        if sticker.format != discord.StickerFormatType.lottie:
            yield str(sticker.url), IMAGE if sticker.format == discord.StickerFormatType.png else GIF


async def imagesearch(ctx, nargs=1, ignore=None, *, inputs=None, gifv_only=False):
    """Fill missing command arguments in order, keeping the newest compatible files."""
    if inputs is None:
        inputs = [(VIDEO, AUDIO, IMAGE, GIF)] * nargs
    found = [None] * len(inputs)
    kinds = [None] * len(inputs)
    async for message in source_messages(ctx, multiple=len(inputs) > 1):
        remaining = found.count(None)
        for url, kind in message_media(message, ignore or ()):
            if gifv_only and not isinstance(url, GifvUrl):
                continue
            for index, accepted in enumerate(inputs):
                if kind in accepted and found[index] is None:
                    found[index], kinds[index] = url, kind
                    break
            else:
                # For example, the audio for addaudio may be newer than the video.
                # Move it to the audio slot when a video fills the first slot.
                for index, accepted in enumerate(inputs):
                    if kind in accepted:
                        free = next((i for i, types in enumerate(inputs)
                                     if found[i] is None and kinds[index] in types), None)
                        if free is not None:
                            found[free], kinds[free] = found[index], kinds[index]
                            found[index], kinds[index] = url, kind
                            break
            if None not in found:
                return found
        # Only look for additional inputs after a reply provided a usable file.
        if (ctx.message.reference and message is not ctx.message
                and message.id == ctx.message.reference.message_id and found.count(None) == remaining):
            return []
    return []


async def video_download_source(ctx: commands.Context) -> str | None:
    source = await video_source(ctx)
    if source is None or isinstance(source, str):
        return source
    return source.url


def message_urls(message):
    for match in re.finditer(r"https?://[^\s<>]+", getattr(message, "content", ""), re.IGNORECASE):
        url = match.group().rstrip(".,!?")
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1]
        yield url


def supported_page(url):
    # Match locally. Never fetch a series of unrelated pages while scanning history.
    from yt_dlp.extractor import gen_extractor_classes
    return any(cls.ie_key() != "Generic" and cls.suitable(url) for cls in gen_extractor_classes())


async def video_source(ctx: commands.Context) -> discord.Attachment | str | None:
    """Prefer the newest identifiable video over an unrelated link in chat."""
    fallback = None
    async for message in source_messages(ctx):
        if attachment := video_attachment(message):
            return attachment
        for url in message_urls(message):
            try:
                path = urlsplit(url).path.lower()
            except ValueError:
                continue
            if message is ctx.message or path.endswith(VIDEO_EXTENSIONS + (".m3u8", ".mpd")):
                return url
            if media_kind(path) in (IMAGE, GIF, AUDIO):
                continue
            if await asyncio.to_thread(supported_page, url):
                return url
            # Custom pages and extensionless video URLs may need yt-dlp's generic extractor.
            if fallback is None:
                fallback = url
        for embed in getattr(message, "embeds", ()):
            if embed.video and embed.video.url:
                return embed.video.url
    return fallback


def video_attachment(message: discord.Message) -> discord.Attachment | None:
    for attachment in message.attachments:
        if media_kind(attachment.filename, attachment.content_type) == VIDEO:
            return attachment
    return None
