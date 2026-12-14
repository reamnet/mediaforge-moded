import aiosqlite

import config
from core.clogs import logger

db: aiosqlite.Connection | None = None


async def init_database():
    global db
    logger.debug("database connecting")
    db = await aiosqlite.connect(config.db_filename)


async def close_database():
    global db
    if db is None:
        return
    logger.debug("database disconnecting")
    await db.close()
    db = None
