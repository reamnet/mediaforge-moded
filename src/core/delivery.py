"""Choose how a media result reaches Discord users."""

import asyncio
import os
from contextlib import closing
from pathlib import Path

import discord

import config
from core.clogs import logger
from core.video_preview import is_gif, prepare_preview
from processing.ffmpeg.ensuresize import assurefilesize
from processing.run_command import CMDError


def discord_limit(ctx):
    limit = config.file_upload_limit
    if ctx.interaction and (interaction_limit := getattr(ctx.interaction, "filesize_limit", None)):
        return min(limit, interaction_limit)
    if ctx.guild:
        return min(limit, ctx.guild.filesize_limit)
    return limit


async def prepare_media(ctx, file, original=None):
    return await assurefilesize(file, original, limit=discord_limit(ctx),
                                allow_oversize=getattr(ctx.bot, "media_host", None) is not None)


async def publish_media(ctx, host, file, filename, spoiler, video_preview):
    preview = None
    if video_preview and not spoiler:
        try:
            preview = await prepare_preview(file)
        except (CMDError, OSError, ValueError, IndexError):
            logger.warning("Could not generate a hosted video preview. Sharing the download link.", exc_info=True)
    url = await host.publish(file, filename, spoiler, author=ctx.author, guild=ctx.guild, channel=ctx.channel,
                             command=ctx.command.qualified_name if ctx.command else None,
                             preview=preview, video=video_preview)
    return url, preview is not None


async def send_media(ctx, file, *, content="", message=None, filename=None, spoiler=False,
                     video_preview=False, host_on_missing_permission=False):
    host = getattr(ctx.bot, "media_host", None)
    spoiler = spoiler or (filename or Path(file).name).startswith("SPOILER_")
    published = None
    # Like Video2Gif, let Discord decide whether an upload below the configured cutoff fits.
    gif = (filename or Path(file).name).lower().endswith(".gif") and await asyncio.to_thread(is_gif, file)
    limit = config.file_upload_limit if gif else discord_limit(ctx)
    reason = f"Hosted because this GIF exceeds the {limit / 1_000_000:g} MB direct-upload limit."
    if host and video_preview and getattr(config, "download_keep_attachments", False):
        published = await publish_media(ctx, host, file, filename, spoiler, video_preview)
    if not (host and os.path.getsize(file) > limit):
        try:
            with closing(discord.File(file, filename=filename, spoiler=spoiler)) as attachment:
                if message is not None:
                    return await message.edit(content=content, attachments=[attachment])
                return await ctx.reply(content, file=attachment)
        except discord.HTTPException as exc:
            size_error = exc.status == 413 or exc.code == 40005
            permission_error = exc.status == 403 and (gif or (host_on_missing_permission and exc.code == 50013))
            if not host or not (size_error or permission_error):
                raise
            reason = ("Hosted because Discord denied the attachment upload. Check the bot's Attach Files permission."
                      if permission_error else "Hosted because Discord rejected the attachment as too large.")

    url, has_preview = published or await publish_media(ctx, host, file, filename, spoiler, video_preview)
    if gif and not spoiler:
        # A bare link lets Discord render the original animation at its actual quality.
        title = discord.utils.escape_markdown(discord.utils.escape_mentions(Path(filename or file).name))
        hosted = f"**{title}**\n{reason}\n{url}\nHosted with no automatic expiry."
    elif has_preview:
        hosted = f"Watch or download: {url}"
    else:
        link = f"||<{url}>||" if spoiler else f"<{url}>"
        hosted = f"Download hosted media {link}"
    if content and len(content) + len(hosted) < 2000:
        hosted = f"{content}\n{hosted}"
    if message is not None:
        return await message.edit(content=hosted, attachments=[])
    return await ctx.reply(hosted)
