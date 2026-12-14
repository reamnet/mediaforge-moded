"""Serve oversized media through the operator's reverse proxy."""

import asyncio
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
import time
from collections import Counter
from contextlib import suppress
from datetime import datetime, timezone
from filecmp import cmp
from pathlib import Path
from threading import Lock
from urllib.parse import quote, urlsplit

from aiohttp import web

import config
from core.clogs import logger
from core.video_preview import is_gif, watch_page


class HostedFileResponse(web.FileResponse):
    def __init__(self, host, token, path, headers, *, check_gif=False):
        super().__init__(path, headers=headers)
        self.host = host
        self.token = token
        self.check_gif = check_gif
        host.readers[token] += 1

    def _get_file_path_stat_encoding(self, accept_encoding):
        info = self._path.lstat()
        return self._path if stat.S_ISREG(info.st_mode) else None, info, None

    async def prepare(self, request):
        try:
            # Check the file while it is pinned against archival or cleanup.
            if self.check_gif and await asyncio.to_thread(is_gif, self._path):
                self.content_type = "image/gif"
                self.headers["Cache-Control"] = "public, max-age=3600"
                self.headers["Content-Disposition"] = self.headers["Content-Disposition"].replace(
                    "attachment", "inline", 1)
            return await super().prepare(request)
        finally:
            self.host.readers[self.token] -= 1
            if not self.host.readers[self.token]:
                del self.host.readers[self.token]


