"""Fetch direct video inputs with bounded reads and public-only destinations."""

import asyncio
import ipaddress
import socket

import aiofiles
import aiohttp
from aiohttp.helpers import is_ip_address
from yarl import URL

import config
from processing.common import NonBugError
from utils import trymagic
from utils.tempfiles import reserve_tempfile


def is_public(address):
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96"):
            return False
        ip = ip.ipv4_mapped or ip
    return ip.is_global and not ip.is_multicast


def public_http_url(value):
    try:
        url = URL(value)
        host = url.raw_host
        if (url.scheme not in {"http", "https"} or not host or url.user is not None
                or url.port not in {80, 443} or "%" in host or any(c.isspace() for c in str(value))):
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if is_ip_address(host):
                raise ValueError  # aiohttp skips DNS resolution for address-like hosts.
        else:
            if not is_public(str(address)):
                raise ValueError
    except (ValueError, UnicodeError):
        raise NonBugError("Use a public HTTP or HTTPS video link on port 80 or 443.") from None
    return url


class PublicResolver(aiohttp.abc.AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_UNSPEC):
        addresses = await asyncio.get_running_loop().getaddrinfo(host, port, family=family,
                                                                type=socket.SOCK_STREAM)
        if not addresses or any(not is_public(item[4][0]) for item in addresses):
            raise NonBugError("The video link resolves to a private or non-public address.")
        return [{"hostname": host, "host": address[0], "port": port, "family": family,
                 "proto": protocol, "flags": socket.AI_NUMERICHOST}
                for family, _, protocol, _, address in addresses]

    async def close(self):
        pass


async def save_public_video(value):
    """Save a direct video, returning None for pages or streams that need extraction."""
    timeout = getattr(config, "video_job_timeout", 300)
    try:
        async with asyncio.timeout(timeout), aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(resolver=PublicResolver()),
                timeout=aiohttp.ClientTimeout(total=None, connect=20, sock_read=30),
                headers={"Accept-Encoding": "identity"}, auto_decompress=False,
                cookie_jar=aiohttp.DummyCookieJar()) as client:
            url = public_http_url(value)
            for _ in range(6):
                async with client.get(url, allow_redirects=False) as response:
                    location = response.headers.get("Location")
                    if response.status in {301, 302, 303, 307, 308} and location:
                        url = public_http_url(response.url.join(URL(location)))
                        continue
                    if response.status in {401, 403}:
                        return None
                    if response.status != 200:
                        raise NonBugError(f"The video host returned HTTP {response.status}.")
                    if response.content_type in {
                        "text/html", "application/xhtml+xml", "application/json", "application/dash+xml",
                        "application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl",
                    }:
                        return None
                    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                        raise NonBugError("The video host returned an unsupported content encoding.")
                    if (response.content_length or 0) > config.max_file_size:
                        raise NonBugError("This video exceeds the configured input size limit.")
                    path = reserve_tempfile("video")
                    received = 0
                    async with aiofiles.open(path, "wb") as output:
                        async for chunk in response.content.iter_chunked(256 * 1024):
                            received += len(chunk)
                            if received > config.max_file_size:
                                raise NonBugError("This video exceeds the configured input size limit.")
                            await output.write(chunk)
                    if not received:
                        raise NonBugError("The video host returned an empty file.")
                    mime = await asyncio.to_thread(trymagic.from_file, path, mime=True) or ""
                    if mime == "text/html":
                        return None
                    if not (mime.startswith("video/") or mime == "application/ogg"):
                        raise NonBugError("The downloaded file is not a recognized video container.")
                    return path
            raise NonBugError("The video link redirects too many times.")
    except (aiohttp.ClientError, OSError, TimeoutError):
        raise NonBugError("Could not download the video. Check the link and try again.") from None
