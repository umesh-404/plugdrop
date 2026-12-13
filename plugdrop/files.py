"""Browsing and sending files: app folders (read and write) and the phone's media area (read only)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import posixpath
import re
import unicodedata
import uuid
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime

from .copying import AHEAD, CopyError, answer, phone_hash
from .device import LOST, Phone

log = logging.getLogger("plugdrop")
MEDIA = "media"
BLOCK = 1 << 20
_sending: set[str] = set()  # temporary names in use right now


class BadPath(Exception):
    pass


@dataclass(frozen=True)
class Place:
    """Either one app's shared folder, or the phone's media area."""

    id: str

    @property
    def writable(self) -> bool:
        return self.id != MEDIA

    def full(self, path: str) -> str:
        parts = [p for p in path.split("/") if p]
        if any(p in (".", "..") for p in parts) or "\0" in path:
            raise BadPath(path)
        root = "/Documents" if self.writable else ""
        return (root + "/" + "/".join(parts)).rstrip("/") or "/"

    @asynccontextmanager
    async def open(self, phone: Phone):
        if self.writable:
            async with phone.app_files(self.id) as afc:
                yield afc
        else:
            yield phone.media()


def seconds(when) -> float:
    """Unix time, or 0 for dates Windows can't handle (files dated 1970 are common on the phone)."""
    try:
        return when.timestamp()
    except (OSError, OverflowError, ValueError):
        return 0.0


def dates(info: dict) -> tuple[float, float]:
    """When a file on the phone was created and last changed."""
    modified = seconds(info["st_mtime"])
    return seconds(info.get("st_birthtime", info["st_mtime"])) or modified, modified


async def listing(phone: Phone, place: Place, path: str) -> list[dict]:
    async with place.open(phone) as afc:
        folder = place.full(path)
        limit = asyncio.Semaphore(16)

        async def entry(name: str) -> dict | None:
            async with limit:
                try:
                    info = await afc.stat(posixpath.join(folder, name))
                except OSError as e:
                    if isinstance(e, ConnectionError):
                        raise
                    return None
            return {
                "name": name, "dir": info["st_ifmt"] == "S_IFDIR",
                "size": info["st_size"],
                "created": dates(info)[0], "modified": dates(info)[1],
            }

        entries = await asyncio.gather(*(entry(n) for n in await afc.listdir(folder)))
    return sorted((e for e in entries if e), key=lambda e: (not e["dir"], e["name"].casefold()))


async def send(phone: Phone, place: Place, folder: str, name: str, body, created: float | None = None,
               modified: float | None = None) -> dict:
    """Write one file into an app's folder, with its own dates. Never replaces what is there; verified before it
    gets its name."""
    if not place.writable:
        raise BadPath("This area is read only.")
    parts = [p for p in name.replace("\\", "/").split("/") if p]
    if not parts:
        raise BadPath(name)
    target_folder = place.full("/".join([folder, *parts[:-1]]))
    async with place.open(phone) as afc:
        if target_folder != place.full(""):
            await afc.makedirs(target_folder)
        for name in await afc.listdir(target_folder):  # left behind when a cable was pulled
            if re.fullmatch(r"\.plugdrop-[0-9a-f]{8}\.part", name) and name not in _sending:
                await afc.rm_single(f"{target_folder}/{name}", force=True)
        temporary = f".plugdrop-{uuid.uuid4().hex[:8]}.part"
        part = f"{target_folder}/{temporary}"
        _sending.add(temporary)
        sha, size = hashlib.sha1(), 0
        writes: deque[asyncio.Task] = deque()
        try:
            handle = await answer(afc.fopen(part, "w"))
            try:
                async for data in _blocks(body):
                    sha.update(data)
                    size += len(data)
                    writes.append(asyncio.create_task(afc.fwrite(handle, data)))  # sent in order, answered later
                    if len(writes) >= AHEAD:
                        await answer(writes.popleft())
                while writes:
                    await answer(writes.popleft())
            finally:
                await answer(asyncio.gather(*writes, return_exceptions=True))
                await answer(afc.fclose(handle))
            stored = (await afc.stat(part))["st_size"]
            theirs = await phone_hash(afc, part)
            if stored != size or (theirs is not None and theirs != sha.digest()):
                raise CopyError("The file on the iPhone didn't match. Try again with another cable or port.")
            dated = await _set_dates(afc, part, created, modified)
            final = await _free_name(afc, target_folder, parts[-1])
            await afc.rename(part, f"{target_folder}/{final}")
        except BaseException:
            try:
                await answer(afc.rm_single(part, force=True), 3)
            except Exception:
                pass
            raise
        finally:
            _sending.discard(temporary)
    return {"name": final, "size": size, "verified": theirs is not None, "dated": dated}


async def _set_dates(afc, path: str, created: float | None, modified: float | None) -> bool:
    """Give a file on the phone its original dates. False if that wasn't possible."""
    if modified is None:
        return False
    try:
        # iOS has no call for the creation date, but moves it back when the modified date becomes earlier.
        # Windows shows a creation date later than the modified one for anything once copied; the phone can't.
        first = min(modified, modified if created is None else created)
        await afc.set_file_time(path, datetime.fromtimestamp(first))
        if first != modified:
            await afc.set_file_time(path, datetime.fromtimestamp(modified))
        return True
    except LOST:
        raise
    except Exception as e:  # the file itself arrived safely
        log.warning("dates not kept for a sent file: %r", e)
        return False


async def _blocks(body):
    """Regroup a stream of small pieces into blocks worth sending."""
    held = bytearray()
    async for piece in body:
        held += piece
        if len(held) >= BLOCK:
            yield bytes(held)
            held = bytearray()
    if held:
        yield bytes(held)


def same(name: str) -> str:
    """The form in which the phone compares names: accents and capitals may be stored either way."""
    return unicodedata.normalize("NFC", name).casefold()


async def _free_name(afc, folder: str, name: str) -> str:
    taken = {same(n) for n in await afc.listdir(folder)}
    stem, dot, ext = name.rpartition(".")
    if not stem:
        stem, dot, ext = name, "", ""
    candidate, n = name, 2
    while same(candidate) in taken:
        candidate, n = f"{stem} {n}{dot}{ext}", n + 1
    return candidate
