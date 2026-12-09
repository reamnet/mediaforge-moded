import asyncio
import os
import typing

import config

queue_enabled = config.workers != -1
if queue_enabled:
    workers = config.workers or os.cpu_count() or 1
    sem = asyncio.Semaphore(workers)
queued = 0


async def enqueue(task: typing.Coroutine):
    if not queue_enabled:
        return await task
    global queued
    queued += 1
    # only allows a certain amount of tasks inside the context at once
    # quick tests show that its roughly FIFO but there are libraries if needed
    started = False
    try:
        async with sem:
            started = True
            return await task
    finally:
        queued -= 1
        if not started:
            task.close()
