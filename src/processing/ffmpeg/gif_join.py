# Adapted from reamnet/Discord-Video2Gif-Bot v1.4.1 (5a27910). See src/processing/ffmpeg/LICENSE.video2gif.
"""Join our FFmpeg GIF sections without decoding or encoding them again."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import BinaryIO, Iterator

from processing.common import NonBugError


class GifJoinError(Exception):
    """An unexpected section layout requires the single-encoder fallback."""


def _read(stream: BinaryIO, size: int) -> bytes:
    value = stream.read(size)
    if len(value) != size:
        raise GifJoinError("Truncated GIF section")
    return value


def _header(stream: BinaryIO) -> bytes:
    header = _read(stream, 13)
    if header[:6] not in (b"GIF87a", b"GIF89a"):
        raise GifJoinError("Invalid GIF section header")
    if header[10] & 0x80:
        header += _read(stream, 3 * (1 << ((header[10] & 7) + 1)))
    return header


def _blocks(stream: BinaryIO, size: int) -> None:
    while count := _read(stream, 1)[0]:
        if stream.tell() + count > size:
            raise GifJoinError("Truncated GIF data block")
        stream.seek(count, 1)


def _frames(stream: BinaryIO, size: int) -> Iterator[tuple[int, int, bytes]]:
    control = None
    while True:
        position = stream.tell()
        tag = _read(stream, 1)[0]
        if tag == 0x3B:
            if control is not None or stream.tell() != size:
                raise GifJoinError("Invalid GIF section trailer")
            return
        if tag == 0x21:
            label = _read(stream, 1)[0]
            if label == 0xF9:
                block = _read(stream, 6)
                if block[0] != 4 or block[-1] != 0 or control is not None:
                    raise GifJoinError("Invalid GIF frame control")
                control = position
            else:
                _blocks(stream, size)
        elif tag == 0x2C:
            descriptor = _read(stream, 9)
            if descriptor[8] & 0x80:
                _read(stream, 3 * (1 << ((descriptor[8] & 7) + 1)))
            _read(stream, 1)  # LZW minimum code size.
            _blocks(stream, size)
            end = stream.tell()
            yield control if control is not None else position, end, descriptor
            control = None
        else:
            raise GifJoinError("Unexpected GIF section block")


async def join_sections(sections: list[tuple[Path, int]], output: Path, max_bytes: int, loop: int = 0) -> None:
    """Copy exact frame delays and compressed images; drop boundary lookahead.

    A non-final section encodes one extra frame so FFmpeg computes the preceding
    frame's delay from the real next timestamp. That extra frame isn't copied.
    File copies yield frequently so the bot stays responsive and cancellation
    cannot leave a background thread writing into an already-cleaned job.
    """
    written = 0

    def write(stream: BinaryIO, data: bytes) -> None:
        nonlocal written
        if written + len(data) > max_bytes:
            raise NonBugError("The GIF exceeds the configured output limit. Choose a lower quality or shorter clip.")
        stream.write(data)
        written += len(data)

    try:
        with output.open("wb") as destination:
            expected_header = None
            for index, (path, keep) in enumerate(sections):
                with path.open("rb") as source:
                    size = path.stat().st_size
                    header = _header(source)
                    if expected_header is None:
                        expected_header = header
                        write(destination, header)
                        if loop >= 0:
                            write(destination, b"\x21\xff\x0bNETSCAPE2.0\x03\x01" + loop.to_bytes(2, "little") + b"\x00")
                    elif header != expected_header:
                        raise GifJoinError("GIF sections have different palettes or dimensions")
                    count = 0
                    for first, end, descriptor in _frames(source, size):
                        if count == 0:
                            # Every section must start with a complete canvas;
                            # otherwise the preceding section could show through.
                            if descriptor[:4] != b"\0\0\0\0" or descriptor[4:8] != header[6:10]:
                                raise GifJoinError("GIF section does not start with a full frame")
                        count += 1
                        if count <= keep:
                            source.seek(first)
                            remaining = end - first
                            while remaining:
                                chunk = _read(source, min(256 * 1024, remaining))
                                write(destination, chunk)
                                remaining -= len(chunk)
                                await asyncio.sleep(0)
                        source.seek(end)
                    expected = keep + (index < len(sections) - 1)
                    if count != expected:
                        raise GifJoinError("GIF section has an unexpected frame count")
            write(destination, b";")
    except BaseException:
        output.unlink(missing_ok=True)
        raise
