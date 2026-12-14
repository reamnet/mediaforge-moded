# Adapted from reamnet/Discord-Video2Gif-Bot v1.4.1 (5a27910). See src/processing/ffmpeg/LICENSE.video2gif.
from __future__ import annotations

import asyncio
import json
import math
import os
import signal
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import config
from core.clogs import logger as log
from processing.common import NonBugError
from .gif_join import GifJoinError, join_sections


@dataclass(frozen=True)
class GifSettings:
    ffmpeg_threads: int = 6
    gif_workers: int = 6
    max_output_bytes: int = 2_048_000_000
    max_source_pixels: int = 8_847_360
    loop: int = 0

    @classmethod
    def from_config(cls, loop=0):
        def budget(name):
            value = os.getenv(name.upper(), getattr(config, name, 6))
            if not str(value).isdigit() or not 1 <= int(value) <= 16:
                raise ValueError(f"{name} must be an integer between 1 and 16.")
            return int(value)

        return cls(ffmpeg_threads=budget("ffmpeg_threads"), gif_workers=budget("gif_workers"),
                   max_output_bytes=config.way_too_big_size,
                   max_source_pixels=getattr(config, "gif_max_source_pixels", cls.max_source_pixels),
                   loop=loop)


# Standalone video containers and elementary video streams. Deliberately omit
# playlists such as HLS/concat, which can open other files or remote resources.
INPUT_FORMATS = ",".join((
    "mov", "matroska", "webm", "avi", "mpegts", "mpeg", "mpegvideo", "asf", "flv",
    "ogg", "mxf", "rm", "nut", "h264", "hevc", "av1", "ivf", "vc1", "gif", "apng",
    "vob", "m4v", "3dostr", "4xm", "bink", "caf", "dv", "gxf", "roq", "smk",
    "swf", "yuv4mpegpipe", "wtv", "amv", "nsv", "nuv", "mjpeg", "flic",
))


@dataclass(frozen=True)
class Preset:
    edge: int | None
    fps: int | None
    colors: int
    dither: str


PRESETS = {
    # MediaForge effects preserve the source timing, transparency and loop count.
    "standard": Preset(None, None, 256, "bayer:bayer_scale=3"),
    "preview": Preset(320, 8, 96, "bayer:bayer_scale=3"),
    "low": Preset(480, 10, 96, "bayer:bayer_scale=3"),
    "medium": Preset(720, 15, 128, "sierra2_4a"),
    "high": Preset(1080, 24, 256, "sierra2_4a"),
    "original": Preset(None, None, 256, "sierra2_4a"),
}


@dataclass(frozen=True)
class VideoInfo:
    width: int
    height: int
    duration: float | None
    fps: float | None


