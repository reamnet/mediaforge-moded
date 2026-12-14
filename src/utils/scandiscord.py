"""
Miscellaneous helper functions for commands
"""

import json

import discord
import regex as re
from discord.ext import commands

import config
from core.clogs import logger
from utils.common import fetch
from utils.tempfiles import GifvUrl
from utils.web import contentlength


async def handlemessagesave(m: discord.Message, ignoreatts: list[discord.Attachment] | None = None):
    """
    handles saving of media from discord messages
    :param m: a discord message
    :param ignoreatts: list of discord attachments to ignore
    :return: list of file URLs detected in the message
    """
    # weird half-message thing that starts threads, get the actual parent message
    if m and m.type == discord.MessageType.thread_starter_message:
        m = m.reference.resolved if m.reference else None
    if not isinstance(m, discord.Message):
        return []
    detectedfiles = []
    if len(m.embeds):
        for embed in m.embeds:
            if embed.video and embed.video.proxy_url:
                if embed.type == "gifv":
                    detectedfiles.append(GifvUrl(embed.video.url))
                else:
                    detectedfiles.append(embed.video.url)
            elif embed.image and embed.image.proxy_url:
                detectedfiles.append(embed.image.url)
            elif embed.thumbnail and embed.thumbnail.proxy_url:
                detectedfiles.append(embed.thumbnail.url)

            # elif embed.type in ["image", "video", "audio"]:
            #     if await contentlength(embed.url):  # prevent adding youtube videos and such
            #         detectedfiles.append(embed.url)
            #     elif embed.type == "image" and await contentlength(embed.thumbnail.url):  # fix for modern embeds
            #         detectedfiles.append(embed.thumbnail.url)
    if len(m.attachments):
        for att in m.attachments:
            if ignoreatts is None or att not in ignoreatts:  # ignore duplicate atts
                if not att.filename.endswith("txt"):  # it was reading traceback attachments >:(
                    detectedfiles.append(att.url)
    if len(m.stickers):
        for sticker in m.stickers:
            if sticker.format != discord.StickerFormatType.lottie:
                detectedfiles.append(str(sticker.url))
            else:
                logger.info("lottie sticker ignored.")
            # this is commented out due to the lottie render code being buggy
            # if sticker.format == discord.StickerType.lottie:
            #     detectedfiles.append("LOTTIE|" + lottiestickers.stickerurl(sticker))
    return detectedfiles


async def imagesearch(ctx, nargs=1, ignore: list[discord.Attachment] | None = None):
    """
    searches the channel for nargs media
    :param ctx: command context
    :param nargs: amount of media to return
    :param startfiles: start the search with these files, will be ignored from the current message
    :return: list of file paths if found or empty list
    """
    messageschecked = []
    outfiles = []

    m = ctx.message
    messageschecked.append(m)
    hm = await handlemessagesave(m, ignoreatts=ignore)
    outfiles += hm
    if len(outfiles) >= nargs:
        return outfiles[:nargs]

    if ctx.message.reference:
        m = ctx.message.reference.resolved
        messageschecked.append(m)
        hm = await handlemessagesave(m)
        outfiles += hm
        if len(outfiles) >= nargs:
            return outfiles[:nargs]
    async for m in ctx.channel.history(limit=50, before=ctx.message):
        logger.debug(m.type)
        if m not in messageschecked:
            messageschecked.append(m)
            hm = await handlemessagesave(m)
            outfiles += hm
            if len(outfiles) >= nargs:
                return outfiles[:nargs]
    return []


async def video_download_source(ctx: commands.Context) -> str | None:
    source = await video_source(ctx)
    if source is None or isinstance(source, str):
        return source
    return source.url


async def video_source(ctx: commands.Context) -> discord.Attachment | str | None:
    """Find an attached video or a URL from the reply or immediately preceding message."""
    message = ctx.message

    def source_from(message):
        if attachment := video_attachment(message):
            return attachment
        match = re.search(r"https?://[^\s<>]+", message.content, re.IGNORECASE)
        if match:
            url = match.group().rstrip(".,!?")
            while url.endswith(")") and url.count(")") > url.count("("):
                url = url[:-1]
            return url
        for embed in message.embeds:
            if embed.video and embed.video.url:
                return embed.video.url
        return None

    if source := source_from(message):
        return source
    if ctx.guild and not ctx.channel.permissions_for(ctx.author).read_message_history:
        return None
    reference = message.reference
    try:
        if reference and getattr(reference, "type", discord.MessageReferenceType.default) == discord.MessageReferenceType.default:
            if reference.channel_id != ctx.channel.id or reference.message_id is None:
                return None
            previous = await ctx.channel.fetch_message(reference.message_id)
        else:
            previous = await anext(ctx.channel.history(limit=1, before=message), None)
    except discord.HTTPException:
        return None
    return source_from(previous) if previous is not None else None


def video_attachment(message: discord.Message) -> discord.Attachment | None:
    for attachment in message.attachments:
        mime = attachment.content_type or ""
        if mime.startswith("video/") or attachment.filename.lower().endswith(
                (".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v", ".mpeg", ".ts", ".3gp", ".wmv", ".flv")):
            return attachment
    return None
