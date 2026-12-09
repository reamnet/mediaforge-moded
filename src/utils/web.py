import mimetypes
from pathlib import PurePosixPath
from urllib.parse import urlparse

import aiofiles
import aiohttp
import humanize

import config
import processing.common
from core.clogs import logger
from processing.mediatype import GIF
from utils.tempfiles import GifvUrl, reserve_tempfile


async def saveurl(url: str) -> str:
    """Stream a media URL to a temporary file within the configured size limit."""
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=600)) as session:
        async with session.get(url) as response:
            response.raise_for_status()
            if response.status != 200:
                raise processing.common.NonBugError(f"The media host returned HTTP {response.status}.")

            limit = config.max_file_size
            too_big = f"The input exceeds the configured download limit of {humanize.naturalsize(limit)}."
            if (response.content_length or 0) > limit:
                raise processing.common.NonBugError(too_big)

            suffix = mimetypes.guess_extension(response.content_type) or PurePosixPath(urlparse(url).path).suffix
            extension = suffix.removeprefix(".")
            if not (extension.isascii() and extension.isalnum() and len(extension) <= 16):
                extension = None
            name = reserve_tempfile(extension)
            if isinstance(url, GifvUrl):
                name.mt = GIF
            downloaded = 0
            async with aiofiles.open(name, mode="wb") as output:
                async for chunk in response.content.iter_chunked(256 * 1024):
                    downloaded += len(chunk)
                    if downloaded > limit:
                        raise processing.common.NonBugError(too_big)
                    await output.write(chunk)
            logger.info("Saved media input (%s).", humanize.naturalsize(downloaded))
            return name


async def saveurls(urls: list):
    """
    saves list of URLs and returns it
    :param urls: list of urls
    :return: list of files
    """
    if not urls:
        return False
    files = []
    for url in urls:
        files.append(await saveurl(url))
    return files


async def contentlength(url):
    async with aiohttp.ClientSession(headers={'Connection': 'keep-alive'}) as session:
        # i used to make a head request to check size first, but for some reason head requests can be super slow
        async with session.get(url) as resp:
            if resp.status == 200:
                if "Content-Length" not in resp.headers:  # size of file to download
                    return False
                else:
                    return int(resp.headers["Content-Length"])
