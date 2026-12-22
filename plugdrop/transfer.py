"""Copy jobs: photos with everything that belongs to them, and files from apps."""

from __future__ import annotations

import asyncio
import itertools
import logging
import os
import re
import shutil
import time
import uuid
from collections import defaultdict, deque
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

import pillow_heif
from PIL import Image, ImageOps

from .copying import Cancelled, CopyError, discard, pull, same_file, set_times
from .device import LOST, Phone
from .files import Place, dates
from .library import Asset, Library

pillow_heif.register_heif_opener()
log = logging.getLogger("plugdrop")
PARALLEL = 4
RETRIES = 5  # reconnections in a row without receiving anything
BRIEF = 3  # seconds a reconnection may take before it is worth mentioning
MEDIA_SUFFIXES = (".HEIC", ".HEIF", ".JPG", ".JPEG", ".PNG", ".DNG", ".MOV", ".MP4")
RESERVED = {"con", "prn", "aux", "nul", *(f"{p}{n}" for p in ("com", "lpt") for n in range(1, 10))}


@dataclass
class PhotoOptions:
    edited: bool = True
    live_video: bool = True
    sidecars: bool = True  # Apple .AAE edit instructions and .xmp captions/albums
    layout: str = "album"  # album, month or flat
    jpeg: bool = False  # also make a JPEG of each HEIC
    names: str = "{name}"  # what files are called, see wanted_name


@dataclass
class Job:
    title: str
    dest: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    state: str = "waiting"  # waiting, preparing, copying, reconnecting, done, cancelled, failed
    message: str = ""
    files_total: int = 0
    files_done: int = 0
    bytes_total: int = 0
    bytes_done: int = 0
    copied: int = 0
    already_there: int = 0
    verified: int = 0
    in_icloud: int = 0
    converted: int = 0
    clipboard: bool = False  # offer the files for pasting when done
    failures: list[dict] = field(default_factory=list)
    started: float = field(default_factory=time.time)
    ended: float | None = None
    stop: bool = False
    lost: bool = False  # the phone went away
    _paths: list[str] = field(default_factory=list)  # what to put on the clipboard
    _finished: set[str] = field(default_factory=set)  # photos copied completely
    _got: dict[tuple[str, str], str] = field(default_factory=dict)  # files done by this job, in case an item is repeated
    _parts: dict = field(default_factory=dict)  # files cut short by a lost connection
    _again: object = None  # brings the phone back after a lost connection
    _recent: deque = field(default_factory=lambda: deque(maxlen=60))

    @property
    def active(self) -> bool:
        return self.state in ("waiting", "preparing", "copying", "reconnecting")

    def add_bytes(self, n: int) -> None:
        self.bytes_done += n
        self._recent.append((time.monotonic(), n))

    @property
    def speed(self) -> float:
        if not self.active or len(self._recent) < 2:
            return 0.0
        now = time.monotonic()
        recent = [(t, n) for t, n in self._recent if now - t < 5]
        return max(0.0, sum(n for _, n in recent) / max(now - recent[0][0], 0.25)) if recent else 0.0

    def finish(self, state: str, message: str = "") -> None:
        self.state, self.message, self.ended = state, message, time.time()

    def public(self) -> dict:
        return {k: v for k, v in vars(self).items() if not k.startswith("_") and k != "failures"} | {
            "speed": self.speed, "active": self.active,
            "failed": len(self.failures), "failures": self.failures[:50],
        }


def disk_full(e: BaseException) -> bool:
    return isinstance(e, OSError) and e.errno == 28 and not hasattr(e, "status")  # `status` marks a phone error


