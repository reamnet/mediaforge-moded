"""
The entrypoint of MediaForge, containing the majority of the discord API interactions.
"""
import asyncio
# standard libs
import os
import sqlite3
import sys
import traceback

sys.path.insert(0, os.getcwd())
from core.project import REPOSITORY_URL
from utils import tempfiles

try:
    # pip libs
    import aiofiles
    import aiohttp
    from aiohttp import client_exceptions as aiohttp_client_exceptions
    import aiosqlite
    import discordlists
    import docstring_parser
    import emojis
    import humanize
    import discord
    import psutil
    import regex as re
    import requests
    import yt_dlp as youtube_dl
    import glob
    from discord.ext import commands, tasks
    # make it so processes can raise errors and that works fine
    from tblib import pickling_support

    pickling_support.install()
except ModuleNotFoundError as e:
    print("".join(traceback.format_exception(type(e), e, tb=e.__traceback__)), file=sys.stderr)
    sys.exit("MediaForge was unable to import the required libraries and files. Did you follow the self-hosting guide "
             f"on GitHub? {REPOSITORY_URL}#to-self-host-natively")

# project files
import core.database
from utils.common import *
from core.clogs import logger
from core.media_host import MediaHost
import config

# cogs
from cog.botevents import BotEventsCog
from cog.botlist import DiscordListsPost
from cog.commandchecks import CommandChecksCog
from cog.errorhandler import ErrorHandlerCog
from cog.status import StatusCog
from cog.bgpot import BgPot
from cog.heartbeat import Heartbeat

from commands.caption import Caption, GroupedCaption
from commands.conversion import Conversion
from commands.debug import Debug
from commands.image import Image
from commands.media import Media
from commands.music import Music, MusicSettings
from commands.other import Other

docker = os.environ.get('AM_I_IN_A_DOCKER_CONTAINER', False)


async def safe_reply(self: discord.Message, *args, **kwargs) -> discord.Message:
    # replies to original message if it exists, just sends in channel if it doesnt
    try:
        # retrieve this message, will throw NotFound if its not found and go to the fallback option.
        # turns out trying to send a message will close any file objects which causes problems
        await self.channel.fetch_message(self.id)
        # reference copy of .reply() since this func will override .reply()
        return await self.orig_reply(*args, **kwargs)
    # for some reason doesnt throw specific error
    # if its unrelated httpexception itll just throw again and fall to the
    # error handler hopefully
    except (discord.errors.NotFound, discord.errors.HTTPException) as e:
        if e.status == 413 or e.code == 40005:
            raise
        logger.debug(f"abandoning reply to {self.id} due to {get_full_class_name(e)}, "
                     f"sending message in {self.channel.id}.")
        # mention author
        author = self.author.mention
        if len(args):
            content = author + (args[0] or "")[:2000 - len(author)]
        else:
            content = author
        return await self.channel.send(content, **kwargs, allowed_mentions=discord.AllowedMentions(
            everyone=False, users=True, roles=False, replied_user=True))


def downloadttsvoices():
    # other misc init code (really need to organize this :p)
    if sys.platform != 'win32':
        ttspath = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tts")
        femalevoice = os.path.join(ttspath, "mycroft_voice_4.0.flitevox")
        malevoice = os.path.join(ttspath, "cmu_us_slt.flitevox")
        if not os.path.isfile(malevoice):
            logger.log(25, "Downloading male TTS voice...")
            download_sync("https://github.com/MycroftAI/mimic1/raw/development/voices/mycroft_voice_4.0.flitevox",
                          malevoice)
            logger.log(35, "Male TTS voice downloaded!")
        if not os.path.isfile(femalevoice):
            logger.log(25, "Downloading female TTS voice...")
            download_sync("https://github.com/MycroftAI/mimic1/raw/development/voices/cmu_us_slt.flitevox",
                          femalevoice)
            logger.log(35, "Female TTS voice downloaded!")
        # chmod +x (mark executable)
        mimicpath = os.path.join(ttspath, "mimic")
        os.chmod(mimicpath, os.stat(mimicpath).st_mode | 0o111)


