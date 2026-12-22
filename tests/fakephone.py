"""A simulated iPhone: the same file layout and database shape as iOS 27, in a local folder.

Used by the tests and by `python -m plugdrop --demo`. It can also misbehave on purpose.
"""

from __future__ import annotations

import asyncio
import colorsys
import hashlib
import io
import itertools
import os
import random
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import pillow_heif
from PIL import Image, ImageDraw, ImageFilter
from pymobiledevice3.exceptions import AfcException, AfcFileNotFoundError, ConnectionTerminatedError

from plugdrop.copying import set_times
from plugdrop.device import Phone, PhoneProblem

pillow_heif.register_heif_opener()
APPLE_EPOCH = 978307200


class Faults:
    def __init__(self):
        self.disconnected = False
        self.disconnect_after: int | None = None  # bytes
        self.corrupt_reads = 0  # how many reads to damage
        self.no_hash = False
        self.slow = 0.0  # seconds per MB


class FakeAfc:
    def __init__(self, root: Path, faults: Faults, writable: bool):
        self.root, self.faults, self.writable = Path(root), faults, writable
        self._open: dict[int, object] = {}
        self._ids = itertools.count(1)

    def _path(self, path: str, must_exist=True) -> Path:
        if self.faults.disconnected:
            raise ConnectionTerminatedError()
        real = self.root / path.strip("/")
        if must_exist and not real.exists():
            raise AfcFileNotFoundError(f"No such file on the device: {path}", 8, path)
        return real

    async def _turn(self):
        await asyncio.sleep(0)
        if self.faults.disconnected:
            raise ConnectionTerminatedError()

    async def listdir(self, path):
        await self._turn()
        return os.listdir(self._path(path))

    async def stat(self, path):
        await self._turn()
        real = self._path(path)
        s = real.stat()
        return {"st_size": s.st_size, "st_ifmt": "S_IFDIR" if real.is_dir() else "S_IFREG",
                "st_mtime": datetime.fromtimestamp(s.st_mtime),
                "st_birthtime": datetime.fromtimestamp(getattr(s, "st_birthtime", s.st_ctime))}

    async def fopen(self, path, mode="r"):
        await self._turn()
        if "w" in mode and not self.writable:
            raise AssertionError(f"the program tried to write to the photo library: {path}")
        real = self._path(path, must_exist="w" not in mode)
        handle = next(self._ids)
        self._open[handle] = open(real, "wb" if "w" in mode else "rb")
        return handle

    async def fclose(self, handle):
        self._open.pop(handle).close()
        await self._turn()

    async def pread(self, handle, size, offset):
        await self._turn()
        if self.faults.slow:
            await asyncio.sleep(self.faults.slow * size / 1e6)
        f = self._open[handle]
        f.seek(offset)
        data = f.read(size)
        if self.faults.disconnect_after is not None:
            self.faults.disconnect_after -= len(data)
            if self.faults.disconnect_after <= 0:
                self.faults.disconnected = True
                raise ConnectionTerminatedError()
        if self.faults.corrupt_reads and data:
            self.faults.corrupt_reads -= 1
            data = bytes([data[0] ^ 0xFF]) + data[1:]
        return data

    async def fwrite(self, handle, data):
        await self._turn()
        if self.faults.corrupt_reads:
            self.faults.corrupt_reads -= 1
            data = bytes([data[0] ^ 0xFF]) + data[1:]
        self._open[handle].write(data)

    async def get_file_contents(self, path):
        await self._turn()
        return self._path(path).read_bytes()

    async def get_file_hash(self, path):
        await self._turn()
        if self.faults.no_hash:
            raise AfcException("not supported", 19, path)
        return hashlib.sha1(self._path(path).read_bytes()).digest()

    async def makedirs(self, path):
        assert self.writable
        self._path(path, False).mkdir(parents=True, exist_ok=True)

    async def rename(self, a, b):
        assert self.writable
        await self._turn()
        self._path(a).replace(self._path(b, False))  # like the phone, this would overwrite

    async def set_file_time(self, path, when):
        assert self.writable
        await self._turn()
        real, when = self._path(path), when.timestamp()
        s = real.stat()
        set_times(str(real), min(when, getattr(s, "st_birthtime", s.st_ctime)), when)  # as iOS does

    async def rm_single(self, path, force=False):
        assert self.writable
        self._path(path).unlink()
        return True

    @property
    def open_handles(self) -> int:
        return len(self._open)


