"""Serve oversized media through the operator's reverse proxy."""

import asyncio
import json
import os
import secrets
import shutil
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from urllib.parse import quote, urlsplit

from aiohttp import web

import config
from core.clogs import logger


class MediaHost:
    def __init__(self, public_url, bind, port, directory, log_directory, *, temp_directory):
        url = urlsplit(public_url)
        if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
                or url.path not in {"", "/"} or url.query or url.fragment
                or any(char.isspace() or char in '<>|' for char in public_url)):
            raise ValueError("media_host_url must be an HTTP(S) origin such as https://media.example.com.")
        if not 0 < port <= 65535:
            raise ValueError("media_host_port must be a valid TCP port.")
        self.public_url = public_url.rstrip("/")
        self.bind = bind
        self.port = port
        self.directory = Path(directory).resolve()
        self.log_directory = Path(log_directory).resolve()
        temp_directory = Path(temp_directory).resolve()
        if any(path.is_relative_to(other) or other.is_relative_to(path)
               for path, other in ((self.directory, self.log_directory), (self.directory, temp_directory),
                                   (self.log_directory, temp_directory))):
            raise ValueError("The hosted media, audit log, and temporary directories must be separate.")
        self.audit_log = self.log_directory / "uploads.jsonl"
        self.audit_lock = Lock()
        self.runner = None

    @classmethod
    def from_config(cls, temp_directory):
        public_url = getattr(config, "media_host_url", None)
        if public_url:
            return cls(public_url,
                       getattr(config, "media_host_bind", "127.0.0.1"),
                       getattr(config, "media_host_port", 8090),
                       getattr(config, "media_host_directory", "hosted-media"),
                       getattr(config, "media_host_log_directory", "hosted-media-logs"),
                       temp_directory=temp_directory)
        return None

    async def start(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.log_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.open_audit_log().close()
        app = web.Application()
        app.router.add_get(r"/media/{token:[0-9a-f]{32}}/{filename}", self.download)
        self.runner = web.AppRunner(app, access_log=None)
        try:
            await self.runner.setup()
            await web.TCPSite(self.runner, self.bind, self.port).start()
        except BaseException:
            await self.close()
            raise
        logger.info("Media download server listening on %s:%d", self.bind, self.port)

    async def close(self):
        if self.runner is not None:
            await self.runner.cleanup()
            self.runner = None

    async def publish(self, source, filename, spoiler, *, author, guild, channel, command):
        filename = (filename or Path(source).name).replace("\\", "/").rsplit("/", 1)[-1]
        filename = "".join(char for char in filename if char.isprintable()).strip(". ") or "media"
        filename = filename.encode()[:240].decode(errors="ignore")
        if spoiler and not filename.startswith("SPOILER_"):
            filename = f"SPOILER_{filename}"
        token = secrets.token_hex(16)
        entry = {
            "media_id": token,
            "filename": filename,
            "user_id": str(author.id),
            "username": str(author),
            "guild_id": str(guild.id) if guild is not None else None,
            "guild_name": guild.name if guild is not None else None,
            "channel_id": str(channel.id),
            "command": command,
        }
        await asyncio.to_thread(self.store, source, self.directory / f"{token}.download", entry)
        return f"{self.public_url}/media/{token}/{quote(filename, safe='')}"

    def store(self, source, destination, entry):
        with tempfile.NamedTemporaryFile(dir=self.directory, prefix=".mediaforge-", suffix=".part",
                                         delete=False) as partial:
            path = Path(partial.name)
        try:
            shutil.copyfile(source, path)
            entry["size_bytes"] = path.stat().st_size
            entry["timestamp"] = datetime.now(timezone.utc).isoformat()
            path.replace(destination)
            try:
                with self.audit_lock, self.open_audit_log() as log:
                    log.write(json.dumps(entry) + "\n")
                    log.flush()
                    os.fsync(log.fileno())
            except OSError:
                destination.unlink(missing_ok=True)
                raise
        finally:
            path.unlink(missing_ok=True)

    def open_audit_log(self):
        fd = os.open(self.audit_log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        return os.fdopen(fd, "a", encoding="utf-8")

    async def download(self, request):
        token = request.match_info["token"]
        path = self.directory / f"{token}.download"
        try:
            info = path.lstat()
        except FileNotFoundError:
            raise web.HTTPNotFound() from None
        if not stat.S_ISREG(info.st_mode):
            raise web.HTTPNotFound()
        filename = quote(request.match_info["filename"].replace("/", "_").replace("\\", "_"), safe="")
        return web.FileResponse(path, headers={
            "Content-Type": "application/octet-stream",
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        })
