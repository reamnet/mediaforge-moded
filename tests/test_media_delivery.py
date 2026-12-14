import asyncio
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlsplit

import aiohttp
import discord

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
spec = importlib.util.spec_from_file_location("config", ROOT / "config.example.py")
config = importlib.util.module_from_spec(spec)
sys.modules["config"] = config
spec.loader.exec_module(config)

from commands.conversion import Conversion
from core.delivery import discord_limit, prepare_media, send_media
from core.media_host import MediaHost
from core.process import process
from processing.common import NonBugError
from processing.ffmpeg.conversion import discord_mp4
from processing.mediatype import AUDIO, GIF, IMAGE, VIDEO
from utils import tempfiles
from utils.common import legacy_video_prefix, prefix_function
from utils.scandiscord import imagesearch, video_download_source
from utils.public_video import PublicResolver, public_http_url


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

    async def test_watch_page_and_ranges_survive_archival_and_restart(self):
        archive = self.root / "archive"
        archive.mkdir()
        self.host.archive_directory = archive
        self.host.hot_bytes = 0
        poster = self.root / "poster.jpg"
        poster.write_bytes(b"poster")
        with patch("config.file_upload_limit", 1), patch(
                "core.delivery.prepare_preview", AsyncMock(return_value=(poster, 640, 360))):
            await send_media(self.ctx, self.source, filename="Video & title.mp4", video_preview=True)
        link = self.ctx.reply.call_args.args[0].split()[-1]
        watch = self.download_url(link)
        token = urlsplit(link).path.split("/")[2]
        async with self.client.get(watch) as result:
            self.assertEqual(result.status, 200)
            self.assertIn("Video &amp; title.mp4", await result.text())

        self.host.readers[token] += 1
        await self.host.archive_media()
        self.assertTrue((self.host.directory / f"{token}.download").exists())
        self.assertEqual(await self.host.cleanup_videos(), 0)
        del self.host.readers[token]

        await self.host.archive_media()
        self.assertEqual(await self.host.storage_usage(), (0, len(self.payload)))
        await self.host.close()
        await self.host.start()

        async with self.client.get(watch.replace("watch", "play.mp4"), headers={"Range": "bytes=0-4"}) as result:
            self.assertEqual(result.status, 206)
            self.assertEqual(result.content_type, "video/mp4")
            self.assertEqual(await result.read(), b"media")
        async with self.client.get(watch.replace("watch", "poster.jpg")) as result:
            self.assertEqual(result.status, 200)
            self.assertEqual(await result.read(), b"poster")
        async with self.client.get(watch.replace("watch", "download.mp4")) as result:
            self.assertEqual(result.status, 200)
            self.assertIn("Video%20%26%20title.mp4", result.headers["Content-Disposition"])
            self.assertEqual(await result.read(), self.payload)

        await self.host.close()  # Drain any active FileResponse before administrator cleanup.
        await self.host.start()
        self.assertEqual(await self.host.cleanup_videos(), 1)
        self.assertEqual(await self.host.storage_usage(), (0, 0))
        self.assertIn(token, self.host.audit_log.read_text())
        async with self.client.get(watch) as result:
            self.assertEqual(result.status, 404)

    async def test_gif_falls_back_when_attachment_permission_is_missing(self):
        response = SimpleNamespace(status=403, reason="Forbidden")
        self.ctx.reply.side_effect = [discord.Forbidden(response, {"code": 50013}), None]
        await send_media(self.ctx, self.source, host_on_missing_permission=True)
        self.assertIn("https://media.example.com/media/", self.ctx.reply.call_args.args[0])

    async def test_hosted_gif_link_allows_inline_display(self):
        payload = b"GIF89a" + self.payload
        self.source.write_bytes(payload)
        with patch("config.file_upload_limit", 1):
            await send_media(self.ctx, self.source, filename="video-medium.gif")
        url = self.download_url(self.ctx.reply.await_args.args[0].splitlines()[-2])
        async with self.client.head(url) as result:
            self.assertEqual(result.content_type, "image/gif")
            self.assertTrue(result.headers["Content-Disposition"].startswith("inline;"))
            self.assertEqual(result.headers["Cache-Control"], "public, max-age=3600")
        async with self.client.get(url) as result:
            self.assertEqual(result.content_type, "image/gif")
            self.assertEqual(await result.read(), payload)

    async def test_spoilers_and_renamed_files_do_not_get_gif_embeds(self):
        for spoiler in (True, False):
            self.source.write_bytes(b"GIF87a" if spoiler else self.payload)
            with patch("config.file_upload_limit", 1):
                await send_media(self.ctx, self.source, filename="clip.gif", spoiler=spoiler)
            content = self.ctx.reply.await_args.args[0]
            self.assertIn("||<https://" if spoiler else " <https://", content)
            url = self.download_url(content.split("<")[1].split(">")[0])
            async with self.client.get(url) as result:
                self.assertEqual(result.content_type, "application/octet-stream")
                self.assertTrue(result.headers["Content-Disposition"].startswith("attachment;"))

    async def test_large_gif_posts_only_the_original_named_link(self):
        gif = self.root / "test.gif"
        await asyncio.to_thread(subprocess.run, [
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=400x240:r=12:d=2",
            "-threads", "1", str(gif)], check=True)
        for message in (None, SimpleNamespace(edit=AsyncMock())):
            with patch("config.file_upload_limit", gif.stat().st_size - 1):
                await send_media(self.ctx, gif, content="**Original**", filename="Beach day.gif", message=message)
            if message:
                kwargs = message.edit.await_args.kwargs
                self.assertEqual(kwargs["attachments"], [])
                self.assertNotIn("embed", kwargs)
                content = kwargs["content"]
            else:
                self.assertEqual(self.ctx.reply.await_args.kwargs, {})
                content = self.ctx.reply.await_args.args[0]
            self.assertIn("**Original**\n**Beach day.gif**", content)
            self.assertIn("direct-upload limit", content)
            url = content.splitlines()[-2]
            self.assertTrue(url.endswith("/Beach%20day.gif"))
            async with self.client.get(self.download_url(url)) as result:
                self.assertEqual(await result.read(), gif.read_bytes())

    async def test_gif_tries_discord_up_to_configured_cutoff_then_hosts_on_rejection(self):
        self.source.write_bytes(b"GIF89a" + self.payload)
        self.ctx.interaction = SimpleNamespace(filesize_limit=1)
        for status, reason in [(403, "denied"), (413, "too large")]:
            failure = discord.HTTPException(SimpleNamespace(status=status, reason="Rejected"), "Rejected")
            message = SimpleNamespace(edit=AsyncMock(side_effect=[failure, None]))
            with patch("config.file_upload_limit", self.source.stat().st_size):
                await send_media(self.ctx, self.source, filename="beach.gif", message=message)
            first, fallback = message.edit.await_args_list
            self.assertEqual(first.kwargs["attachments"][0].filename, "beach.gif")
            self.assertEqual(fallback.kwargs["attachments"], [])
            self.assertIn(reason, fallback.kwargs["content"])
            self.assertIn("\nhttps://", fallback.kwargs["content"])

    async def test_gif_reports_delivered_size_for_attachments_and_links(self):
        final = self.root / "final.gif"
        final.write_bytes(b"GIF89a" + bytes(1_230_000 - 6))
        status = AsyncMock()
        status.edit.return_value = status
        self.ctx.reply.return_value = status
        for hosted in (False, True):
            with self.subTest(hosted=hosted), patch("config.file_upload_limit", 1 if hosted else 2_000_000), \
                    patch("processing.ffmpeg.conversion.allreencode", return_value=self.source), \
                    patch("core.process.prepare_media", return_value=str(final)), \
                    patch("processing.ffmpeg.ffprobe.get_duration", return_value=3.5):
                # Each Discord command has its own task-local temp file session.
                await asyncio.create_task(process(self.ctx, AsyncMock(return_value=self.source), [], clip_quality="medium"))
                response = status.edit.await_args.kwargs
                content = response["content"]
                self.assertIn("**Medium** · 1.23 MB · Clip: 3.50s\nProcessed in ", content)
                self.assertEqual("Hosted because" in content, hosted)
                self.assertEqual(bool(response["attachments"]), not hosted)
                status.delete.assert_not_awaited()

    async def test_gif_link_uses_download_title_without_query_or_temp_name(self):
        video = tempfiles.TempFile(str(self.source))
        video.mt = VIDEO
        final = self.root / "random.gif"
        final.write_bytes(b"GIF89a" + self.payload)
        status = AsyncMock()
        status.edit.return_value = status
        self.ctx.reply.return_value = status
        with patch("config.file_upload_limit", 1), \
                patch("processing.ffmpeg.ensuresize.ensureduration", return_value=video), \
                patch("processing.ffmpeg.ffprobe.is_apng", return_value=False), \
                patch("processing.ffmpeg.conversion.allreencode", return_value=str(final)), \
                patch("processing.ffmpeg.ffprobe.get_duration", return_value=3.5):
            await asyncio.create_task(process(
                self.ctx, AsyncMock(return_value=str(final)), [[VIDEO]], clip_quality="original", resize=False,
                video_loader=AsyncMock(return_value=(video, "My big clip (1)"))))
        content = status.edit.await_args.kwargs["content"]
        self.assertIn("**My big clip (1).gif**", content)
        self.assertIn("/My%20big%20clip%20%281%29.gif", content)
        self.assertNotIn("random", content)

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


