"""Run yt-dlp outside Discord's event loop and refresh it from PyPI by default."""

import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from collections import Counter
from contextlib import suppress
from pathlib import Path

import aiohttp

import config
from core.clogs import logger
from processing.common import NonBugError
from utils import tempfiles


# Prefer streams Discord can play directly, then fall back to local transcoding.
VIDEO_FORMATS = ("bestvideo[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a][acodec^=mp4a]/"
                 "best[ext=mp4][vcodec^=avc1][acodec^=mp4a]/bestvideo+bestaudio/best")


async def run_worker(*args, timeout, directory=None, max_staging=None):
    # yt-dlp starts FFmpeg subprocesses. On POSIX give the entire job a kill boundary.
    options = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
               else {"start_new_session": True})
    process = await asyncio.create_subprocess_exec(
        *args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **options)
    communication = asyncio.create_task(process.communicate())
    try:
        async with asyncio.timeout(timeout):
            if directory is not None:
                while not communication.done():
                    used = 0
                    for file in directory.iterdir():
                        with suppress(FileNotFoundError):
                            used += file.stat().st_size
                    if used > max_staging:
                        raise NonBugError("The download exceeded the temporary storage limit.")
                    await asyncio.wait({communication}, timeout=0.25)
            stdout, _ = await asyncio.shield(communication)
    finally:
        if not communication.done():
            try:
                if os.name == "nt":
                    process.kill()
                else:
                    os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        await communication
    if process.returncode:
        raise NonBugError("The video source or downloader could not complete the request.")
    return stdout.decode("utf-8", errors="replace").strip()