def clean_name(name: str, limit: int = 100) -> str:
    """A name Windows accepts, changed as little as possible."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip().rstrip(". ")
    if name.split(".")[0].lower() in RESERVED:
        name = "_" + name
    if len(name) > limit:
        stem, dot, ext = name.rpartition(".")
        name = (stem[: limit - len(ext) - 1].rstrip(". ") + dot + ext) if dot and len(ext) <= 10 else name[:limit].rstrip(". ")
    return name or "_"


def local_time(asset: Asset) -> datetime:
    """The clock time where the photo was taken."""
    zone = timezone(timedelta(seconds=asset.tz_offset)) if asset.tz_offset is not None else timezone.utc
    return datetime.fromtimestamp(0, timezone.utc).astimezone(zone) + timedelta(seconds=asset.created)


def xmp(asset: Asset) -> str | None:
    """What iOS keeps in its database instead of in the file, in the format photo editors read."""
    parts = []
    when = local_time(asset).isoformat(timespec="seconds")
    if asset.title:
        parts.append(f'<dc:title><rdf:Alt><rdf:li xml:lang="x-default">{_xml(asset.title)}</rdf:li></rdf:Alt></dc:title>')
    if asset.caption:
        parts.append(
            f'<dc:description><rdf:Alt><rdf:li xml:lang="x-default">{_xml(asset.caption)}</rdf:li></rdf:Alt></dc:description>'
        )
    if asset.keywords:
        parts.append("<dc:subject><rdf:Bag>" + "".join(f"<rdf:li>{_xml(k)}</rdf:li>" for k in asset.keywords) + "</rdf:Bag></dc:subject>")
    if asset.albums:
        tags = "".join(f"<rdf:li>Albums|{_xml(a.replace(' / ', '|'))}</rdf:li>" for a in asset.albums)
        parts.append(f"<lr:hierarchicalSubject><rdf:Bag>{tags}</rdf:Bag></lr:hierarchicalSubject>")
    if asset.favorite:
        parts.append("<xmp:Rating>5</xmp:Rating>")
    if asset.latitude is not None:
        parts.append(f"<exif:GPSLatitude>{_degrees(asset.latitude, 'NS')}</exif:GPSLatitude>"
                     f"<exif:GPSLongitude>{_degrees(asset.longitude, 'EW')}</exif:GPSLongitude>")
    if not parts:
        return None
    parts.append(f"<photoshop:DateCreated>{when}</photoshop:DateCreated>")
    body = "\n   ".join(parts)
    return f"""<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:xmp="http://ns.adobe.com/xap/1.0/"
    xmlns:lr="http://ns.adobe.com/lightroom/1.0/" xmlns:exif="http://ns.adobe.com/exif/1.0/"
    xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/">
   {body}
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>
"""


def _xml(text: str) -> str:
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text))


def _degrees(value: float, signs: str) -> str:
    whole, part = divmod(abs(value), 1)
    return f"{int(whole)},{part * 60:.6f}{signs[0] if value >= 0 else signs[1]}"


async def edited_files(phone: Phone, asset: Asset) -> list[str]:
    """The finished versions of a photo or video that was edited, or adjusted by the Camera, as full phone paths."""
    if not asset.adjusted:
        return []
    folder = f"/PhotoData/Mutations/{asset.directory}/{asset.stem}/Adjustments"
    try:
        names = await phone.media().listdir(folder)
    except OSError as e:
        if isinstance(e, LOST):
            raise
        return []
    return [f"{folder}/{n}" for n in sorted(names) if n.rsplit(".", 1)[0].lower() == "fullsizerender"]


def _kind(asset: Asset, name: str) -> str:
    ext = name.rsplit(".", 1)[-1].lower()
    if ext in ("aae", "xmp"):
        return "sidecar"
    if ext in ("mov", "mp4", "m4v") and not asset.video:
        return "live"
    return "original"


@dataclass
class _Source:
    path: str
    suffix: str  # what follows the shared base name, e.g. " (edited).HEIC"
    size: int = 0


async def _sources(phone: Phone, asset: Asset, opts: PhotoOptions) -> list[_Source]:
    """All files to copy for one photo, the original first."""
    out = [_Source(asset.path, "." + asset.filename.rpartition(".")[2] if "." in asset.filename else "")]
    for name in asset.companions:
        kind = _kind(asset, name)
        if (kind == "live" and not opts.live_video) or (kind == "sidecar" and not opts.sidecars):
            continue
        out.append(_Source(f"/{asset.directory}/{name}", "." + name.rpartition(".")[2]))
    if opts.edited:
        for path in await edited_files(phone, asset):
            if _kind(asset, path) == "live" and not opts.live_video:
                continue
            note = "edited" if asset.edited else "as shown"
            out.append(_Source(path, f" ({note})." + path.rpartition(".")[2]))
    for s in out:
        s.size = (await phone.media().stat(s.path))["st_size"]
    return out


def wanted_name(asset: Asset, album: tuple[str, ...] | None = None, pattern: str = "{name}") -> str:
    """The name a photo's files get on the PC, without the extension.

    The pattern may contain {name}, {date}, {time}, {year}, {month}, {day} and {album}. Dates are those of the place
    where the photo was taken. A name used twice gets a number, so no pattern can ever make photos replace each other.
    """
    original = asset.original_name.rsplit(".", 1)[0] if "." in asset.original_name else asset.original_name
    t = local_time(asset)
    values = {"name": original, "date": f"{t:%Y-%m-%d}", "time": f"{t:%H.%M.%S}", "year": f"{t:%Y}", "month": f"{t:%m}", "day": f"{t:%d}",
              "album": album[-1] if album else ""}
    name = re.sub(r"\{(\w+)\}", lambda m: values.get(m[1].lower(), m[0]), pattern)
    if album is None and "{album}" in pattern.lower():  # don't leave the separators around nothing
        name = re.sub(r"\s{2,}", " ", name).strip(" -_,")
    return clean_name(name if name.strip(" .") else original, 120)


class _Places:
    """Hands out target names. Never reuses a name for a different photo, never overwrites."""

    def __init__(self, pattern: str = "{name}"):
        self._pattern = pattern
        self._taken: dict[tuple[str, str], str] = {}
        self._given: dict[tuple[str, str], str] = {}
        self._first: dict[tuple[str, str], int] = {}  # where to begin counting; every number before is taken
        self._locks: dict[tuple[str, str], asyncio.Lock] = defaultdict(asyncio.Lock)

    async def base_for(self, phone: Phone, folder: str, asset: Asset, first: _Source, album: tuple[str, ...] | None = None) -> str:
        """The same answer again if the connection broke and the photo is tried once more."""
        key = (folder.lower(), asset.uuid)
        if key not in self._given:
            self._given[key] = await self._find(phone, folder, asset, first, album)
        return self._given[key]

    async def _find(self, phone: Phone, folder: str, asset: Asset, first: _Source, album: tuple[str, ...] | None) -> str:
        wanted = wanted_name(asset, album, self._pattern)
        name = lambda n: wanted if n == 1 else f"{wanted} ({n})"  # noqa: E731
        async with self._locks[folder.lower(), wanted.lower()]:  # same-named photos take turns
            first_free = self._first.get((folder.lower(), wanted.lower()), 1)
            while (folder.lower(), name(first_free).lower()) in self._taken:
                first_free += 1
            self._first[folder.lower(), wanted.lower()] = first_free
            for n in itertools.count(first_free):
                base = name(n)
                key = (folder.lower(), base.lower())
                if self._taken.get(key, asset.uuid) != asset.uuid:
                    continue
                target = os.path.join(folder, base + first.suffix)
                if os.path.exists(target):
                    if not await same_file(phone.checker(), first.path, first.size, target):
                        continue
                elif any(os.path.exists(os.path.join(folder, base + s)) for s in MEDIA_SUFFIXES):
                    continue  # some other photo's files already use this name
                if self._taken.setdefault(key, asset.uuid) == asset.uuid:
                    return base


async def _copy(phone: Phone, job: Job, lane: int, src: str, size: int, target: str, when: float, afc=None, checker=None,
                modified: float | None = None) -> str:
    """Copy one file unless an identical one is already there. Returns where it is."""
    key = (src, target.lower())
    if key not in job._got:  # else done before the connection broke
        job._got[key] = await _copy_once(phone, job, lane, src, size, target, when, afc, checker, modified)
    return job._got[key]


async def _copy_once(phone: Phone, job: Job, lane: int, src: str, size: int, target: str, when: float, afc, checker, modified) -> str:
    stem, ext = os.path.splitext(target)
    n = 1
    while True:
        name = target if n == 1 else f"{stem} {n}{ext}"
        if os.path.exists(name):
            if os.path.isfile(name) and await same_file(checker or phone.checker(), src, size, name):
                job.already_there += 1
                job.files_done += 1
                job.bytes_done += size
                return name
            n += 1
            continue
        try:
            async with nullcontext(afc) if afc else phone.reader(lane, size, lambda: job.stop) as source:
                if source is None:
                    raise Cancelled
                confirmed = await pull(source, checker or phone.checker(), src, size, name,
                                       when if modified is None else modified, when,
                                       job.add_bytes, lambda: job.stop, job._parts)
        except FileExistsError:  # something else took the name meanwhile; look at it again
            continue
        job.copied += 1
        job.files_done += 1
        job.verified += confirmed
        return name


def write_once(path: str, text: str, when: float) -> None:
    """Write a small file unless it exists. It appears complete or not at all."""
    if os.path.exists(path):
        return
    part = f"{path}.{uuid.uuid4().hex[:8]}.part"
    try:
        with open(part, "x", encoding="utf-8") as f:
            f.write(text)
        set_times(part, when, when)
        os.rename(part, path)
    except FileExistsError:
        pass
    finally:
        if os.path.exists(part):
            os.remove(part)


def make_jpeg(source: str, when: float) -> bool:
    """Save a high-quality JPEG beside a HEIC, with its metadata and colours. Returns False if there is one."""
    target = os.path.splitext(source)[0] + ".jpg"
    if os.path.exists(target):
        return False
    part = f"{target}.{uuid.uuid4().hex[:8]}.part"
    try:
        with Image.open(source) as original:
            im = ImageOps.exif_transpose(original)
            extra = {k: im.info[k] for k in ("exif", "icc_profile") if im.info.get(k)}
            (im if im.mode == "RGB" else im.convert("RGB")).save(part, "JPEG", quality=95, subsampling=0, **extra)
        set_times(part, when, when)
        os.rename(part, target)
        return True
    except Exception as e:
        raise CopyError(f"The original was copied, but a JPEG could not be made: {e}") from e
    finally:
        if os.path.exists(part):
            os.remove(part)


def _photo_folder(dest: str, asset: Asset, album: tuple[str, ...] | None, layout: str) -> str:
    if layout == "album" and album:
        return os.path.join(dest, *(clean_name(p) for p in album))
    if layout in ("album", "month"):
        t = local_time(asset)
        return os.path.join(dest, f"{t:%Y}", f"{t:%Y-%m}")
    return dest


async def _guard(job: Job, work) -> None:
    """Run a job's work and turn every way it can end into a clear final state."""
    try:
        await work
        if job.stop:
            raise Cancelled
        if job.files_done != job.files_total:  # never call it done unless it is
            raise CopyError(f"only {job.files_done} of {job.files_total} files arrived. Start the same copy again: "
                            "finished files are recognised and skipped.")
        job.finish("done")
    except Cancelled:
        job.finish("cancelled", "Stopped. Files already copied are complete and were kept.")
    except LOST:
        job.lost = True
        job.finish("failed", "The iPhone was disconnected. Plug it back in and start the same copy again: "
                             "finished files are recognised and skipped.")
    except OSError as e:
        job.finish("failed", "The disk is full." if disk_full(e) else f"Copying stopped: {e}")
    except Exception as e:
        job.finish("failed", f"Copying stopped: {e}")
    finally:
        while job._parts:
            discard(job._parts.popitem()[1], job.add_bytes)