async def _run(args: list[str], watch: Path | tuple[Path, ...] | None = None,
               max_bytes: int | None = None) -> bytes:
    """Bound captured output, monitor GIF size, and reap FFmpeg on cancellation."""
    process = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=os.name == "posix",
    )

    async def capture(stream: asyncio.StreamReader, limit: int) -> bytes:
        tail = bytearray()
        while chunk := await stream.read(8192):
            tail.extend(chunk)
            if len(tail) > limit:
                del tail[:-limit]
        return bytes(tail)

    paths = (watch,) if isinstance(watch, Path) else watch or ()

    def check_size() -> None:
        if max_bytes is not None and sum(path.stat().st_size for path in paths if path.exists()) > max_bytes:
            raise NonBugError("The GIF exceeds the configured output limit. Choose a lower quality or shorter clip.")

    async def monitor() -> None:
        while process.returncode is None:
            check_size()
            await asyncio.sleep(0.1)

    stdout = asyncio.create_task(capture(process.stdout, 256 * 1024))
    stderr = asyncio.create_task(capture(process.stderr, 16 * 1024))
    waiter = asyncio.create_task(process.wait())
    monitor_task = asyncio.create_task(monitor())
    try:
        done, _ = await asyncio.wait({waiter, monitor_task}, return_when=asyncio.FIRST_COMPLETED)
        if monitor_task in done:
            await monitor_task
        await waiter
        out, err = await asyncio.gather(stdout, stderr)
        check_size()
        if process.returncode:
            log.warning("%s failed: %s", Path(args[0]).name, err.decode(errors="replace")[-1500:])
            raise NonBugError("FFmpeg could not read or convert this video. The file may be damaged or unsupported.")
        return out
    finally:
        if process.returncode is None:
            try:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except ProcessLookupError:
                pass
        await process.wait()
        for task in (stdout, stderr, waiter, monitor_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(stdout, stderr, waiter, monitor_task, return_exceptions=True)


def _positive_float(value) -> float | None:
    try:
        result = float(value)
        return result if math.isfinite(result) and result > 0 else None
    except (ValueError, TypeError):
        return None


async def probe(source: Path, settings: GifSettings) -> VideoInfo:
    async with asyncio.timeout(30):
        raw = await _run([
            "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
            "-format_whitelist", INPUT_FORMATS, "-select_streams", "v:0",
            "-show_entries", "stream=width,height,duration,avg_frame_rate,r_frame_rate:format=duration",
            "-of", "json", str(source),
        ])
    try:
        data = json.loads(raw)
        stream = data["streams"][0]
        width, height = int(stream["width"]), int(stream["height"])
        duration = _positive_float(stream.get("duration")) or _positive_float(data.get("format", {}).get("duration"))
        fps = None
        for field in ("avg_frame_rate", "r_frame_rate"):
            try:
                fps = _positive_float(Fraction(stream.get(field, "0/0")))
            except (ValueError, ZeroDivisionError):
                pass
            if fps:
                break
    except (ValueError, TypeError, KeyError, IndexError):
        raise NonBugError("This file does not contain a readable video stream.") from None
    if width <= 0 or height <= 0:
        raise NonBugError("The video has invalid dimensions.")
    if width * height > settings.max_source_pixels:
        raise NonBugError("The source resolution exceeds gif_max_source_pixels. Increase the limit or resize the video first.")
    return VideoInfo(width, height, duration, fps)


def clip_length(info: VideoInfo, start: float, duration: float | None) -> float:
    if not math.isfinite(start) or start < 0:
        raise NonBugError("start must be a non-negative number of seconds.")
    if duration is not None and (not math.isfinite(duration) or duration <= 0):
        raise NonBugError("duration must be a positive number of seconds.")
    if info.duration is None:
        if duration is None:
            raise NonBugError("The clip length could not be detected. Set duration explicitly.")
        result = duration
    else:
        if start >= info.duration:
            raise NonBugError("start is beyond the end of the video.")
        remaining = info.duration - start
        result = min(duration, remaining) if duration is not None else remaining
    return result


def filters_for(quality: str, info: VideoInfo, frames: tuple[int, int] | None = None) -> str:
    preset = PRESETS[quality]
    filters = ["setpts=PTS-STARTPTS"]
    if quality == "standard" and info.fps and info.fps > 50:
        filters.append("fps=50")
    if preset.fps is not None:
        fps = min(preset.fps, info.fps) if info.fps else preset.fps
        filters.append(f"fps={fps:.8g}")
    if frames is not None:
        # Split by output frame number, before scaling. Keep the clip's original
        # timestamps so centisecond rounding and VFR delays match the serial GIF.
        filters.append(f"trim=start_frame={frames[0]}:end_frame={frames[1]}")
    if preset.edge is not None:
        filters.append(
            f"scale=w='min(iw,{preset.edge})':h='min(ih,{preset.edge})':"
            "force_original_aspect_ratio=decrease:flags=lanczos"
        )
    filters.append("setsar=1")
    return ",".join(filters)


def _input_args(source: Path, start: float, length: float, threads: int) -> list[str]:
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-hwaccel", "auto", "-filter_threads", str(threads),
        "-filter_complex_threads", str(threads),
        "-threads", str(threads),
        "-protocol_whitelist", "file,pipe", "-format_whitelist", INPUT_FORMATS,
        "-ss", f"{start:.6f}", "-t", f"{length:.6f}", "-i", str(source),
    ]


def _gif_args(common: list[str], palette: Path, output: Path, filters: str,
              preset: Preset, threads: int, length: float, loop: int, frame_count: int | None = None) -> list[str]:
    return common + [
        "-threads", "1", "-protocol_whitelist", "file,pipe", "-format_whitelist", "png_pipe",
        "-i", str(palette), "-t", f"{length:.6f}",
        "-filter_complex", f"[0:v:0]{filters}[v];[v][1:v]paletteuse=dither={preset.dither}:diff_mode=rectangle[out]",
        "-map", "[out]", "-an", "-sn", "-dn", "-map_metadata", "-1",
        "-fps_mode", "passthrough", "-loop", str(loop),
        # Transparent effects need a complete canvas at every section boundary.
        *(["-gifflags", "0"] if preset is PRESETS["standard"] else []),
    ] + (["-frames:v", str(frame_count)] if frame_count is not None else []) + [
        "-threads", str(threads), "-f", "gif", str(output),
    ]


