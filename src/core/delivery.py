"""Choose how a media result reaches Discord users."""

import os
from contextlib import closing
from pathlib import Path

import discord

import config
from processing.ffmpeg.ensuresize import assurefilesize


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


async def send_media(ctx, file, *, content="", message=None, filename=None, spoiler=False):
    host = getattr(ctx.bot, "media_host", None)
    if not (host and os.path.getsize(file) > discord_limit(ctx)):
        try:
            with closing(discord.File(file, filename=filename, spoiler=spoiler)) as attachment:
                if message is not None:
                    return await message.edit(content=content, attachments=[attachment])
                return await ctx.reply(content, file=attachment)
        except discord.HTTPException as exc:
            # Discord can enforce a smaller limit than the one available in the context.
            if not host or (exc.status != 413 and exc.code != 40005):
                raise

    url = await host.publish(file, filename, spoiler, author=ctx.author, guild=ctx.guild, channel=ctx.channel,
                             command=ctx.command.qualified_name if ctx.command else None)
    link = f"<{url}>"
    if spoiler or (filename or Path(file).name).startswith("SPOILER_"):
        link = f"||{link}||"
    hosted = f"Download oversized media {link}"
    if content and len(content) + len(hosted) < 2000:
        hosted = f"{content}\n{hosted}"
    if message is not None:
        return await message.edit(content=hosted, attachments=[])
    return await ctx.reply(hosted)