async def _keep_going(job: Job, phone: Phone, step) -> None:
    """Run `step(phone)`. If the connection breaks, get the phone back and run it again: it carries on where it was."""
    fruitless = 0
    while True:
        before = job.files_done, job.bytes_done
        try:
            return await step(phone)
        except LOST as e:
            log.warning("connection lost while %s, %s of %s files done: %r", job.state, job.files_done, job.files_total, e)
            fruitless = 1 if (job.files_done, job.bytes_done) > before else fruitless + 1
            if not job._again or fruitless > RETRIES:
                raise
            was, coming = job.state, asyncio.ensure_future(job._again(phone, lambda: job.stop))
            try:
                begun = time.monotonic()
                while not job.stop and not (await asyncio.wait([coming], timeout=0.2))[0]:
                    if time.monotonic() > begun + BRIEF:
                        job.state = "reconnecting"
                if not job.stop:
                    phone = coming.result()
            finally:
                coming.cancel()
            if job.stop:
                raise Cancelled from e
            if not phone:
                raise
            log.warning("connected again, the copy continues")
            job.state = was


async def _lanes(job: Job, queue: deque, handle) -> None:
    """Work through `queue` on several lanes. After a lost connection, whatever wasn't finished is back in it."""
    broken = False

    async def worker(lane: int):
        nonlocal broken
        while queue and not job.stop and not broken:
            item = queue.popleft()
            try:
                await handle(lane, item)
            except LOST:
                queue.appendleft(item)
                broken = True
                raise

    tasks = [asyncio.create_task(worker(n)) for n in range(PARALLEL)]
    try:
        await asyncio.gather(*tasks)
    except LOST:
        for end in await asyncio.gather(*tasks, return_exceptions=True):
            if isinstance(end, BaseException) and not isinstance(end, LOST):  # such as a full disk
                raise end
        raise
    except BaseException:
        job.stop = True
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