def initdbsync():
    # create table if it doesnt exist
    # this isnt done with aiosqlite because its easier to just not do things asyncly during startup.
    syncdb = sqlite3.connect(config.db_filename)
    # setup db tables
    with syncdb:
        cur = syncdb.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='guild_prefixes'")
        if not cur.fetchall():
            syncdb.execute(
                "create table guild_prefixes ( guild int not null constraint table_name_pk primary key, "
                "prefix text not null ); "
            )
        cur = syncdb.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='bans'")
        if not cur.fetchall():
            syncdb.execute("create table bans ( user int not null constraint bans_pk primary key, banreason text );  ")
    syncdb.close()


def init():
    initdbsync()
    downloadttsvoices()
    tempfiles.init()


class MyBot(commands.AutoShardedBot):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.media_host = MediaHost.from_config(tempfiles.temp_dir)

    async def get_context(self, origin, *, cls=commands.Context):
        ctx = await super().get_context(origin, cls=cls)
        if isinstance(origin, discord.Message) and legacy_video_prefix(origin) == "?":
            aliases = {"info": "videoinfo", "i": "videoinfo", "details": "videoinfo",
                       "commands": "help", "cmds": "help"}
            if target := aliases.get((ctx.invoked_with or "").casefold()):
                ctx.command = self.get_command(target)
        return ctx

    async def close(self):
        try:
            await super().close()
        finally:
            try:
                if self.media_host is not None:
                    await self.media_host.close()
            finally:
                await core.database.close_database()

    async def setup_hook(self):
        logger.debug(f"initializing cogs")
        await core.database.init_database()
        bot_lists = getattr(config, "bot_list_data", None) or {}
        if any(entry.get("token") for entry in bot_lists.values()):
            logger.info("bot list data found. botblock will start when bot is ready.")
            await self.add_cog(DiscordListsPost(self))
        else:
            logger.debug("no bot list data found")
        music_settings = MusicSettings.from_config()
        media = Media(self)
        debug = Debug(self)
        if music_settings:
            # Reserve the music commands' names without changing standalone aliases.
            media.random.aliases = [name for name in media.random.aliases if name != "shuffle"]
            debug.shutdown.aliases = [name for name in debug.shutdown.aliases if name != "stop"]
            # Keep the media prefix commands and free BeatDock's two slash names.
            media.loop.app_command.name = "medialoop"
            media.volume.app_command.name = "mediavolume"
        # Group caption slash commands to stay within Discord's 100 global command limit.
        await asyncio.gather(
            self.add_cog(GroupedCaption(self) if music_settings else Caption(self)),
            self.add_cog(media),
            self.add_cog(Conversion(self)),
            self.add_cog(Image(self)),
            self.add_cog(Other(self)),
            self.add_cog(debug),
            self.add_cog(StatusCog(self)),
            self.add_cog(ErrorHandlerCog(self)),
            self.add_cog(CommandChecksCog(self)),
            self.add_cog(BotEventsCog(self)),
            self.add_cog(BgPot(self)),
        )
        if music_settings:
            await self.add_cog(Music(self, music_settings))
        if getattr(config, "heartbeaturl", None):
            await self.add_cog(Heartbeat(self))
        if self.media_host is not None:
            await self.media_host.start()


if __name__ == "__main__":
    if not getattr(config, "bot_token", None) or config.bot_token == "EXAMPLE_TOKEN":
        sys.exit("The bot token could not be found or hasn't been properly set. Be sure to follow the self-hosting "
                 f"guide on GitHub. {REPOSITORY_URL}#to-self-host-natively")
    discord.Message.orig_reply = discord.Message.reply
    discord.Message.reply = safe_reply
    logger.log(25, "Hello World!")
    logger.info(f"discord.py {discord.__version__}")
    if hasattr(config, "shard_count") and config.shard_count is not None:
        shard_count = config.shard_count
    else:
        shard_count = None
    # init intents
    intents = discord.Intents.all()
    intents.presences = False
    intents.members = False
    # init bot
    bot = MyBot(command_prefix=prefix_function,
                help_command=None,
                case_insensitive=True,
                shard_count=shard_count,
                guild_ready_timeout=30,
                allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=False, replied_user=True),
                intents=intents)

    init()
    logger.debug("running bot")
    # weird windows bug
    # if sys.platform == "win32":
    #     asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    # run bot
    bot.run(config.bot_token, log_handler=None)
