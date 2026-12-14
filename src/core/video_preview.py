"""Browser playback and Discord previews for hosted media."""

import asyncio
from dataclasses import replace
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory

from processing.ffmpeg.ffprobe import get_resolution
from processing.ffmpeg.parallel_gif import GifSettings, convert
from processing.run_command import run_command
from utils.tempfiles import reserve_tempfile


GIF_PREVIEW_BYTES = 6_000_000


def is_gif(path):
    # The filename in a hosted URL is user-editable.
    with open(path, "rb") as source:
        return source.read(6) in (b"GIF87a", b"GIF89a")


async def gif_preview(path, limit):
    """Keep the original on the media host and send a bounded animated sample to Discord."""
    settings = replace(GifSettings.from_config(), max_output_bytes=min(GIF_PREVIEW_BYTES, limit))
    with TemporaryDirectory(prefix="gif-preview-") as directory:
        preview = Path(directory) / "preview.gif"
        async with asyncio.timeout(15):
            await convert(Path(path), preview, "preview", 0, 6, settings)
            return await asyncio.to_thread(preview.read_bytes)


async def prepare_preview(video):
    width, height = await get_resolution(video)
    poster = reserve_tempfile("jpg")
    await run_command("ffmpeg", "-v", "error", "-i", video, "-map", "0:v:0",
                      "-vf", "scale='min(640,iw)':-2", "-frames:v", "1", "-update", "1", poster)
    return poster, width, height


def watch_page(title, origin, token, width, height):
    title = escape(title, quote=True)
    base = escape(f"{origin}/media/{token}", quote=True)
    page = f"{base}/video/watch"
    stream = f"{base}/video/play.mp4"
    poster = f"{base}/video/poster.jpg"
    download = f"{base}/video/download.mp4"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta property="og:type" content="video.other">
<meta property="og:title" content="{title}">
<meta property="og:site_name" content="MediaForge">
<meta property="og:url" content="{page}">
<meta property="og:video" content="{stream}">
<meta property="og:video:type" content="video/mp4">
<meta property="og:video:width" content="{width}">
<meta property="og:video:height" content="{height}">
<meta property="og:image" content="{poster}">
<meta property="og:image:type" content="image/jpeg">
</head>
<body>
<h1>{title}</h1>
<video controls playsinline preload="metadata" poster="{poster}" style="max-width:100%;max-height:80vh">
<source src="{stream}" type="video/mp4">
</video>
<p><a href="{download}">Download video</a></p>
</body>
</html>"""