def _check_space(job: Job, expected: list[tuple[str, int]]) -> None:
    """Refuse a copy that can't fit. Files that seem to be there from an earlier run don't count."""
    needed, free = 0, shutil.disk_usage(job.dest).free
    for path, size in expected:
        try:
            needed += 0 if os.path.getsize(path) == size else size
        except OSError:
            needed += size
    if needed > free:
        raise CopyError(f"not enough space. This needs {needed / 1e9:.1f} GB and the drive has {free / 1e9:.1f} GB free.")


async def copy_photos(phone: Phone, library: Library, job: Job, groups: list[tuple[tuple[str, ...] | None, list[str]]],
                      opts: PhotoOptions) -> None:
    """Copy photos. `groups` pairs an album path (or None) with the photos to take from it."""

    async def work():
        job.state = "preparing"
        chosen = {}  # a photo in several albums is copied once per folder it goes to
        for album, ids in groups:
            for i in ids:
                if asset := library.assets.get(i):
                    for a in (asset, *asset.burst_frames):
                        folder = _photo_folder(job.dest, a, album, opts.layout)
                        chosen.setdefault((folder.lower(), a.uuid), (album, a))
        wanted = list(chosen.values())
        job.in_icloud = sum(not a.on_phone for _, a in wanted)
        wanted = [(album, a) for album, a in wanted if a.on_phone]
        os.makedirs(job.dest, exist_ok=True)

        plan = []
        unprepared = deque(wanted)

        async def prepare(phone, item):
            album, asset = item
            try:
                sources = await _sources(phone, asset, opts)
            except LOST:
                raise
            except OSError:
                job.failures.append({"name": asset.original_name, "reason": "It is no longer on the iPhone."})
                return
            plan.append((album, asset, sources))
            job.files_total += len(sources)
            job.bytes_total += sum(s.size for s in sources)

        await _keep_going(job, phone, lambda phone: _lanes(job, unprepared, lambda _, item: prepare(phone, item)))
        if job.stop:
            raise Cancelled
        plan.sort(key=lambda p: p[1].created)
        expected = [(os.path.join(_photo_folder(job.dest, asset, album, opts.layout), wanted_name(asset, album, opts.names) + s.suffix), s.size)
                    for album, asset, sources in plan for s in sources]
        await asyncio.to_thread(_check_space, job, expected)
        job.state = "copying"
        places, uncopied = _Places(opts.names), deque(plan)

        async def copy(phone, lane, item):
            album, asset, sources = item
            folder = _photo_folder(job.dest, asset, album, opts.layout)
            done = 0
            try:
                os.makedirs(folder, exist_ok=True)
                base = await places.base_for(phone, folder, asset, sources[0], album)
                for s in sources:
                    target = await _copy(phone, job, lane, s.path, s.size, os.path.join(folder, base + s.suffix), asset.created)
                    done += 1
                    job._paths.append(target)
                    if opts.jpeg and target.lower().endswith((".heic", ".heif")):
                        job.converted += await asyncio.to_thread(make_jpeg, target, asset.created)
                if opts.sidecars and (text := xmp(asset)):
                    # An existing one is left alone: an editor may have added its own settings to it.
                    write_once(os.path.join(folder, base + ".xmp"), text, asset.created)
                job._finished.add(asset.uuid)
            except (Cancelled, *LOST):
                raise
            except (OSError, CopyError) as e:
                if disk_full(e):
                    raise
                job.failures.append({"name": asset.original_name, "reason": str(e)})
                job.files_done += len(sources) - done

        await _keep_going(job, phone, lambda phone: _lanes(job, uncopied, lambda lane, item: copy(phone, lane, item)))

    await _guard(job, work())