class VideoDownloader:
    def __init__(self):
        # Older example configs set the directory to None.
        path = getattr(config, "ytdlp_update_directory", None) or "state/yt-dlp"
        self.directory = Path(path).resolve() if getattr(config, "ytdlp_auto_update", True) else None
        self.active = Path(sys.executable)
        self.in_use = Counter()

    @staticmethod
    def interpreter(directory):
        return directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    async def maintain(self):
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            marker = self.directory / "active.txt"
            if marker.is_file():
                name = marker.read_text(encoding="ascii").strip()
                if re.fullmatch(r"yt-[a-zA-Z0-9_]+", name):
                    saved = self.interpreter(self.directory / name)
                    try:
                        await run_worker(saved, "-m", "yt_dlp", "--ignore-config", "--version", timeout=15)
                    except (NonBugError, OSError, TimeoutError):
                        logger.warning("Saved yt-dlp runtime unavailable. Using the bundled version.")
                    else:
                        self.active = saved
        except (OSError, UnicodeError):
            logger.warning("yt-dlp update directory unavailable. Using the bundled version.")
            return

        while True:
            try:
                await self.refresh(marker)
            except (aiohttp.ClientError, NonBugError, OSError, TimeoutError, ValueError, KeyError):
                logger.warning("yt-dlp update failed. Keeping the currently verified version.")
            await asyncio.sleep(86400)

    async def refresh(self, marker):
        current = await run_worker(self.active, "-m", "yt_dlp", "--ignore-config", "--version", timeout=15)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20), trust_env=True) as client:
            async with client.get("https://pypi.org/pypi/yt-dlp/json") as response:
                response.raise_for_status()
                latest = (await response.json())["info"]["version"]
        if not re.fullmatch(r"\d{4}\.\d{1,2}\.\d{1,2}", latest):
            raise ValueError("The PyPI package version is not a stable date release.")
        if tuple(map(int, current.split("."))) >= tuple(map(int, latest.split("."))):
            return
        candidate = Path(tempfile.mkdtemp(prefix="yt-", dir=self.directory))
        interpreter = self.interpreter(candidate)
        try:
            await run_worker("uv", "venv", "--python", sys.executable, candidate, timeout=90)
            await run_worker("uv", "--no-config", "pip", "install", "--python", interpreter,
                             "--default-index", "https://pypi.org/simple",
                             f"yt-dlp[curl-cffi,default]=={latest}", "bgutil-ytdlp-pot-provider", timeout=240)
            result = await run_worker(interpreter, "-m", "yt_dlp", "--ignore-config", "--version", timeout=15)
            if tuple(map(int, result.split("."))) != tuple(map(int, latest.split("."))):
                raise ValueError("The installed yt-dlp version differs from the requested version.")
            temporary = candidate / "active.txt"
            temporary.write_text(candidate.name, encoding="ascii")
            temporary.replace(marker)
        except BaseException:
            await asyncio.to_thread(shutil.rmtree, candidate, ignore_errors=True)
            raise
        self.active = interpreter
        logger.info("Activated stable yt-dlp %s.", result)
        for directory in self.directory.glob("yt-*"):
            old = self.interpreter(directory)
            if directory.name != candidate.name and directory.is_dir() and not directory.is_symlink() and not self.in_use[old]:
                await asyncio.to_thread(shutil.rmtree, directory, ignore_errors=True)

    async def request(self, source, *args, timeout, directory=None, max_staging=None):
        interpreter = self.active
        self.in_use[interpreter] += 1
        try:
            return await run_worker(interpreter, "-m", "yt_dlp", "--ignore-config", "--no-playlist",
                                    "--playlist-items", "1", "--no-warnings", "--no-progress",
                                    "--socket-timeout", "30", "--default-search", "auto",
                                    "--no-cache-dir", "--retries", "2", "--fragment-retries", "2",
                                    "--extractor-retries", "2", "--file-access-retries", "1",
                                    "--js-runtimes", "node", "--match-filters", "!is_live & !is_upcoming",
                                    *args, "--", source,
                                    timeout=timeout, directory=directory, max_staging=max_staging)
        except (TimeoutError, OSError):
            raise NonBugError("The downloader timed out or could not start. Try again later.") from None
        finally:
            self.in_use[interpreter] -= 1
            if not self.in_use[interpreter]:
                del self.in_use[interpreter]

    async def info(self, source):
        result = await self.request(source, "--skip-download", "--dump-single-json",
                                    timeout=getattr(config, "video_job_timeout", 300))
        if not result:
            raise NonBugError("No video metadata was available.")
        try:
            data = json.loads(result)
        except ValueError:
            raise NonBugError("The downloader returned unreadable video metadata.") from None
        if "entries" in data:
            data = next((item for item in data["entries"] if item), None)
        if not data:
            raise NonBugError("No video metadata was available.")
        return data

    async def download(self, source, form):
        limit = config.max_file_size
        preferred = limit if getattr(config, "media_host_url", None) else config.file_upload_limit
        formats = "bestaudio" if form == "audio" else f"({VIDEO_FORMATS})"
        selection = f"{formats}[filesize_approx<{preferred}]/{formats}[filesize_approx<?{limit}]"
        with tempfile.TemporaryDirectory(dir=tempfiles.temp_dir, prefix="download-") as stage:
            directory = Path(stage)
            output = await self.request(source, "--format", selection,
                                        "--merge-output-format", "mp4/mkv", "--max-filesize", str(limit),
                                        "--output", str(directory / "result.%(ext)s"), "--print", "after_move:%(filepath)j",
                                        "--print", "after_move:%(title)j",
                                        timeout=getattr(config, "video_job_timeout", 300),
                                        directory=directory, max_staging=limit * 3)
            if not output:
                raise NonBugError("No video was downloaded within the configured limit.")
            try:
                filepath, raw_title = map(json.loads, output.splitlines()[-2:])
                result = Path(filepath).resolve()
            except (TypeError, ValueError):
                raise NonBugError("The downloader returned an invalid result.") from None
            if result.parent != directory.resolve() or not result.is_file() or result.stat().st_size > limit:
                raise NonBugError("No video was downloaded within the configured limit.")
            cached = tempfiles.reserve_tempfile(result.suffix.lstrip(".") or "video")
            result.replace(cached)
            return cached, str(raw_title or "video")[:120]