class FakePhone(Phone):
    udid, name, model, product, ios = "FAKE", "Demo iPhone", "iPhone 18 Pro", "iPhone19,2", "27.2.1"

    def __init__(self, root: Path):
        self.root = Path(root)
        self.faults = Faults()
        self._media = FakeAfc(self.root / "media", self.faults, writable=False)
        self._apps = {"org.videolan.vlc-ios": "VLC", "com.example.notes": "Sketchbook", "com.example.empty": "Paper"}
        self.app_connections: list[FakeAfc] = []

    _shared: "FakePhone | None" = None

    @classmethod
    async def demo(cls) -> "FakePhone":
        if cls._shared is None:
            root = Path(tempfile.gettempdir()) / "plugdrop-demo"
            if not (root / "ready").exists():
                shutil.rmtree(root, ignore_errors=True)
                await asyncio.to_thread(build_demo, root)
                (root / "ready").touch()
            cls._shared = cls(root)
        if cls._shared.faults.disconnected or (cls._shared.root / "unplugged").exists():  # interface tests make that file
            raise PhoneProblem("no_phone")
        return cls._shared

    def media(self):
        return self._media

    bulk = lambda self, n: self._media  # noqa: E731
    checker = media

    @asynccontextmanager
    async def app_files(self, bundle_id):
        if self.faults.disconnected:
            raise ConnectionTerminatedError()
        afc = FakeAfc(self.root / "apps" / bundle_id, self.faults, writable=True)
        self.app_connections.append(afc)
        yield afc

    async def apps(self):
        return sorted(({"id": k, "name": v, "in_files": True, "items": len(os.listdir(self.root / "apps" / k / "Documents"))}
                       for k, v in self._apps.items()), key=lambda a: a["name"])

    async def app_icon(self, bundle_id):
        if bundle_id not in self._apps:
            return None
        im = Image.new("RGB", (120, 120), "#ff8800" if "vlc" in bundle_id else "#5856d6")
        ImageDraw.Draw(im).ellipse([34, 34, 86, 86], fill="white")
        out = io.BytesIO()
        im.save(out, "PNG")
        return out.getvalue()

    async def storage(self):
        return {"total": 502_168_715_264, "free": 270_417_293_312}

    async def usage(self):
        return {"photos": 104_354_265_152, "apps": [
            {"id": "org.videolan.vlc-ios", "name": "VLC", "app": 210_000_000, "data": 4_800_000_000},
            {"id": "com.example.notes", "name": "Sketchbook", "app": 480_000_000, "data": 1_150_000_000},
            {"id": "com.example.game", "name": "Mountain Racer", "app": 9_700_000_000, "data": 620_000_000},
            {"id": "com.example.tiny", "name": "Hidden helper", "app": 12_000, "data": 0}]}

    async def alive(self):
        return not self.faults.disconnected and not (self.root / "unplugged").exists()

    async def developer_mode(self):
        return not (self.root / "no-developer-mode").exists()

    async def offer_developer_mode(self):
        pass

    def screen_command(self):
        return ["--demo", "--screen", self.udid]

    async def close(self):
        pass


SCHEMA = """
create table ZASSET (Z_PK integer primary key, ZADJUSTMENTSSTATE int default 0, ZFAVORITE int default 0, ZHIDDEN int default 0,
  ZKIND int default 0, ZKINDSUBTYPE int default 0, ZPLAYBACKSTYLE int default 1, ZSAVEDASSETTYPE int default 3,
  ZTRASHEDSTATE int default 0, ZVISIBILITYSTATE int default 0, ZWIDTH int, ZHEIGHT int, ZADDITIONALATTRIBUTES int,
  ZDATECREATED real, ZDURATION real default 0, ZLATITUDE real default -180, ZLONGITUDE real default -180,
  ZAVALANCHEUUID text, ZDIRECTORY text, ZFILENAME text, ZUUID text);
create table ZADDITIONALASSETATTRIBUTES (Z_PK integer primary key, ZCAMERACAPTUREDEVICE int default 0, ZORIGINALFILESIZE int,
  ZTIMEZONEOFFSET int, ZASSETDESCRIPTION int, ZORIGINALFILENAME text, ZTITLE text, ZEDITORBUNDLEID text);
create table ZASSETDESCRIPTION (Z_PK integer primary key, ZLONGDESCRIPTION text);
create table ZGENERICALBUM (Z_PK integer primary key, ZKIND int, ZTRASHEDSTATE int default 0, ZCUSTOMSORTKEY int default 1,
  ZCUSTOMSORTASCENDING int default 1, ZCUSTOMKEYASSET int, ZPARENTFOLDER int, Z_FOK_PARENTFOLDER int, ZTITLE text, ZUUID text);
create table Z_34ASSETS (Z_34ALBUMS int, Z_3ASSETS int, Z_FOK_3ASSETS int);
create table Z_33ALBUMLISTS (Z_33ALBUMS int, Z_2ALBUMLISTS int, Z_FOK_33ALBUMS int);
create table ZKEYWORD (Z_PK integer primary key, ZTITLE text);
create table Z_1KEYWORDS (Z_1ASSETATTRIBUTES int, Z_53KEYWORDS int);
insert into ZGENERICALBUM (Z_PK, ZKIND, ZTITLE) values (1, 3999, null), (2, 3571, 'progress-sync');
"""


