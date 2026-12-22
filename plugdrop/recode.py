"""The iPhone sends its screen as HEVC. For PCs that can't play that, this turns it into H.264, which all of them can."""

from __future__ import annotations

import asyncio
import logging
import secrets
from contextlib import aclosing
from fractions import Fraction

from . import webtalk

log = logging.getLogger("plugdrop.recode")
KEY, DELTA, KEY_AFTER_LOSS, NEW_DECODER = range(4)
TALLEST = 1400  # pixels; enough for a window, and quick to compute


class Recoder:
    """A second address that serves the same stream, in H.264."""

    def __init__(self, port: int, password: str):
        self._port, self._password, self._server = port, password, None
        self._viewers: set[asyncio.Task] = set()

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return self._server.sockets[0].getsockname()[1]

    def stop(self) -> None:
        self._server.close()
        for task in self._viewers:
            task.cancel()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self._viewers.add(task)
        try:
            await reader.readline()
            login = ""
            while (line := (await reader.readline()).decode("latin-1")).strip():
                if line.lower().startswith("authorization:"):
                    login = line.partition(":")[2].strip()
            if not secrets.compare_digest(login, webtalk.login(self._password)):
                return
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nConnection: close\r\n\r\n")
            async with aclosing(webtalk.stream(self._port, self._password, "/stream.bin")) as parts:
                converter = Converter()
                async for kind, data in webtalk.messages(parts):
                    if kind == NEW_DECODER:
                        converter = Converter()
                    elif kind <= KEY_AFTER_LOSS:
                        for is_key, frame in await asyncio.to_thread(converter.convert, data, kind != DELTA):
                            writer.write(webtalk.message(KEY if is_key else DELTA, frame))
                    else:
                        writer.write(webtalk.message(kind, data))
                    await writer.drain()
        except (OSError, asyncio.IncompleteReadError, asyncio.CancelledError):
            pass
        except Exception:
            log.exception("converting the video")
        finally:
            self._viewers.discard(task)
            writer.close()


class Converter:
    def __init__(self):
        import av

        self._av = av
        self._decoder = av.CodecContext.create("hevc", "r")
        self._decoder.flags |= av.codec.context.Flags.low_delay
        self._encoder, self._count = None, 0

    def convert(self, data: bytes, key: bool) -> list[tuple[bool, bytes]]:
        """One picture in, usually one picture out. A key picture stays one, so that viewers can begin there."""
        plain, at = bytearray(), 0
        while at + 4 <= len(data):  # lengths in front of the parts become start codes
            size = int.from_bytes(data[at:at + 4], "big")
            plain += b"\0\0\0\1" + data[at + 4:at + 4 + size]
            at += 4 + size
        out = []
        try:
            frames = self._decoder.decode(self._av.Packet(bytes(plain)))
        except self._av.error.InvalidDataError:
            return []  # not decodable without the picture before it; the next key picture mends that
        for frame in frames:
            scale = min(1, TALLEST / max(frame.width, frame.height))
            width, height = (int(n * scale) // 2 * 2 for n in (frame.width, frame.height))
            if not self._encoder or (self._encoder.width, self._encoder.height) != (width, height):
                self._encoder = self._av.CodecContext.create("libx264", "w")
                self._encoder.width, self._encoder.height, self._encoder.pix_fmt = width, height, "yuv420p"
                self._encoder.time_base, self._encoder.framerate = Fraction(1, 60), Fraction(60)
                self._encoder.options = {"preset": "ultrafast", "tune": "zerolatency", "profile": "baseline", "crf": "20", "g": "600", "forced-idr": "1"}
                key = True
            small = frame.reformat(width, height, "yuv420p")
            small.pts, small.time_base = self._count, Fraction(1, 60)
            small.pict_type = self._av.video.frame.PictureType.I if key else self._av.video.frame.PictureType.NONE
            self._count += 1
            out += [(p.is_keyframe, bytes(p)) for p in self._encoder.encode(small)]
        return out