async def copy_files(phone: Phone, job: Job, place: Place, paths: list[str]) -> None:
    """Copy files and whole folders from an app, or from the phone's media area, to the PC."""

    plan, dated_folders, uncopied = [], {}, None

    async def step(phone: Phone) -> None:
        nonlocal uncopied
        async with place.open(phone) as afc:
            if place.writable:
                await phone.freshen()

            async def walk(path: str, relative: str, depth=0):
                if job.stop:
                    raise Cancelled
                try:
                    info = await afc.stat(path)
                    folder = info["st_ifmt"] == "S_IFDIR"
                    names = await afc.listdir(path) if folder else []
                except LOST:
                    raise
                except OSError as e:
                    job.failures.append({"name": relative, "reason": str(e)})
                    return
                if folder:
                    if depth > 40:
                        job.failures.append({"name": relative, "reason": "The folders are nested too deeply."})
                        return
                    local = os.path.join(job.dest, relative)
                    made = not os.path.isdir(local)
                    os.makedirs(local, exist_ok=True)
                    if made or abs(os.path.getmtime(local) - dates(info)[1]) < 2:  # or by an earlier, stopped copy
                        dated_folders.setdefault(local, dates(info))
                    for name in names:
                        await walk(f"{path}/{name}", os.path.join(relative, clean_name(name, 150)), depth + 1)
                elif info["st_ifmt"] == "S_IFREG":
                    plan.append((path, relative, info["st_size"], *dates(info)))
                    job.files_total += 1
                    job.bytes_total += info["st_size"]

            if uncopied is None:
                plan.clear()
                job.failures.clear()
                job.files_total = job.bytes_total = 0
                for path in paths:
                    top = clean_name(path.rsplit("/", 1)[-1], 150)
                    await walk(place.full(path), top)
                    if os.path.isdir(os.path.join(job.dest, top)):
                        job._paths.append(os.path.join(job.dest, top))
                await asyncio.to_thread(_check_space, job, [(os.path.join(job.dest, rel), size) for _, rel, size, *_ in plan])
                uncopied = deque(plan)
            job.state = "copying"
            own = afc if place.writable else None  # the media area has its own fast connections

            async def copy(lane, item):
                path, relative, size, created, modified = item
                try:
                    target = await _copy(phone, job, lane, path, size, os.path.join(job.dest, relative), created, own, own, modified)
                    if os.path.dirname(relative) == "":
                        job._paths.append(target)
                except (Cancelled, *LOST):
                    raise
                except (OSError, CopyError) as e:
                    if disk_full(e):
                        raise
                    job.failures.append({"name": relative, "reason": str(e)})
                    job.files_done += 1

            await _lanes(job, uncopied, copy)

    async def work():
        job.state = "preparing"
        os.makedirs(job.dest, exist_ok=True)
        try:
            await _keep_going(job, phone, step)
        finally:
            for local, (created, modified) in reversed(dated_folders.items()):  # last: filling a folder changes its date
                set_times(local, created, modified)

    await _guard(job, work())

