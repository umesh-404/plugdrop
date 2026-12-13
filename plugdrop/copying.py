"""Moving bytes: fast reads from the phone, and copies that are proven identical."""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import os
import time
import uuid
from collections import deque
from contextlib import aclosing
from ctypes import wintypes

from .device import LOST
from .fastlane import AHEAD, CHUNK, FastLane, Part, Stopped


class CopyError(Exception):
    pass


class Cancelled(Exception):
    pass


_cleanups: set[asyncio.Task] = set()  # keeps them alive until they are done
PATIENT = 30  # seconds for one answer on a connection that has no limit of its own


async def answer(request, seconds: float = PATIENT):
    """The phone's answer to a request. Its library would wait for it forever."""
    try:
        async with asyncio.timeout(seconds):
            return await request
    except TimeoutError:
        raise ConnectionError("The iPhone stopped answering.") from None


async def read_chunks(afc, path: str, size: int, start: int = 0, chunk: int = CHUNK, stopped=lambda: False):
    """Yield `size` bytes of a file on the phone, in order, starting at `start`."""
    handle = await answer(afc.fopen(path, "r"))
    waiting: deque[asyncio.Task] = deque()
    offset, end = start, start + size
    try:
        while offset < end or waiting:
            while offset < end and len(waiting) < AHEAD:
                n = min(chunk, end - offset)
                waiting.append(asyncio.create_task(_exactly(afc, handle, n, offset, path)))
                offset += n
            end_of_patience = time.monotonic() + PATIENT
            while not (await asyncio.wait([waiting[0]], timeout=0.25))[0]:
                if stopped():
                    raise Cancelled
                if time.monotonic() > end_of_patience:
                    raise ConnectionError("The iPhone stopped answering.")
            yield waiting.popleft().result()
    finally:
        # A closed video cancels this again and again, so the tidying up runs on its own:
        # otherwise every skipped video would stay open on the phone.
        cleanup = asyncio.create_task(_finish(afc, handle, waiting))
        _cleanups.add(cleanup)
        cleanup.add_done_callback(_cleanups.discard)
        await asyncio.shield(cleanup)


async def _finish(afc, handle, waiting) -> None:
    for task in waiting:
        task.add_done_callback(lambda t: t.cancelled() or t.exception())  # nobody else will look at it
    try:
        if waiting and (await asyncio.wait(waiting, timeout=2))[1]:
            return  # it has stopped answering
        await answer(afc.fclose(handle), 2)
    except Exception:  # the connection is gone; the original error matters more
        pass


async def _exactly(afc, handle, n: int, offset: int, path: str) -> bytes:
    data = await afc.pread(handle, n, offset)
    if len(data) != n:
        raise CopyError(f"{path.rsplit('/', 1)[-1]} changed while it was being read")
    return data


async def phone_hash(afc, path: str) -> bytes | None:
    """SHA-1 computed by the phone itself, or None if this iOS can't do it."""
    try:
        return await answer(afc.get_file_hash(path), 180)  # a huge video takes a while
    except OSError as e:
        if isinstance(e, ConnectionError):
            raise
        return None


def local_hash(path: str) -> bytes:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha1").digest()


async def same_file(phone_afc, src: str, size: int, local: str) -> bool:
    if os.path.getsize(local) != size:
        return False
    theirs, ours = await asyncio.gather(phone_hash(phone_afc, src), asyncio.to_thread(local_hash, local))
    return theirs is not None and theirs == ours


async def download(source, src: str, size: int, part: Part, on_bytes=lambda n: None, stopped=lambda: False) -> bytes:
    """Copy a file, or what is still missing of it, from the phone to the PC. Returns the SHA-1 of all of it."""
    if isinstance(source, FastLane):
        try:
            return await source.download(src, size, part, on_bytes, stopped)
        except Stopped:
            raise Cancelled from None
    async with aclosing(read_chunks(source, src, size - part.done, part.done, stopped=stopped)) as chunks:
        with open(part.path, "r+b") as f:
            f.seek(part.done)
            async for chunk in chunks:
                await asyncio.to_thread(part.add, f, chunk)
                on_bytes(len(chunk))
                if stopped():
                    raise Cancelled
    return part.sha.digest()


async def pull(source, checker, src: str, size: int, target: str, modified: float, created: float,
               on_bytes=lambda n: None, stopped=lambda: False, parts: dict[tuple[str, str], Part] | None = None) -> bool:
    """Copy one file to `target`, which must not exist. Returns True if the checksum was confirmed.

    The data goes to a .part file that is renamed only once it is complete and matches, so a
    file with its final name is always whole. If the connection breaks, the unfinished file is
    left in `parts`, and the next call for the same file carries on from there.
    """
    part = parts.pop((src, target), None) if parts is not None else None
    for attempt in (1, 2):
        part = part or Part(f"{target}.{uuid.uuid4().hex[:8]}.part")  # never shared with another copy
        theirs = asyncio.create_task(phone_hash(checker, src))
        try:
            ours = await download(source, src, size, part, on_bytes, stopped)
            expected = await theirs
            if expected is None or expected == ours:
                await asyncio.to_thread(set_times, part.path, created, modified)
                os.rename(part.path, target)  # on Windows this refuses to replace an existing file
                return expected is not None
            discard(part, on_bytes)
            part = None
        except BaseException as e:
            await asyncio.gather(theirs, return_exceptions=True)
            if parts is not None and isinstance(e, LOST):
                parts[src, target] = part
            else:
                discard(part, on_bytes)
            raise
    raise CopyError("The copy didn't match the original, twice. Try another cable or port.")


def discard(part: Part, on_bytes) -> None:
    on_bytes(-part.done)
    _remove(part.path)


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def set_times(path: str, created: float, modified: float) -> None:
    """Give the copy the photo's own dates, so it sorts correctly in Explorer and editors."""
    try:
        os.utime(path, (modified, modified))
    except (OSError, OverflowError, ValueError):
        return  # a date Windows can't store is no reason to lose the copy
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.SetFileTime.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), wintypes.LPVOID, wintypes.LPVOID]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(path, 0x100, 7, None, 3, 0x02000000, None)  # FILE_WRITE_ATTRIBUTES, OPEN_EXISTING
    if not handle or handle == wintypes.HANDLE(-1).value:
        return
    try:
        ticks = max(0, int((created + 11644473600) * 10_000_000))
        kernel.SetFileTime(handle, ctypes.byref(wintypes.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)), None, None)
    finally:
        kernel.CloseHandle(handle)
