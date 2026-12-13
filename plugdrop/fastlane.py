"""A fast, read-only file reader for the iPhone.

pymobiledevice3 moves file data through asyncio streams, which tops out around 200 MB/s. That is
plenty for a USB 2 cable and far too little for a USB 3 one. A FastLane speaks the same protocol
(AFC) over a plain socket on its own thread: the kernel fills one reused buffer, which is hashed
and written without further copies. It knows only three requests (open, read, close), so it cannot
change anything on the phone.
"""

from __future__ import annotations

import asyncio
import hashlib
import socket
import struct
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from pymobiledevice3.exceptions import AfcException, AfcFileNotFoundError

MAGIC = b"CFA6LPAA"
HEADER = struct.Struct("<8sQQQQ")  # magic, whole length, header length, packet number, operation
STATUS, DATA, OPEN, OPENED, CLOSE, READ_AT = 0x01, 0x02, 0x0D, 0x0E, 0x14, 0x27
READ_ONLY = 1
NOT_FOUND = 8

CHUNK = 4 << 20
AHEAD = 4  # reads requested before the first one arrives; keeps the cable busy
SILENCE = 8  # seconds without data on any lane before a waiting one is opened anew


class Part:
    """A file on its way to the PC. It remembers how far it has got, so a new connection can carry on from there."""

    def __init__(self, path: str):
        self.path, self.done, self.sha = path, 0, hashlib.sha1()
        open(path, "xb").close()

    def add(self, out, data) -> None:
        written = 0
        while written < len(data):
            written += out.write(data[written:])
        self.sha.update(data)  # only what is safely written counts
        self.done += len(data)


class Pulse:
    """When any of a phone's lanes last received data. The iPhone can leave one lane waiting for as long as another
    is busy, so a silent lane alone means nothing."""

    def __init__(self):
        self.last = time.monotonic()


class Stopped(Exception):
    pass


class FastLane:
    def __init__(self, sock: socket.socket, pulse: Pulse | None = None):
        sock.settimeout(0.5)  # how often a waiting lane looks up to see whether it was closed
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        self._sock = sock
        self._thread = ThreadPoolExecutor(1, thread_name_prefix="fastlane")
        self._buffer = memoryview(bytearray(CHUNK))
        self._head = memoryview(bytearray(HEADER.size))
        self._closed = False
        self.broken = False  # its answers no longer line up with its requests; it must be replaced
        self._stopped = lambda: False
        self._pulse = pulse or Pulse()
        self._sent = 0
        self._waiting: deque[int] = deque()  # packet numbers, in the order the phone will answer

    async def download(self, src: str, size: int, part: Part, on_bytes=lambda n: None, stopped=lambda: False) -> bytes:
        """Copy a file, or what is still missing of it, from the phone to the PC. Returns the SHA-1 of all of it."""
        if self._closed or self.broken:
            raise ConnectionError("The iPhone was disconnected.")
        loop = asyncio.get_running_loop()

        def report(n: int) -> None:
            loop.call_soon_threadsafe(on_bytes, n)

        cancelled = False
        work = loop.run_in_executor(self._thread, self._download, src, size, part, report, lambda: cancelled or stopped())
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            cancelled = True  # the thread still owns the file; wait until it has let go
            await asyncio.gather(work, return_exceptions=True)
            raise

    async def check(self, src: str, start: bytes) -> None:
        """Make sure this lane works by reading the first bytes of a file with known contents."""
        def read():
            handle = self._open(src)
            try:
                self._send(READ_AT, struct.pack("<QQQ", handle, len(start), 0))
                return bytes(self._answer())
            finally:
                self._close(handle)
        if (found := await asyncio.get_running_loop().run_in_executor(self._thread, read)) != start:
            raise RuntimeError(f"unexpected data: {found[:16]!r}")

    async def close(self) -> None:
        self._closed = True
        await asyncio.to_thread(self._thread.shutdown)
        self._sock.close()

    # -- everything below runs on the lane's own thread --------------------

    def _download(self, src: str, size: int, part: Part, report, stopped) -> bytes:
        self._stopped = stopped
        handle = self._open(src)
        try:
            with open(part.path, "r+b", buffering=0) as out:
                out.seek(part.done)
                asked = part.done
                while part.done < size:
                    while asked < size and len(self._waiting) < AHEAD:
                        n = min(CHUNK, size - asked)
                        self._send(READ_AT, struct.pack("<QQQ", handle, n, asked))
                        asked += n
                    expected = min(CHUNK, size - part.done)
                    got = self._answer()
                    if len(got) != expected:
                        raise AfcException(f"{src.rsplit('/', 1)[-1]} changed while it was being read", None, src)
                    part.add(out, got)
                    report(expected)
                    if stopped():
                        raise Stopped
        finally:
            self._stopped = lambda: False
            self._close(handle)
        return part.sha.digest()

    def _open(self, src: str) -> int:
        self._send(OPEN, struct.pack("<Q", READ_ONLY) + src.encode() + b"\0")
        return struct.unpack("<Q", self._answer(OPENED))[0]

    def _close(self, handle: int) -> None:
        """Close the file and take in answers still under way, so the next file starts clean."""
        if self.broken:
            return
        try:
            self._send(CLOSE, struct.pack("<Q", handle))
            while self._waiting:
                try:
                    self._answer()
                except AfcException:
                    pass
        except ConnectionError:
            pass  # the original problem is already being reported

    def _send(self, operation: int, payload: bytes) -> None:
        length = HEADER.size + len(payload)
        try:
            self._sock.sendall(HEADER.pack(MAGIC, length, length, self._sent, operation) + payload)
        except OSError as e:
            self.broken = True
            raise ConnectionError("The iPhone stopped answering.") from e
        self._waiting.append(self._sent)
        self._sent += 1

    def _answer(self, wanted: int | None = None) -> memoryview:
        self._fill(self._head)
        magic, length, _, number, operation = HEADER.unpack(self._head)
        length -= HEADER.size
        if magic != MAGIC or not 0 <= length <= CHUNK or number != self._waiting[0]:
            self.broken = True
            self._sock.close()
            raise ConnectionError("The iPhone sent something unexpected.")
        data = self._buffer[:length]
        self._fill(data)
        self._waiting.popleft()
        if operation == STATUS:
            code = struct.unpack_from("<Q", data)[0]
            if code == 0 and wanted is None:
                return data[:0]
            raise (AfcFileNotFoundError if code == NOT_FOUND else AfcException)("The iPhone could not read this file", code)
        return data

    def _fill(self, view: memoryview) -> None:
        got, start = 0, time.monotonic()
        while got < len(view):
            if self._closed:
                raise ConnectionError("The connection was closed.")
            try:
                n = self._sock.recv_into(view[got:])
            except TimeoutError:
                if self._stopped() and time.monotonic() > start + 1:
                    self.broken = True  # no use waiting for the rest
                    raise Stopped from None
                if time.monotonic() < max(start, self._pulse.last) + SILENCE:
                    continue
                self.broken = True
                raise ConnectionError("The iPhone stopped answering.") from None
            except OSError as e:
                self.broken = True
                raise ConnectionError("The iPhone stopped answering.") from e
            if not n:
                self.broken = True
                raise ConnectionError("The iPhone was disconnected.")
            got += n
            self._pulse.last = time.monotonic()