class MediaHost:
    def __init__(self, public_url, bind, port, directory, log_directory, *, temp_directory,
                 archive_directory=None, hot_bytes=10 * 1024**3, hot_days=30):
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
        self.archive_directory = Path(archive_directory).resolve() if archive_directory else None
        if self.archive_directory is not None:
            if any(path.is_relative_to(self.archive_directory) or self.archive_directory.is_relative_to(path)
                   for path in (self.directory, self.log_directory, temp_directory)):
                raise ValueError("The hosted media archive must have its own directory.")
            if hot_bytes < 0 or hot_days < 0:
                raise ValueError("Hosted media cache limits cannot be negative.")
        self.hot_bytes = hot_bytes
        self.hot_days = hot_days
        self.archive_task = None
        self.archive_needed = asyncio.Event()
        self.storage_lock = asyncio.Lock()
        self.readers = Counter()
        self.publishing = set()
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
                       temp_directory=temp_directory,
                       archive_directory=getattr(config, "media_host_archive_directory", None),
                       hot_bytes=getattr(config, "media_host_hot_bytes", 10 * 1024**3),
                       hot_days=getattr(config, "media_host_hot_days", 30))
        return None

    async def start(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.log_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.archive_directory is not None and not self.archive_directory.is_dir():
            raise ValueError("Create or mount media_host_archive_directory before starting MediaForge.")
        self.open_audit_log().close()
        app = web.Application()
        app.router.add_get(r"/media/{token:[0-9a-f]{32}}/{filename}", self.download)
        app.router.add_get(r"/media/{token:[0-9a-f]{32}}/video/{asset:watch|play\.mp4|download\.mp4|poster\.jpg}",
                           self.video)
        self.runner = web.AppRunner(app, access_log=None)
        try:
            await self.runner.setup()
            await web.TCPSite(self.runner, self.bind, self.port).start()
        except BaseException:
            await self.close()
            raise
        if self.archive_directory is not None:
            self.archive_task = asyncio.create_task(self.archive_loop())
        logger.info("Media download server listening on %s:%d", self.bind, self.port)

    async def close(self):
        if self.archive_task is not None:
            self.archive_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.archive_task
            self.archive_task = None
        if self.runner is not None:
            await self.runner.cleanup()
            self.runner = None

    async def publish(self, source, filename, spoiler, *, author, guild, channel, command, preview=None, video=False):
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
        self.publishing.add(token)
        try:
            write = asyncio.create_task(asyncio.to_thread(
                self.store, source, self.directory / f"{token}.download", entry, preview, video))
            try:
                await asyncio.shield(write)
            except asyncio.CancelledError:
                await write
                raise
        finally:
            self.publishing.discard(token)
        self.archive_needed.set()
        if preview is not None:
            return f"{self.public_url}/media/{token}/video/watch"
        return f"{self.public_url}/media/{token}/{quote(filename, safe='')}"

    def store(self, source, destination, entry, preview, video):
        with tempfile.NamedTemporaryFile(dir=self.directory, prefix=".mediaforge-", suffix=".part",
                                         delete=False) as partial:
            path = Path(partial.name)
        try:
            shutil.copyfile(source, path)
            entry["size_bytes"] = path.stat().st_size
            entry["timestamp"] = datetime.now(timezone.utc).isoformat()
            path.replace(destination)
            try:
                if video or preview is not None:
                    details = {"title": entry["filename"]}
                    if preview is not None:
                        poster, width, height = preview
                        shutil.copyfile(poster, destination.with_suffix(".jpg"))
                        details.update(width=width, height=height)
                    destination.with_suffix(".json").write_text(json.dumps(details), encoding="utf-8")
                with self.audit_lock, self.open_audit_log() as log:
                    log.write(json.dumps(entry) + "\n")
                    log.flush()
                    os.fsync(log.fileno())
            except OSError:
                destination.unlink(missing_ok=True)
                destination.with_suffix(".jpg").unlink(missing_ok=True)
                destination.with_suffix(".json").unlink(missing_ok=True)
                raise
        finally:
            path.unlink(missing_ok=True)

    def open_audit_log(self):
        fd = os.open(self.audit_log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        return os.fdopen(fd, "a", encoding="utf-8")

    @staticmethod
    def regular_file(path):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        return info if stat.S_ISREG(info.st_mode) else None

    def find_file(self, token, suffix):
        if token in self.publishing:
            raise web.HTTPNotFound()
        name = f"{token}.{suffix}"
        path = self.directory / name
        if self.regular_file(path):
            return path
        if suffix == "download" and self.archive_directory is not None:
            path = self.archive_directory / name
            if self.regular_file(path):
                return path
        raise web.HTTPNotFound()

    def stored_media(self, directory):
        files = []
        if directory is None:
            return files
        for path in directory.glob("*.download"):
            if re.fullmatch(r"[0-9a-f]{32}", path.stem) and (info := self.regular_file(path)):
                files.append((path, info))
        return files

    async def storage_usage(self):
        hot, archive = await asyncio.gather(asyncio.to_thread(self.stored_media, self.directory),
                                            asyncio.to_thread(self.stored_media, self.archive_directory))
        return sum(info.st_size for _, info in hot), sum(info.st_size for _, info in archive)

    async def archive_loop(self):
        while True:
            self.archive_needed.clear()
            try:
                await self.archive_media()
            except OSError:
                logger.warning("Could not archive hosted media. Keeping the original files.", exc_info=True)
            with suppress(TimeoutError):
                await asyncio.wait_for(self.archive_needed.wait(), timeout=300)

    async def archive_media(self):
        async with self.storage_lock:
            hot = await asyncio.to_thread(self.stored_media, self.directory)
            used = sum(info.st_size for _, info in hot)
            cutoff = time.time() - self.hot_days * 86400 if self.hot_days else 0
            for source, info in sorted(hot, key=lambda item: item[1].st_mtime):
                token = source.stem
                if used <= self.hot_bytes and info.st_mtime >= cutoff:
                    break
                if self.readers[token] or token in self.publishing:
                    continue
                destination = self.archive_directory / source.name
                if self.regular_file(destination):
                    # Recover a crash between publishing the archive and removing the original.
                    if await asyncio.to_thread(cmp, source, destination, shallow=False) and not self.readers[token]:
                        source.unlink()
                        used -= info.st_size
                    continue
                with tempfile.NamedTemporaryFile(dir=self.archive_directory, prefix=".mediaforge-",
                                                 suffix=".part", delete=False) as output:
                    staged = Path(output.name)
                try:
                    job = asyncio.create_task(asyncio.to_thread(self.copy_archive, source, staged))
                    try:
                        await asyncio.shield(job)
                    except asyncio.CancelledError:
                        await job
                        raise
                    if not self.readers[token]:
                        staged.replace(destination)
                        source.unlink()
                        used -= info.st_size
                finally:
                    staged.unlink(missing_ok=True)

    @staticmethod
    def copy_archive(source, staged):
        shutil.copy2(source, staged)
        with staged.open("r+b") as archive:
            os.fsync(archive.fileno())

    async def cleanup_videos(self):
        """Remove only videos registered by the downloader. Audit records are permanent."""
        async with self.storage_lock:
            removed = 0
            for details in self.directory.glob("*.json"):
                token = details.stem
                if not re.fullmatch(r"[0-9a-f]{32}", token) or not self.regular_file(details):
                    continue
                if self.readers[token] or token in self.publishing:
                    continue
                for directory in (self.directory, self.archive_directory):
                    if directory is not None:
                        (directory / f"{token}.download").unlink(missing_ok=True)
                details.with_suffix(".jpg").unlink(missing_ok=True)
                details.unlink()
                removed += 1
            return removed

    async def download(self, request):
        token = request.match_info["token"]
        path = self.find_file(token, "download")
        filename = request.match_info["filename"]
        check_gif = filename.lower().endswith(".gif") and not filename.startswith("SPOILER_")
        return self.attachment(path, filename, token, check_gif=check_gif)

    def attachment(self, path, filename, token, *, check_gif=False):
        encoded = quote(filename.replace("/", "_").replace("\\", "_"), safe="")
        return HostedFileResponse(self, token, path, check_gif=check_gif, headers={
            "Content-Type": "application/octet-stream",
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        })

    async def video(self, request):
        token, asset = request.match_info["token"], request.match_info["asset"]
        metadata = self.find_file(token, "json")
        if asset == "poster.jpg":
            self.find_file(token, "download")
            return HostedFileResponse(self, token, self.find_file(token, "jpg"), headers={
                "Content-Type": "image/jpeg", "X-Content-Type-Options": "nosniff",
                "Access-Control-Allow-Origin": "*",
            })
        if asset == "play.mp4":
            self.find_file(token, "jpg")
            return HostedFileResponse(self, token, self.find_file(token, "download"), headers={
                "Content-Type": "video/mp4", "X-Content-Type-Options": "nosniff",
                "Access-Control-Allow-Origin": "*",
            })
        try:
            details = json.loads(await asyncio.to_thread(metadata.read_text, encoding="utf-8"))
        except FileNotFoundError:
            raise web.HTTPNotFound() from None
        media = self.find_file(token, "download")
        if asset == "download.mp4":
            return self.attachment(media, details["title"], token)
        if "width" not in details:
            raise web.HTTPNotFound()
        return web.Response(text=watch_page(details["title"], self.public_url, token,
                                            details["width"], details["height"]),
                            content_type="text/html", headers={"X-Content-Type-Options": "nosniff"})
