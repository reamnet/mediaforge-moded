# Adapted from reamnet/Discord-Video2Gif-Bot v1.4.1 (5a27910). See src/processing/ffmpeg/LICENSE.video2gif.
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from test_media_delivery import config
from processing.ffmpeg.conversion import allreencode, video_clip_to_gif
from processing.ffmpeg.parallel_gif import GifSettings, _run, convert
from processing.common import NonBugError
from processing.ffmpeg.gif_join import GifJoinError
from processing.mediatype import GIF
from utils import tempfiles


def ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, capture_output=True)


def inspect_gif(path: Path) -> dict:
    return json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-ignore_loop", "1", "-show_streams", "-show_packets",
        "-show_entries", "stream=width,height:packet=pts_time,duration_time", "-of", "json", str(path),
    ]))


def pixel_hashes(path: Path) -> list[str]:
    raw = subprocess.check_output([
        "ffmpeg", "-v", "error", "-ignore_loop", "1", "-i", str(path), "-map", "0:v",
        "-fps_mode", "passthrough", "-threads", "1", "-f", "framemd5", "-",
    ]).decode()
    return [line.rsplit(",", 1)[-1].strip() for line in raw.splitlines() if not line.startswith("#")]


class ParallelTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.data = Path(cls.temp.name)
        cls.source = cls.data / "source.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30000/1001", "-t", "8.3",
               "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", str(cls.source))
        cls.vfr = cls.data / "vfr.mp4"
        ffmpeg("-i", str(cls.source), "-vf", "select='if(lt(t,2),not(mod(n,2)),not(mod(n,3)))'",
               "-fps_mode", "vfr", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", str(cls.vfr))

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def settings(self, **kwargs):
        return GifSettings(**kwargs)

    async def test_presets_frame_order_delays_and_six_active_workers(self):
        original_run = _run
        active = maximum = 0

        async def observed(args, **kwargs):
            nonlocal active, maximum
            section = ".part-" in args[-1]
            if section:
                active += 1
                maximum = max(maximum, active)
            try:
                return await original_run(args, **kwargs)
            finally:
                if section:
                    active -= 1

        settings = self.settings()
        for quality in ("low", "medium", "high", "original"):
            with self.subTest(quality=quality):
                serial = self.data / f"serial-{quality}.gif"
                parallel = self.data / f"parallel-{quality}.gif"
                await convert(self.source, serial, quality, 0.137, 7.625, replace(settings, gif_workers=1))
                with patch("processing.ffmpeg.parallel_gif._run", side_effect=observed), \
                     patch("processing.ffmpeg.parallel_gif.log.warning") as warnings:
                    await convert(self.source, parallel, quality, 0.137, 7.625, settings)
                    warnings.assert_not_called()  # Exercise joining, not fallback.
                self.assertEqual(inspect_gif(serial), inspect_gif(parallel))
                # Bayer dithering is deterministic, including static regions.
                if quality == "low":
                    self.assertEqual(pixel_hashes(serial), pixel_hashes(parallel))
                self.assertFalse(list(self.data.glob(f"parallel-{quality}.part-*.gif")))
                self.assertFalse(parallel.with_suffix(".palette.png").exists())
        self.assertEqual(maximum, 6)
        self.assertEqual(active, 0)

    async def test_original_vfr_preserves_every_frame_and_delay(self):
        settings = self.settings()
        serial, parallel = self.data / "vfr-serial.gif", self.data / "vfr-parallel.gif"
        await convert(self.vfr, serial, "original", 0.137, 7.625, replace(settings, gif_workers=1))
        with patch("processing.ffmpeg.parallel_gif.log.warning") as warnings:
            await convert(self.vfr, parallel, "original", 0.137, 7.625, settings)
            warnings.assert_not_called()
        self.assertEqual(inspect_gif(serial), inspect_gif(parallel))
        durations = {packet["duration_time"] for packet in inspect_gif(parallel)["packets"]}
        self.assertGreater(len(durations), 1)

    async def test_large_sections_keep_frames_and_timing_without_fallback(self):
        source = self.data / "large.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-t", "4.2",
               "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", str(source))
        settings = self.settings()
        serial, parallel = self.data / "large-serial.gif", self.data / "large-parallel.gif"
        await convert(source, serial, "high", 0.137, 3.75, replace(settings, gif_workers=1))
        with patch("processing.ffmpeg.parallel_gif.log.warning") as warnings:
            await convert(source, parallel, "high", 0.137, 3.75, settings)
            warnings.assert_not_called()
        self.assertGreater(parallel.stat().st_size, 1_000_000)
        self.assertEqual(inspect_gif(serial), inspect_gif(parallel))

    async def test_short_clip_starts_one_worker(self):
        with patch("processing.ffmpeg.parallel_gif.log.info") as logs:
            output = self.data / "short.gif"
            await convert(self.source, output, "high", 0, 0.2, self.settings())
        encoding = [call for call in logs.call_args_list if call.args[0].startswith("Encoding")]
        self.assertEqual(encoding[0].args[2], 1)
        self.assertGreater(len(inspect_gif(output)["packets"]), 0)

    async def test_mediaforge_effects_keep_transparency_and_loop_count(self):
        source = self.data / "effect.mkv"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=96x64:r=24:d=3,format=bgra,pad=128:96:16:16:color=black@0",
               "-c:v", "ffv1", "-threads", "1", str(source))
        effect = tempfiles.TempFile(str(source))
        effect.mt = GIF
        effect.glc = 3
        with patch.object(tempfiles, "temp_dir", str(self.data)), \
                patch("processing.ffmpeg.parallel_gif.log.warning") as warnings, \
                patch("processing.ffmpeg.parallel_gif.log.info") as logs:
            async with tempfiles.TempFileSession():
                result = await allreencode(effect)
                warnings.assert_not_called()
                with Image.open(result) as gif:
                    self.assertEqual(gif.info["loop"], 3)
                    self.assertEqual(gif.n_frames, 72)
                    for frame in (0, 12, 71):
                        gif.seek(frame)
                        self.assertEqual(gif.convert("RGBA").getpixel((0, 0))[3], 0)
                self.assertTrue(result.lock_codec)
                self.assertIs(await allreencode(result), result)
                clip = await video_clip_to_gif(effect, "medium", 0.5, 2)
                self.assertEqual(len(inspect_gif(Path(clip))["packets"]), 30)
            self.assertFalse(Path(result).exists())
            self.assertFalse(Path(clip).exists())
        encoders = [call.args[2] for call in logs.call_args_list if call.args[0].startswith("Encoding")]
        self.assertEqual(encoders, [6, 2])

    async def test_parallel_size_cap_and_section_cleanup(self):
        output = self.data / "oversize-parallel.gif"
        with self.assertRaises(NonBugError):
            await convert(self.source, output, "original", 0, 4, self.settings(max_output_bytes=1024))
        self.assertFalse(list(self.data.glob("oversize-parallel.part-*.gif")))
        self.assertFalse(output.with_suffix(".palette.png").exists())
        self.assertFalse(output.exists())

    async def test_join_failure_retries_serially(self):
        output = self.data / "fallback.gif"
        with patch("processing.ffmpeg.parallel_gif.join_sections", side_effect=GifJoinError("fixture")):
            await convert(self.source, output, "original", 0, 3, self.settings())
        self.assertGreater(len(inspect_gif(output)["packets"]), 0)
        self.assertFalse(list(self.data.glob("fallback.part-*.gif")))

    async def test_cancellation_reaps_all_workers(self):
        original_run = _run
        pids = []
        output = self.data / "cancelled.gif"
        started = asyncio.Event()

        async def fake_workers(args, **kwargs):
            if ".part-" not in args[-1]:
                return await original_run(args, **kwargs)
            path = Path(args[-1])
            pidfile = path.with_suffix(".pid")
            pids.append(pidfile)
            if len(pids) == 6:
                started.set()
            script = ("import os,pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); "
                      "pathlib.Path(sys.argv[2]).write_bytes(b'partial'); time.sleep(60)")
            return await original_run([sys.executable, "-c", script, str(pidfile), str(path)], **kwargs)

        with patch("processing.ffmpeg.parallel_gif._run", side_effect=fake_workers):
            task = asyncio.create_task(convert(self.source, output, "original", 0, 3, self.settings()))
            try:
                async with asyncio.timeout(10):
                    await started.wait()
                    while not all(path.exists() for path in pids):
                        await asyncio.sleep(0.01)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                for path in pids:
                    with self.assertRaises(ProcessLookupError):
                        os.kill(int(path.read_text()), 0)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(output.with_suffix(".palette.png").exists())
        self.assertFalse(list(self.data.glob("cancelled.part-*.gif")))

    def test_worker_configuration(self):
        with patch.dict(os.environ, {}, clear=True):
            settings = GifSettings.from_config()
            self.assertEqual(settings.gif_workers, 6)
            self.assertEqual(settings.ffmpeg_threads, 6)
            self.assertEqual(settings.max_output_bytes, config.way_too_big_size)
        with patch.dict(os.environ, GIF_WORKERS="3", FFMPEG_THREADS="4"):
            self.assertEqual(GifSettings.from_config().gif_workers, 3)
            self.assertEqual(GifSettings.from_config().ffmpeg_threads, 4)
        for value in ("0", "17", "1.5", "nan"):
            with patch.dict(os.environ, GIF_WORKERS=value), self.assertRaises(ValueError):
                GifSettings.from_config()