class VideoCommandTests(unittest.IsolatedAsyncioTestCase):
    def test_standalone_default_prefixes_and_upload_cap(self):
        for name in ("get", "download", "dl", "vid", "info", "i", "details", "help", "commands",
                     "cmds", "stats", "status", "cleanup"):
            self.assertEqual(legacy_video_prefix(SimpleNamespace(content="?" + name)), "?")
        for name in ("gif", "gifhelp", "gifstatus", "ping", "status"):
            self.assertEqual(legacy_video_prefix(SimpleNamespace(content="!" + name)), "!")
        self.assertIsNone(legacy_video_prefix(SimpleNamespace(content="?shutdown")))
        ctx = SimpleNamespace(interaction=None, guild=SimpleNamespace(filesize_limit=30_000_000))
        self.assertEqual(discord_limit(ctx), 20_000_000)
        ctx.guild.filesize_limit = 10_000_000
        self.assertEqual(discord_limit(ctx), 10_000_000)

    async def test_download_reply_never_substitutes_unrelated_message(self):
        message = SimpleNamespace(content="?get", attachments=[], embeds=[],
                                  reference=SimpleNamespace(channel_id=2, message_id=30))
        channel = SimpleNamespace(id=1, history=Mock(), fetch_message=AsyncMock())
        ctx = SimpleNamespace(guild=None, message=message, channel=channel)
        self.assertIsNone(await video_download_source(ctx))
        channel.history.assert_not_called()
        channel.fetch_message.assert_not_awaited()

    async def test_download_normalizes_odd_dimensions_and_audio_for_discord(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(tempfiles, "temp_dir", directory):
            source = Path(directory) / "fixture.mkv"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=165x97:r=12",
                            "-f", "lavfi", "-i", "sine", "-t", "0.5", "-threads", "1", "-c:v", "ffv1",
                            "-c:a", "pcm_s16le", str(source)], check=True)
            async with tempfiles.TempFileSession():
                output = await discord_mp4(str(source))
                raw = Path(output).read_bytes()
                self.assertLess(raw.index(b"moov"), raw.index(b"mdat"))
                probe = subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", output])
                video, audio = json.loads(probe)["streams"]
                self.assertEqual((video["codec_name"], video["pix_fmt"]), ("h264", "yuv420p"))
                self.assertEqual((video["width"], video["height"]), (166, 98))
                self.assertEqual((audio["codec_name"], audio["profile"], audio["channels"]), ("aac", "LC", 2))

    async def test_gif_prefixes_use_previous_link_at_medium_by_default(self):
        bot = SimpleNamespace(user=SimpleNamespace(id=1))
        cog = Conversion(bot)
        cog.convert_gif = AsyncMock()
        url = "https://example.com/watch?v=42"
        previous = SimpleNamespace(attachments=[], content=f"Watch <{url}>")

        async def history(*, limit, before):
            self.assertEqual(limit, 50)
            self.assertIs(before, message)
            yield previous

        for prefix in ("!", "$"):
            with self.subTest(prefix=prefix), patch.object(config, "video_legacy_prefixes", False), \
                    patch.object(config, "default_command_prefix", "~"):
                message = SimpleNamespace(content=prefix + "gif", guild=None, reference=None, attachments=[], embeds=[])
                ctx = SimpleNamespace(message=message, guild=None, channel=SimpleNamespace(history=history))
                self.assertIn(prefix, await prefix_function(bot, message))
                await cog.gif.callback(cog, ctx)
                cog.convert_gif.assert_awaited_once_with(ctx, None, quality="medium", url=url)
                cog.convert_gif.reset_mock()

    async def test_gif_prefers_attached_video_then_same_channel_reply(self):
        attachment = Mock(spec=discord.Attachment, content_type="video/mp4", filename="clip.mp4")
        message = SimpleNamespace(content="$gif", attachments=[attachment], reference=SimpleNamespace(
            channel_id=1, message_id=2), embeds=[])
        reply = SimpleNamespace(attachments=[], content="https://example.com/watch")
        channel = SimpleNamespace(id=1, fetch_message=AsyncMock(return_value=reply))
        ctx = SimpleNamespace(message=message, channel=channel, guild=None)
        cog = Conversion(None)
        cog.convert_gif = AsyncMock()
        await cog.gif.callback(cog, ctx)
        cog.convert_gif.assert_awaited_once_with(ctx, attachment, quality="medium")
        channel.fetch_message.assert_not_awaited()
        message.attachments.clear()
        await cog.gif.callback(cog, ctx, options="original")
        channel.fetch_message.assert_awaited_once_with(2)
        cog.convert_gif.assert_awaited_with(ctx, None, quality="original", url=reply.content)

    async def test_gif_download_and_info_find_trim_result_past_errors_and_other_media(self):
        clip = Mock(spec=discord.Attachment, content_type="video/mp4", filename="Trim result.mp4",
                    url="https://cdn.discordapp.com/attachments/1/2/Trim%20result.mp4")
        image = SimpleNamespace(content_type="image/png", filename="photo.png", url="photo")
        async def history(*, limit, before):
            self.assertEqual(limit, 50)
            self.assertIs(before, command)
            yield SimpleNamespace(content="Command $gfi does not exist", attachments=[], embeds=[])
            yield SimpleNamespace(content="$gfi", attachments=[], embeds=[])
            yield SimpleNamespace(content="https://example.org/readme", attachments=[image], embeds=[])
            yield SimpleNamespace(content="", attachments=[clip], embeds=[], author=SimpleNamespace(bot=True))
            self.fail("Search went past the most recent matching result")

        command = SimpleNamespace(content="$gif", attachments=[], reference=None, embeds=[])
        ctx = SimpleNamespace(message=command, channel=SimpleNamespace(history=history), guild=None)
        cog = Conversion(None)
        cog.convert_gif = AsyncMock()
        await cog.gif.callback(cog, ctx)
        cog.convert_gif.assert_awaited_once_with(ctx, clip, quality="medium")
        self.assertEqual(await video_download_source(ctx), clip.url)
        self.assertEqual(await imagesearch(ctx, inputs=[[VIDEO, GIF, AUDIO]]), [clip.url])

    async def test_search_matches_multiple_inputs_and_skips_used_attachments(self):
        def attachment(filename):
            return SimpleNamespace(content_type=None, filename=filename, url=filename)
        used = attachment("used.mp4")
        command = SimpleNamespace(attachments=[used], reference=None, embeds=[])
        async def history(**kwargs):
            for name in ("notes.pdf", "sound.flac", "image.png", "clip.webm", "older.mp4"):
                yield SimpleNamespace(attachments=[attachment(name)], embeds=[])
        ctx = SimpleNamespace(message=command, channel=SimpleNamespace(history=history), guild=None)
        self.assertEqual(await imagesearch(ctx, ignore=[used], inputs=[[VIDEO, AUDIO], [AUDIO]]),
                         ["clip.webm", "sound.flac"])
        self.assertEqual(await imagesearch(ctx, ignore=[used], inputs=[[VIDEO], [VIDEO]]),
                         ["clip.webm", "older.mp4"])
        self.assertEqual(await imagesearch(ctx, inputs=[[IMAGE]]), ["image.png"])

    async def test_search_respects_history_permissions_and_empty_reply(self):
        command = SimpleNamespace(attachments=[], reference=None, embeds=[], content="$gif")
        permissions = SimpleNamespace(view_channel=True, read_message_history=False)
        empty = SimpleNamespace(id=2, attachments=[], embeds=[], content="oops")
        channel = SimpleNamespace(id=1, permissions_for=Mock(return_value=permissions), history=Mock(),
                                  fetch_message=AsyncMock(return_value=empty))
        ctx = SimpleNamespace(message=command, channel=channel, guild=True, author=object())
        self.assertIsNone(await video_download_source(ctx))
        self.assertEqual(await imagesearch(ctx), [])
        permissions.read_message_history = True
        command.reference = SimpleNamespace(channel_id=1, message_id=2)
        self.assertEqual(await imagesearch(ctx), [])
        self.assertEqual(await imagesearch(ctx, inputs=[[VIDEO], [AUDIO]]), [])
        self.assertIsNone(await video_download_source(ctx))
        channel.history.assert_not_called()

    async def test_slash_gif_uses_latest_supported_page_before_older_attachment(self):
        url = "https://www.youtube.com/watch?v=oHg5SJYRHA0"
        async def history(**kwargs):
            yield SimpleNamespace(content="oops", attachments=[], embeds=[])
            yield SimpleNamespace(content=url, attachments=[], embeds=[])
            self.fail("Search went past a supported video page")
        command = SimpleNamespace(content="", attachments=[], reference=None, embeds=[])
        ctx = SimpleNamespace(message=command, channel=SimpleNamespace(history=history), guild=None,
                              interaction=True, defer=AsyncMock())
        cog = Conversion(None)
        with patch("commands.conversion.process") as run:
            await cog.convert_gif(ctx, quality="original")
        ctx.defer.assert_awaited_once()
        self.assertEqual(run.await_args.kwargs["video_loader"].args, (url,))

    async def test_gif_no_matching_video(self):
        async def history(**kwargs):
            yield SimpleNamespace(attachments=[], content="no video", embeds=[])
            yield SimpleNamespace(attachments=[], content="!gfi", embeds=[])

        message = SimpleNamespace(content="!gif", attachments=[], reference=None, embeds=[])
        ctx = SimpleNamespace(message=message, channel=SimpleNamespace(history=history), guild=None)
        cog = Conversion(None)
        with self.assertRaises(NonBugError):
            await cog.gif.callback(cog, ctx)

    async def test_gif_direct_video_and_download_errors_never_retry_with_ytdlp(self):
        cog = Conversion(None)
        cog.downloader.download = AsyncMock()
        url = "https://example.com/video.mp4"
        with patch("commands.conversion.save_public_video", side_effect=["file.mp4", NonBugError("too large")]):
            self.assertEqual(await cog.download_gif_video(url), ("file.mp4", "video"))
            with self.assertRaisesRegex(NonBugError, "too large"):
                await cog.download_gif_video(url)
        cog.downloader.download.assert_not_awaited()

    async def test_gif_extracts_web_page_with_existing_downloader(self):
        cog = Conversion(None)
        cog.check_video_source = AsyncMock()
        cog.downloader.download = AsyncMock(return_value=("file.mp4", "Video title"))
        url = "https://example.com/watch?v=42"
        response = SimpleNamespace(status=200, headers={}, content_type="text/html")
        with patch("aiohttp.ClientSession.get") as get:
            get.return_value.__aenter__.return_value = response
            self.assertEqual(await cog.download_gif_video(url), ("file.mp4", "Video title"))
        cog.check_video_source.assert_awaited_once_with(url)
        cog.downloader.download.assert_awaited_once_with(url, "video")

    async def test_legacy_gif_accepts_options_in_any_order(self):
        ctx = SimpleNamespace(message=SimpleNamespace(attachments=[]))
        cog = Conversion(None)
        cog.convert_gif = AsyncMock()
        await cog.gif.callback(cog, ctx, options="duration=6 https://example.com/clip.mp4 high start=12")
        cog.convert_gif.assert_awaited_once_with(ctx, None, quality="high",
                                                url="https://example.com/clip.mp4", start=12, duration=6)

    async def test_context_menu_checks_and_credits_the_invoker(self):
        target_author = SimpleNamespace(id=123)
        invoker = SimpleNamespace(id=999)
        attachment = SimpleNamespace(content_type="video/mp4", filename="clip.mp4")
        target = SimpleNamespace(author=target_author, attachments=[attachment])
        ctx = SimpleNamespace(message=target, author=target_author)
        bot = SimpleNamespace(get_context=AsyncMock(return_value=ctx), can_run=AsyncMock(return_value=True))
        cog = Conversion(bot)
        cog.convert_gif = AsyncMock()
        await cog.convert_message_to_gif(SimpleNamespace(user=invoker), target)
        bot.can_run.assert_awaited_once_with(ctx)
        cog.convert_gif.assert_awaited_once_with(ctx, attachment, "medium", 0, None, None)
        self.assertIs(ctx.author, invoker)
        self.assertIs(ctx.message.author, invoker)
        self.assertIs(target.author, target_author)

    async def test_direct_video_accepts_public_only_inputs(self):
        for url in ("http://127.0.0.1/video", "http://127.1/video", "http://[::1]/video",
                    "file:///video.mp4", "https://example.com:1234/video"):
            with self.subTest(url=url), self.assertRaises(NonBugError):
                public_http_url(url)
        self.assertEqual(public_http_url("https://example.com/test").host, "example.com")
        dns_answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.10", 80))]
        with patch("asyncio.BaseEventLoop.getaddrinfo", AsyncMock(return_value=dns_answer)), \
                self.assertRaises(NonBugError):
            await PublicResolver().resolve("example.com", 80)


class StreamedInputTests(unittest.IsolatedAsyncioTestCase):
    async def test_chunked_input_enforces_limit_without_content_length(self):
        from aiohttp import web
        from utils import tempfiles
        from utils.web import saveurl

        async def chunked(request):
            response = web.StreamResponse()
            await response.prepare(request)
            await response.write(b"abc")
            await response.write(b"def")
            return response

        app = web.Application()
        app.router.add_get("/clip.mp4", chunked)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        url = f"http://127.0.0.1:{runner.addresses[0][1]}/clip.mp4"
        with tempfile.TemporaryDirectory() as directory, patch.object(tempfiles, "temp_dir", directory):
            async with tempfiles.TempFileSession():
                with patch("config.max_file_size", 6):
                    self.assertEqual(Path(await saveurl(url)).read_bytes(), b"abcdef")
                with patch("config.max_file_size", 5), self.assertRaises(NonBugError):
                    await saveurl(url)
