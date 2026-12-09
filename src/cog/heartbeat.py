from discord.ext import commands, tasks

import config
from core.clogs import logger
from utils.common import fetch


class Heartbeat(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        if getattr(config, "heartbeaturl", None):
            # all exceptions should be handled
            self.heartbeat.clear_exception_types()
            self.heartbeat.add_exception_type(Exception)
            self.heartbeat.start()

    def cog_unload(self):
        self.heartbeat.cancel()

    @tasks.loop(seconds=getattr(config, "heartbeatfrequency", 60))
    async def heartbeat(self):
        await fetch(config.heartbeaturl)
        logger.debug("Successfully sent heartbeat.")