class Builder:
    """Puts photos and albums on a simulated phone."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.media = self.root / "media"
        for folder in ("DCIM/100APPLE", "PhotoData/Thumbnails/V2", "PhotoData/Mutations", "Downloads"):
            (self.media / folder).mkdir(parents=True, exist_ok=True)
        for app in ("org.videolan.vlc-ios", "com.example.notes", "com.example.empty"):
            (self.root / "apps" / app / "Documents").mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.media / "PhotoData/Photos.sqlite")
        self.db.executescript(SCHEMA)
        self._n = itertools.count(1)
        self._position = itertools.count(1)

    def photo(self, name: str, data: bytes, created=1_750_000_000.0, original=None, directory="DCIM/100APPLE", thumb=None,
              on_phone=True, companions=(), edited: dict | None = None, caption=None, title=None, keywords=(), tz=19800,
              selfie=False, editor="com.apple.mobileslideshow", **columns) -> int:
        pk = next(self._n)
        folder = self.media / directory
        folder.mkdir(parents=True, exist_ok=True)
        if on_phone:
            (folder / name).write_bytes(data)
        for other, content in companions:
            (folder / other).write_bytes(content)
        if edited:
            where = self.media / "PhotoData/Mutations" / directory / name.rsplit(".", 1)[0] / "Adjustments"
            where.mkdir(parents=True)
            for other, content in edited.items():
                (where / other).write_bytes(content)
            columns.setdefault("ZADJUSTMENTSSTATE", 2)
        if thumb:
            where = self.media / "PhotoData/Thumbnails/V2" / directory / name
            where.mkdir(parents=True)
            (where / "5005.JPG").write_bytes(thumb)
        if caption:
            self.db.execute("insert into ZASSETDESCRIPTION values (?, ?)", (pk, caption))
        self.db.execute(
            "insert into ZADDITIONALASSETATTRIBUTES values (?,?,?,?,?,?,?,?)",
            (pk, int(selfie), len(data), tz, pk if caption else None, original or name, title, editor if edited else None))
        for word in keywords:
            row = self.db.execute("select Z_PK from ZKEYWORD where ZTITLE=?", (word,)).fetchone()
            word_pk = row[0] if row else self.db.execute("insert into ZKEYWORD (ZTITLE) values (?)", (word,)).lastrowid
            self.db.execute("insert into Z_1KEYWORDS values (?, ?)", (pk, word_pk))
        columns = {"ZWIDTH": 4032, "ZHEIGHT": 3024} | columns | {
            "Z_PK": pk, "ZADDITIONALATTRIBUTES": pk, "ZDATECREATED": created - APPLE_EPOCH, "ZDIRECTORY": directory,
            "ZFILENAME": name, "ZUUID": str(uuid.uuid4()).upper()}
        self.db.execute(f"insert into ZASSET ({','.join(columns)}) values ({','.join('?' * len(columns))})", [*columns.values()])
        return pk

    def album(self, title: str, photos=(), kind=2, parent=1, **columns) -> int:
        columns = {"ZKIND": kind, "ZTITLE": title, "ZPARENTFOLDER": parent, "Z_FOK_PARENTFOLDER": next(self._position) * 1024,
                   "ZUUID": str(uuid.uuid4()).upper()} | columns
        pk = self.db.execute(f"insert into ZGENERICALBUM ({','.join(columns)}) values ({','.join('?' * len(columns))})",
                             [*columns.values()]).lastrowid
        self.db.executemany("insert into Z_34ASSETS values (?,?,?)", [(pk, p, n * 1024) for n, p in enumerate(photos)])
        return pk

    def finish(self) -> FakePhone:
        self.db.commit()
        self.db.close()
        return FakePhone(self.root)


# -- demo content -------------------------------------------------------------


def scene(rng: random.Random, width: int, height: int, hue: float) -> Image.Image:
    """A soft landscape, different every time."""
    def colour(h, s, v):
        return tuple(int(c * 255) for c in colorsys.hsv_to_rgb(h % 1, s, v))

    im = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(im)
    top, low = colour(hue, 0.5, 0.75), colour(hue + 0.08, 0.22, 0.97)
    for y in range(height):
        t = min(1, y / (height * 0.7))
        draw.line([(0, y), (width, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, low)))
    r = height * rng.uniform(0.05, 0.1)
    x, y = width * rng.uniform(0.15, 0.85), height * rng.uniform(0.15, 0.45)
    draw.ellipse([x - r, y - r, x + r, y + r], fill=colour(hue + 0.1, 0.1, 1))
    for layer in range(4):
        base, points = height * (0.5 + layer * 0.12), [(0, height)]
        level = base
        for step in range(13):
            level = base + (level - base) * 0.5 + rng.uniform(-1, 1) * height * 0.09
            points.append((width * step / 12, level))
        draw.polygon([*points, (width, height)], fill=colour(hue + 0.02 * layer, 0.35 + layer * 0.12, 0.72 - layer * 0.15))
    return im.filter(ImageFilter.GaussianBlur(width / 900))


def encode(im: Image.Image, kind: str, created: float) -> bytes:
    exif = Image.Exif()
    stamp = datetime.fromtimestamp(created).strftime("%Y:%m:%d %H:%M:%S")
    exif[271], exif[272], exif[306] = "Apple", "iPhone 18 Pro", stamp
    shot = exif.get_ifd(0x8769)
    shot[36867], shot[33434], shot[33437], shot[34855] = stamp, 1 / 240, 1.78, 80
    shot[41989], shot[42036] = 24, "iPhone 18 Pro back triple camera 6.765mm f/1.78"
    out = io.BytesIO()
    im.save(out, kind, quality=85, exif=exif)
    return out.getvalue()


def build_demo(root: Path, count: int = 260) -> FakePhone:
    rng = random.Random(7)
    b = Builder(root)
    start, pks = datetime(2025, 3, 2, 9).timestamp(), []
    for n in range(count):
        created = start + n * 86400 * 2.4 + rng.uniform(0, 30000)
        tall = rng.random() < 0.4
        size = (900, 1200) if tall else (1200, 900)
        im = scene(rng, *size, hue=n / count * 1.7 + rng.uniform(-0.05, 0.05))
        small = im.copy()
        small.thumbnail((480, 480))
        thumb = io.BytesIO()
        small.save(thumb, "JPEG", quality=82)
        kw = {"created": created, "thumb": thumb.getvalue(), "ZWIDTH": size[0], "ZHEIGHT": size[1]}
        stem = f"IMG_{4000 + n}"
        roll = rng.random()
        if n % 11 == 0:
            pks.append(b.photo(f"{stem}.MOV", os.urandom(3_000_000), ZKIND=1, ZPLAYBACKSTYLE=4, ZDURATION=rng.uniform(4, 190), **kw))
        elif roll < 0.15:
            pks.append(b.photo(f"{stem}.HEIC", encode(im, "HEIF", created), ZKINDSUBTYPE=2, ZPLAYBACKSTYLE=3,
                               companions=[(f"{stem}.MOV", os.urandom(800_000))], **kw))
        elif roll < 0.25:
            grey = encode(im.convert("L").convert("RGB"), "JPEG", created)
            pks.append(b.photo(f"{stem}.HEIC", encode(im, "HEIF", created), companions=[(f"{stem}.AAE", b"<plist/>")],
                               edited={"FullSizeRender.jpg": grey, "Adjustments.plist": b"<plist/>"}, **kw))
        elif roll < 0.33:
            pks.append(b.photo(f"{stem}.PNG", encode(im, "PNG", created), ZKINDSUBTYPE=10, **kw))
        else:
            located = {"ZLATITUDE": 17.385 + rng.uniform(-3, 3), "ZLONGITUDE": 78.4867 + rng.uniform(-3, 3)}
            pks.append(b.photo(f"{stem}.HEIC", encode(im, "HEIF", created), ZFAVORITE=int(rng.random() < 0.12),
                               caption="Last light over the ridge" if n % 17 == 0 else None, selfie=rng.random() < 0.06, **located, **kw))
    travel = b.album("Travel", kind=4000)
    b.album("Hill Station", pks[10:58], parent=travel)
    b.album("Coast Road", pks[60:95], parent=travel)
    for title, span in (("Family", slice(0, 200, 9)), ("Best of 2025", slice(5, 130, 6)), ("Edits for Instagram", slice(100, 170, 4)),
                        ("Screenshots to sort", slice(3, 250, 21)), ("Client shoot: studio / day 1", slice(180, 240))):
        b.album(title, pks[span])
    b.album("Empty album")
    docs = root / "apps"
    vlc = docs / "org.videolan.vlc-ios/Documents"
    (vlc / "Trip clips").mkdir()
    (vlc / "Trip clips/drone-over-lake.mp4").write_bytes(os.urandom(2_500_000))
    (vlc / "holiday-cut-v3.mov").write_bytes(os.urandom(6_000_000))
    (docs / "com.example.notes/Documents/Storyboard.pdf").write_bytes(os.urandom(400_000))
    return b.finish()
