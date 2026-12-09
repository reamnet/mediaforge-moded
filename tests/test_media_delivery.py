import importlib.util
import json
import os
import socket
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import aiohttp
import discord

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
spec = importlib.util.spec_from_file_location("config", ROOT / "config.example.py")
config = importlib.util.module_from_spec(spec)
sys.modules["config"] = config
spec.loader.exec_module(config)

from core.delivery import prepare_media, send_media
from core.media_host import MediaHost
from processing.common import NonBugError
from processing.mediatype import VIDEO


class MediaDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "result.bin"
        self.payload = b"media content"
        self.source.write_bytes(self.payload)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.host = MediaHost("https://media.example.com", "127.0.0.1", self.port,
                              self.root / "downloads", self.root / "logs", temp_directory=self.root / "temp")
        await self.host.start()
        self.addAsyncCleanup(self.host.close)
        self.ctx = SimpleNamespace(bot=SimpleNamespace(media_host=self.host),
                                   guild=None, interaction=None, reply=AsyncMock(),
                                   author=SimpleNamespace(id=123), channel=SimpleNamespace(id=456),
                                   command=SimpleNamespace(qualified_name="repost"))
        self.client = aiohttp.ClientSession()
        self.addAsyncCleanup(self.client.close)

    def download_url(self, public_url):
        parsed = urlsplit(public_url)
        self.assertEqual(parsed.netloc, "media.example.com")
        self.assertEqual(parsed.scheme, "https")
        return f"http://127.0.0.1:{self.port}{parsed.path}"

    async def test_exactly_at_limit_is_a_discord_attachment(self):
        with patch("config.file_upload_limit", len(self.payload)):
            await send_media(self.ctx, await prepare_media(self.ctx, self.source))
        attachment = self.ctx.reply.call_args.kwargs["file"]
        self.assertEqual(attachment.filename, "result.bin")
        self.assertTrue(attachment.fp.closed)
        self.assertEqual(list(self.host.directory.iterdir()), [])
        self.assertEqual(self.host.audit_log.read_text(), "")

    async def test_oversized_spoiler_link_survives_source_cleanup_and_restart(self):
        self.ctx.interaction = SimpleNamespace(filesize_limit=len(self.payload) - 1)
        self.ctx.guild = SimpleNamespace(id=789, name="Media Forge")
        message = SimpleNamespace(edit=AsyncMock())
        await send_media(self.ctx, await prepare_media(self.ctx, self.source),
                         message=message, filename="Christmas 🎄.bin", spoiler=True)
        response = message.edit.call_args.kwargs
        self.assertEqual(response["attachments"], [])
        self.assertIn("||<https://", response["content"])
        self.ctx.reply.assert_not_awaited()
        public_url = response["content"].split("<", 1)[1].split(">", 1)[0]
        local_url = self.download_url(public_url)
        self.source.unlink()
        hosted_file, = self.host.directory.iterdir()
        old_time = time.time() - 365 * 86400
        os.utime(hosted_file, (old_time, old_time))
        log_before_restart = self.host.audit_log.read_text()
        await self.host.close()
        await self.host.start()

        async with self.client.get(local_url) as result:
            self.assertEqual(result.status, 200)
            self.assertEqual(await result.read(), self.payload)
            self.assertIn("SPOILER_Christmas%20%F0%9F%8E%84.bin", result.headers["Content-Disposition"])
            self.assertEqual(result.headers["Cache-Control"], "private, no-store")
        async with self.client.get(local_url, headers={"Range": "bytes=0-4"}) as result:
            self.assertEqual(result.status, 206)
            self.assertEqual(await result.read(), b"media")
        async with self.client.head(local_url) as result:
            self.assertEqual(result.status, 200)
            self.assertEqual(int(result.headers["Content-Length"]), len(self.payload))
        async with self.client.post(local_url, data=b"other bytes") as result:
            self.assertEqual(result.status, 405)

        self.assertEqual(self.host.audit_log.read_text(), log_before_restart)
        entry = json.loads(log_before_restart)
        self.assertEqual(entry["media_id"], hosted_file.stem)
        self.assertEqual(entry["user_id"], "123")
        self.assertEqual(entry["guild_id"], "789")
        self.assertEqual(entry["guild_name"], "Media Forge")
        self.assertEqual(entry["channel_id"], "456")
        self.assertEqual(entry["command"], "repost")
        self.assertEqual(entry["filename"], "SPOILER_Christmas 🎄.bin")
        self.assertEqual(entry["size_bytes"], len(self.payload))
        self.assertEqual(datetime.fromisoformat(entry["timestamp"]).utcoffset(), timedelta(0))
        async with self.client.get(f"http://127.0.0.1:{self.port}/logs/uploads.jsonl") as result:
            self.assertEqual(result.status, 404)

    async def test_discord_rejection_falls_back_to_hosting(self):
        http = SimpleNamespace(status=400, reason="Bad Request")
        rejected = discord.HTTPException(http, {"code": 40005, "message": "Request entity too large"})
        self.ctx.reply.side_effect = [rejected, None]
        await send_media(self.ctx, self.source)
        self.assertEqual(self.ctx.reply.await_count, 2)
        self.assertIn("https://media.example.com/media/", self.ctx.reply.call_args.args[0])
        self.assertIsNone(json.loads(self.host.audit_log.read_text())["guild_id"])

    async def test_audit_write_failure_does_not_publish_media(self):
        self.host.audit_log.unlink()
        self.host.audit_log.mkdir()
        with patch("config.file_upload_limit", 1):
            with self.assertRaises(OSError):
                await send_media(self.ctx, self.source)
        self.ctx.reply.assert_not_awaited()
        self.assertEqual(list(self.host.directory.iterdir()), [])

    async def test_unrelated_discord_failure_is_not_retried(self):
        http = SimpleNamespace(status=403, reason="Forbidden")
        self.ctx.reply.side_effect = discord.Forbidden(http, "Denied")
        with self.assertRaises(discord.Forbidden):
            await send_media(self.ctx, self.source)
        self.assertEqual(list(self.host.directory.iterdir()), [])

    async def test_hosting_still_enforces_maximum_result_size(self):
        with patch("config.way_too_big_size", len(self.payload) - 1):
            with self.assertRaises(NonBugError):
                await prepare_media(self.ctx, self.source)

    async def test_disabled_host_downsizes_at_guild_limit(self):
        self.ctx.bot.media_host = None
        self.ctx.guild = SimpleNamespace(filesize_limit=5)
        media = type("TestMedia", (str,), {"mediatype": AsyncMock(return_value=VIDEO)})(self.source)
        with patch("processing.ffmpeg.ensuresize.twopasscapvideo", new_callable=AsyncMock) as downsize:
            await prepare_media(self.ctx, media)
            downsize.assert_awaited_once_with(media, 5)
