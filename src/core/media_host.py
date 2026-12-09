"""Serve oversized media through the operator's reverse proxy."""

import asyncio
import os
import secrets
import shutil
import stat
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import quote, urlsplit

from aiohttp import web

import config
from core.clogs import logger


class MediaHost:
    def __init__(self, public_url, bind, port, directory, ttl, *, temp_directory):
        url = urlsplit(public_url)
        if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
                or url.path not in {"", "/"} or url.query or url.fragment
                or any(char.isspace() or char in '<>|' for char in public_url)):
            raise ValueError("media_host_url must be an HTTP(S) origin such as https://media.example.com.")
        if not 0 < port <= 65535 or ttl <= 0:
            raise ValueError("media_host_port and media_host_ttl_seconds must be positive and the port must fit TCP.")
        self.public_url = public_url.rstrip("/")
        self.bind = bind
        self.port = port
        self.directory = Path(directory).resolve()
        if self.directory.is_relative_to(Path(temp_directory).resolve()):
            raise ValueError("media_host_directory must be outside the bot's temporary directory.")
        self.ttl = ttl
        self.runner = None
        self.cleanup_task = None

    @classmethod
    def from_config(cls, temp_directory):
        public_url = getattr(config, "media_host_url", None)
        if public_url:
            return cls(public_url,
                       getattr(config, "media_host_bind", "127.0.0.1"),
                       getattr(config, "media_host_port", 8090),
                       getattr(config, "media_host_directory", "hosted-media"),
                       getattr(config, "media_host_ttl_seconds", 86400),
                       temp_directory=temp_directory)
        return None

    async def start(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        await asyncio.to_thread(self.remove_expired, include_partial=True)
        app = web.Application()
        app.router.add_get(r"/media/{token:[0-9a-f]{32}}/{filename}", self.download)
        self.runner = web.AppRunner(app, access_log=None)
        try:
            await self.runner.setup()
            await web.TCPSite(self.runner, self.bind, self.port).start()
        except BaseException:
            await self.close()
            raise
        self.cleanup_task = asyncio.create_task(self.cleanup_loop())
        logger.info("Media download server listening on %s:%d", self.bind, self.port)

    async def close(self):
        if self.cleanup_task is not None:
            self.cleanup_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.cleanup_task
            self.cleanup_task = None
        if self.runner is not None:
            await self.runner.cleanup()
            self.runner = None

    async def publish(self, source, filename, spoiler=False):
        filename = (filename or Path(source).name).replace("\\", "/").rsplit("/", 1)[-1]
        filename = "".join(char for char in filename if char.isprintable()).strip(". ") or "media"
        filename = filename.encode()[:240].decode(errors="ignore")
        if spoiler and not filename.startswith("SPOILER_"):
            filename = f"SPOILER_{filename}"
        token = secrets.token_hex(16)
        await asyncio.to_thread(self.copy, source, self.directory / f"{token}.download")
        return f"{self.public_url}/media/{token}/{quote(filename, safe='')}"

    def copy(self, source, destination):
        with tempfile.NamedTemporaryFile(dir=self.directory, prefix=".mediaforge-", suffix=".part",
                                         delete=False) as partial:
            path = Path(partial.name)
        try:
            shutil.copyfile(source, path)
            os.utime(path)
            path.replace(destination)
        finally:
            path.unlink(missing_ok=True)

    async def download(self, request):
        token = request.match_info["token"]
        path = self.directory / f"{token}.download"
        try:
            info = path.lstat()
        except FileNotFoundError:
            raise web.HTTPNotFound() from None
        if not stat.S_ISREG(info.st_mode) or info.st_mtime <= time.time() - self.ttl:
            raise web.HTTPNotFound()
        filename = quote(request.match_info["filename"].replace("/", "_").replace("\\", "_"), safe="")
        return web.FileResponse(path, headers={
            "Content-Type": "application/octet-stream",
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        })

    def remove_expired(self, *, include_partial=False):
        cutoff = time.time() - self.ttl
        paths = list(self.directory.glob("*.download"))
        if include_partial:
            paths.extend(self.directory.glob(".mediaforge-*.part"))
        for path in paths:
            try:
                if path.lstat().st_mtime <= cutoff:
                    path.unlink()
            except FileNotFoundError:
                continue
            except OSError:
                logger.warning("Unable to remove expired hosted media.", exc_info=True)

    async def cleanup_loop(self):
        while True:
            await asyncio.sleep(min(self.ttl, 300))
            await asyncio.to_thread(self.remove_expired)
