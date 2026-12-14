"""Choose how a media result reaches Discord users."""

import asyncio
import os
from contextlib import closing
from io import BytesIO
from pathlib import Path

import discord

import config
from core.clogs import logger
from core.video_preview import GIF_PREVIEW_BYTES, gif_preview, is_gif, prepare_preview
from processing.common import NonBugError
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
    can_attach = True
    size = os.path.getsize(file)
    if host and video_preview and getattr(config, "download_keep_attachments", False):
        published = await publish_media(ctx, host, file, filename, spoiler, video_preview)
    if not (host and size > discord_limit(ctx)):
        try:
            with closing(discord.File(file, filename=filename, spoiler=spoiler)) as attachment:
                if message is not None:
                    return await message.edit(content=content, attachments=[attachment])
                return await ctx.reply(content, file=attachment)
        except discord.HTTPException as exc:
            size_error = exc.status == 413 or exc.code == 40005
            permission_error = host_on_missing_permission and exc.status == 403 and exc.code == 50013
            if not host or not (size_error or permission_error):
                raise
            can_attach = not permission_error

    url, has_preview = published or await publish_media(ctx, host, file, filename, spoiler, video_preview)
    gif = not spoiler and url.lower().endswith(".gif") and await asyncio.to_thread(is_gif, file)
    link = url if has_preview or gif else f"<{url}>"
    if spoiler:
        link = f"||{link}||"
    hosted = f"Watch or download: {link}" if has_preview else f"Download hosted media {link}"
    if content and len(content) + len(hosted) < 2000:
        hosted = f"{content}\n{hosted}"
    # Discord may skip unfurling large images. Attach a small sample alongside the original URL.
    if gif and can_attach and size > GIF_PREVIEW_BYTES:
        try:
            data = await gif_preview(file, discord_limit(ctx))
        except (NonBugError, TimeoutError, OSError, ValueError):
            logger.warning("Could not generate a GIF preview. Sharing the full link.", exc_info=True)
        else:
            embed = discord.Embed(title="Animated preview · Open full GIF", url=url)
            embed.set_image(url="attachment://preview.gif")
            try:
                with closing(discord.File(BytesIO(data), filename="preview.gif")) as sample:
                    if message is not None:
                        return await message.edit(content=hosted, attachments=[sample], embed=embed)
                    return await ctx.reply(hosted, file=sample, embed=embed)
            except discord.HTTPException as exc:
                if exc.status not in (400, 403, 413):
                    raise
                logger.warning("Discord rejected the GIF preview. Sharing the full link.")
    if message is not None:
        return await message.edit(content=hosted, attachments=[])
    return await ctx.reply(hosted)