async def _parallel_gif(source: Path, palette: Path, output: Path, quality: str,
                        info: VideoInfo, start: float, length: float,
                        frame_count: int, settings: GifSettings) -> None:
    # Small clips avoid process startup overhead. No worker receives fewer than
    # twelve frames; the FFmpeg thread budget is divided between active workers.
    workers = min(settings.gif_workers, settings.ffmpeg_threads, max(1, frame_count // 12))
    threads = max(1, settings.ffmpeg_threads // workers)
    log.info("Encoding %d frames using %d GIF workers (%d FFmpeg threads each).",
             frame_count, workers, threads)
    common = _input_args(source, start, length, threads)
    if workers == 1:
        await _run(_gif_args(common, palette, output, filters_for(quality, info),
                             PRESETS[quality], threads, length, settings.loop),
                   watch=output, max_bytes=settings.max_output_bytes)
        return
    sections = []
    ranges = []
    for index in range(workers):
        first, last = frame_count * index // workers, frame_count * (index + 1) // workers
        path = output.with_name(f"{output.stem}.part-{index:02d}.gif")
        sections.append((path, last - first))
        ranges.append((first, last + (index < workers - 1)))
    paths = tuple(path for path, _ in sections)
    # Allow a bounded lookahead-frame/header overhead during encoding. The
    # assembled GIF still obeys the output limit, checked on every write.
    intermediate_limit = settings.max_output_bytes + workers * (info.width * info.height * 3 + 2048)
    tasks = []
    try:
        for (path, _), frames in zip(sections, ranges):
            args = _gif_args(common, palette, path, filters_for(quality, info, frames),
                             PRESETS[quality], threads, length, settings.loop, frames[1] - frames[0])
            tasks.append(asyncio.create_task(_run(args, watch=paths, max_bytes=intermediate_limit)))
        try:
            await asyncio.gather(*tasks)
        finally:
            # A failed or timed-out job must stop and reap every worker.
            for task in tasks:
                # Cancelling gather already cancelled its children. A second
                # cancellation can interrupt a sibling while it reaps FFmpeg.
                if not task.done() and not task.cancelling():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await join_sections(sections, output, settings.max_output_bytes, settings.loop)
        except GifJoinError as error:
            log.warning("Parallel GIF join unavailable (%s); retrying with one encoder.", error)
            await _run(_gif_args(_input_args(source, start, length, settings.ffmpeg_threads),
                                 palette, output, filters_for(quality, info), PRESETS[quality],
                                 settings.ffmpeg_threads, length, settings.loop),
                       watch=output, max_bytes=settings.max_output_bytes)
    finally:
        for path in paths:
            path.unlink(missing_ok=True)


async def convert(source: Path, output: Path, quality: str, start: float,
                  duration: float | None, settings: GifSettings) -> None:
    if quality not in PRESETS:
        raise NonBugError("Choose low, medium, high, or original quality.")
    info = await probe(source, settings)
    length = clip_length(info, start, duration)
    preset = PRESETS[quality]
    filters = filters_for(quality, info)
    transparent = int(quality == "standard")
    palette = output.with_suffix(".palette.png")
    common = _input_args(source, start, length, settings.ffmpeg_threads)
    try:
        # Two separate passes avoid palettegen buffering the whole video in RAM.
        log.info("Preparing shared %s GIF palette.", quality)
        if settings.gif_workers > 1:
            # The null output counts the actual post-fps frames during the same
            # palette pass, avoiding estimates that lose VFR or partial frames.
            raw = await _run(common + [
                "-progress", "pipe:1", "-filter_complex",
                f"[0:v:0]{filters},split[count][pal];[pal]palettegen=max_colors={preset.colors}:reserve_transparent={transparent}:stats_mode=full[palette]",
                "-map", "[count]", "-t", f"{length:.6f}", "-an", "-sn", "-dn",
                "-fps_mode", "passthrough", "-threads", "1", "-f", "null", "-",
                "-map", "[palette]", "-frames:v", "1", "-update", "1", "-threads", "1", str(palette),
            ])
            counts = [int(line[6:]) for line in raw.splitlines() if line.startswith(b"frame=")]
            if not counts or counts[-1] <= 0:
                raise NonBugError("The clip produced no GIF frames. Try an earlier start time or a longer duration.")
            await _parallel_gif(source, palette, output, quality, info, start, length, counts[-1], settings)
        else:
            await _run(common + [
                "-t", f"{length:.6f}", "-map", "0:v:0", "-an", "-sn", "-dn",
                "-vf", f"{filters},palettegen=max_colors={preset.colors}:reserve_transparent={transparent}:stats_mode=full",
                "-frames:v", "1", "-update", "1", "-threads", "1", str(palette),
            ])
            await _run(_gif_args(common, palette, output, filters, preset, settings.ffmpeg_threads, length, settings.loop),
                       watch=output, max_bytes=settings.max_output_bytes)
        if not output.is_file() or output.stat().st_size < 13:
            raise NonBugError("The clip produced no GIF frames. Try an earlier start time or a longer duration.")
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    finally:
        palette.unlink(missing_ok=True)
