import datetime
import os
from pathlib import Path

import discord
from discord.ext import commands, tasks

import config


class StatusCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.changestatus.start()
        if ready_file := os.getenv("MEDIAFORGE_READY_FILE"):
            self.ready_file = Path(ready_file)
            self.update_readiness.start()

    def cog_unload(self):
        self.changestatus.cancel()
        self.update_readiness.cancel()

    @tasks.loop(seconds=15)
    async def update_readiness(self):
        # is_ready() can stay true while a shard is reconnecting.
        shards = self.bot.shards
        if self.bot.is_ready() and shards and all(not shard.is_closed() for shard in shards.values()):
            self.ready_file.touch()
        else:
            self.ready_file.unlink(missing_ok=True)

    @tasks.loop(seconds=60)
    async def changestatus(self):
        if datetime.datetime.now().month == 12:
            game = discord.Activity(
                name=f"Christmas movies in {len(self.bot.guilds)} server{'' if len(self.bot.guilds) == 1 else 's'} 🎄 | "
                     f"{config.default_command_prefix}help",
                type=discord.ActivityType.watching)
        else:
            game = discord.Activity(
                name=f"with your media in {len(self.bot.guilds)} server{'' if len(self.bot.guilds) == 1 else 's'} | "
                     f"{config.default_command_prefix}help",
                type=discord.ActivityType.playing)
        await self.bot.change_presence(activity=game)

    @changestatus.before_loop
    async def before_printer(self):
        await self.bot.wait_until_ready()
