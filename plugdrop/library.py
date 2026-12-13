"""Reads the iPhone's photo database and turns it into albums and items.

The database is copied to the PC, read, and deleted again. Column and table names move
between iOS versions, so they are looked up rather than assumed.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sqlite3
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass, field

from pymobiledevice3.exceptions import AfcException, AfcFileNotFoundError

from .copying import CopyError, download
from .fastlane import Part

log = logging.getLogger("plugdrop.library")
DB = "/PhotoData/Photos.sqlite"
APPLE_EPOCH = 978307200  # 2001-01-01 in Unix time
MADE_WHILE_SHOOTING = 3  # ZADJUSTMENTSSTATE: crop for the chosen frame, portrait blur, slow motion. 2 is a real edit.
EARLIEST, LATEST = -11_000_000_000, 7_000_000_000  # years 1621 to 2191; broken dates can be anything

KIND_ALBUM, KIND_SHARED, KIND_FOLDER, KIND_ROOT = 2, 1505, 4000, 3999


class LibraryError(Exception):
    pass


@dataclass(slots=True)
class Asset:
    uuid: str
    directory: str  # e.g. DCIM/105APPLE
    filename: str  # name on the phone
    original_name: str  # name it was captured or imported with
    created: float  # Unix time
    tz_offset: int | None
    video: bool
    subtype: int
    live: bool
    duration: float
    width: int
    height: int
    favorite: bool
    adjusted: bool  # iOS keeps a finished version beside the original
    edited: bool  # ...because someone edited it, not because the Camera cropped or blurred it while shooting
    selfie: bool
    latitude: float | None
    longitude: float | None
    title: str | None
    caption: str | None
    size: int
    burst: str | None
    keywords: list[str] = field(default_factory=list)
    albums: list[str] = field(default_factory=list)
    on_phone: bool = True
    companions: list[str] = field(default_factory=list)  # other files of the same shot
    burst_frames: list["Asset"] = field(default_factory=list)

    @property
    def path(self) -> str:
        return f"/{self.directory}/{self.filename}"

    @property
    def stem(self) -> str:
        return self.filename.rsplit(".", 1)[0]

    @property
    def ext(self) -> str:
        return self.filename.rsplit(".", 1)[-1].lower() if "." in self.filename else ""

    @property
    def raw(self) -> bool:
        return self.ext == "dng" or any(c.lower().endswith(".dng") for c in self.companions)


@dataclass(slots=True)
class Album:
    id: str
    title: str
    folder: tuple[str, ...]
    shared: bool
    items: list[str]
    cover: str | None


@dataclass
class Library:
    assets: dict[str, Asset]  # newest last, as on the phone
    albums: list[Album]
    hidden: int
    read_speed: float  # bytes per second while copying the database, or 0 if that was too quick to tell


class _Db:
    def __init__(self, path: str):
        self.con = sqlite3.connect(path)
        self.con.row_factory = sqlite3.Row
        self.tables = {r[0] for r in self.con.execute("select name from sqlite_master where type='table'")}
        self._columns: dict[str, set[str]] = {}

    def columns(self, table: str) -> set[str]:
        if table not in self._columns:
            self._columns[table] = {r[1] for r in self.con.execute(f'pragma table_info("{table}")')}
        return self._columns[table]

    def col(self, alias: str, table: str, *names: str, default: str = "NULL") -> str:
        """First of `names` that exists in `table`, or a constant if this iOS has none of them."""
        for name in names:
            if name in self.columns(table):
                return f"{alias}.{name}"
        return default


def parse(path: str) -> tuple[dict[str, Asset], list[Album], int]:
    """Read a local copy of Photos.sqlite. No phone needed."""
    db = _Db(path)
    try:
        return _parse(db)
    except sqlite3.Error as e:
        raise LibraryError(f"The photo database could not be read: {e}") from e
    finally:
        db.con.close()


def _parse(db: _Db) -> tuple[dict[str, Asset], list[Album], int]:
    table = next((t for t in ("ZASSET", "ZGENERICASSET") if t in db.tables), None)
    extra = "ZADDITIONALASSETATTRIBUTES"
    if not table or extra not in db.tables or "ZGENERICALBUM" not in db.tables:
        raise LibraryError("This iOS version stores photos in a layout this program doesn't know.")

    a = lambda *n, **k: db.col("a", table, *n, **k)  # noqa: E731
    d = lambda *n, **k: db.col("d", extra, *n, **k)  # noqa: E731
    has_captions = {"ZASSETDESCRIPTION"} <= db.tables and "ZASSETDESCRIPTION" in db.columns(extra)
    edited = a("ZADJUSTMENTSSTATE", "ZHASADJUSTMENTS", default="0")
    editor = d("ZEDITORBUNDLEID")
    camera = d("ZCAMERACAPTUREDEVICE", default="NULL")
    if camera == "NULL":
        camera = a("ZCAMERACAPTUREDEVICE", "ZDERIVEDCAMERACAPTUREDEVICE", default="0")
    rows = db.con.execute(f"""
        select a.Z_PK pk, {a("ZUUID")} uuid, a.ZDIRECTORY directory, a.ZFILENAME filename,
               a.ZDATECREATED created, {a("ZKIND", default="0")} kind, {a("ZKINDSUBTYPE", default="0")} subtype,
               {a("ZPLAYBACKSTYLE", default="0")} playback, {a("ZDURATION", default="0")} duration,
               {a("ZWIDTH", default="0")} width, {a("ZHEIGHT", default="0")} height,
               {a("ZFAVORITE", default="0")} favorite, {a("ZHIDDEN", default="0")} hidden,
               {a("ZVISIBILITYSTATE", default="0")} visibility, {a("ZSAVEDASSETTYPE", default="0")} saved,
               {a("ZAVALANCHEUUID")} burst, {edited} adjusted, {editor} editor, {camera} camera,
               {a("ZLATITUDE")} lat, {a("ZLONGITUDE")} lon,
               d.Z_PK attr, {d("ZORIGINALFILENAME")} original_name, {d("ZORIGINALFILESIZE", default="0")} size,
               {d("ZTIMEZONEOFFSET")} tz, {d("ZTITLE")} title,
               {"c.ZLONGDESCRIPTION" if has_captions else "NULL"} caption
        from {table} a
        left join {extra} d on d.Z_PK = a.ZADDITIONALATTRIBUTES
        {"left join ZASSETDESCRIPTION c on c.Z_PK = d.ZASSETDESCRIPTION" if has_captions else ""}
        where a.ZTRASHEDSTATE = 0 and a.ZDIRECTORY is not null and a.ZFILENAME is not null
        order by a.ZDATECREATED, a.Z_PK""").fetchall()

    assets: dict[str, Asset] = {}
    by_pk: dict[int, Asset] = {}
    by_attr: dict[int, Asset] = {}
    frames: dict[str, list[Asset]] = defaultdict(list)
    hidden = 0
    for r in rows:
        if r["saved"] == 12:  # "Shared with You" items live in Messages, not in the library
            continue
        if r["hidden"]:
            hidden += 1
            continue
        located = r["lat"] is not None and r["lon"] is not None and r["lat"] >= -90
        asset = Asset(
            uuid=r["uuid"] or f"pk{r['pk']}",
            directory=r["directory"].strip("/"),
            filename=r["filename"],
            original_name=r["original_name"] or r["filename"],
            created=min(max((r["created"] or 0) + APPLE_EPOCH, EARLIEST), LATEST),
            tz_offset=r["tz"],
            video=r["kind"] == 1,
            subtype=r["subtype"] or 0,
            live=r["kind"] == 0 and (r["playback"] == 3 or r["subtype"] == 2),
            duration=r["duration"] or 0,
            width=r["width"] or 0,
            height=r["height"] or 0,
            favorite=bool(r["favorite"]),
            adjusted=bool(r["adjusted"]),
            edited=bool(r["adjusted"]) and not (r["adjusted"] == MADE_WHILE_SHOOTING and r["editor"] in ("com.apple.camera", "", None)),
            selfie=r["camera"] == 1,
            latitude=r["lat"] if located else None,
            longitude=r["lon"] if located else None,
            title=r["title"],
            caption=r["caption"],
            size=r["size"] or 0,
            burst=r["burst"],
        )
        if r["attr"] is not None:
            by_attr[r["attr"]] = asset
        if r["visibility"]:  # the frames of a burst that the phone tucks behind its main photo
            if asset.burst:
                frames[asset.burst].append(asset)
            continue
        assets[asset.uuid] = asset
        by_pk[r["pk"]] = asset
    for asset in assets.values():
        if asset.burst:
            asset.burst_frames = frames.pop(asset.burst, [])

    _read_keywords(db, by_attr)
    albums = _read_albums(db, by_pk)
    for album in albums:
        for uuid in album.items:
            assets[uuid].albums.append(" / ".join((*album.folder, album.title)))
    return assets, albums, hidden


def _read_keywords(db: _Db, by_attr: dict[int, Asset]) -> None:
    if "ZKEYWORD" not in db.tables:
        return
    for table in db.tables:
        if not re.fullmatch(r"Z_\d+KEYWORDS", table):
            continue
        attr = next((c for c in db.columns(table) if c.endswith("ASSETATTRIBUTES")), None)
        word = next((c for c in db.columns(table) if re.fullmatch(r"Z_\d+KEYWORDS", c)), None)
        if attr and word:
            for pk, title in db.con.execute(
                f"select j.{attr}, k.ZTITLE from {table} j join ZKEYWORD k on k.Z_PK = j.{word} order by k.ZTITLE"
            ):
                if pk in by_attr and title:
                    by_attr[pk].keywords.append(title)


def _album_join(db: _Db) -> tuple[str, str, str, str] | None:
    """The album-to-photo table is named Z_<n>ASSETS, where n changes with every iOS release."""
    for table in sorted(db.tables):
        m = re.fullmatch(r"Z_(\d+)ASSETS", table)
        if not m:
            continue
        cols = db.columns(table)
        album = f"Z_{m[1]}ALBUMS"
        asset = next((c for c in cols if re.fullmatch(r"Z_\d+ASSETS", c)), None)
        order = next((c for c in cols if re.fullmatch(r"Z_FOK_\d+ASSETS", c)), None)
        if album in cols and asset:
            return table, album, asset, order or "rowid"
    return None


def _read_albums(db: _Db, by_pk: dict[int, Asset]) -> list[Album]:
    table = "ZGENERICALBUM"
    g = lambda *n, **k: db.col("g", table, *n, **k)  # noqa: E731
    rows = {
        r["pk"]: r
        for r in db.con.execute(f"""
            select g.Z_PK pk, g.ZKIND kind, g.ZTITLE title, {g("ZUUID")} uuid, {g("ZPARENTFOLDER")} parent,
                   {g("Z_FOK_PARENTFOLDER", default="0")} position, {g("ZCUSTOMSORTKEY", default="0")} sort_key,
                   {g("ZCUSTOMSORTASCENDING", default="1")} ascending, {g("ZCUSTOMKEYASSET")} cover
            from {table} g
            where {g("ZTRASHEDSTATE", default="0")} = 0
              and g.ZKIND in ({KIND_ALBUM}, {KIND_SHARED}, {KIND_FOLDER}, {KIND_ROOT})""")
    }
    members: dict[int, list[Asset]] = defaultdict(list)
    if join := _album_join(db):
        name, album_col, asset_col, order = join
        for album, asset in db.con.execute(
            f"select {album_col}, {asset_col} from {name} order by {album_col}, {order}"
        ):
            if asset in by_pk:  # leaves out deleted and hidden items
                members[album].append(by_pk[asset])

    def place(row) -> tuple[tuple[str, ...], tuple[int, ...]]:
        names, order, seen = [], [row["position"] or 0], set()
        parent = rows.get(row["parent"])
        while parent and parent["kind"] == KIND_FOLDER and parent["pk"] not in seen:
            seen.add(parent["pk"])
            names.insert(0, parent["title"] or "Folder")
            order.insert(0, parent["position"] or 0)
            parent = rows.get(parent["parent"])
        return tuple(names), tuple(order)

    found = []
    for pk, r in rows.items():
        if r["kind"] not in (KIND_ALBUM, KIND_SHARED):
            continue
        items = members.get(pk, [])
        if r["sort_key"] == 1:
            items.sort(key=lambda x: x.created, reverse=not r["ascending"])
        elif r["sort_key"] == 5:
            items.sort(key=lambda x: (x.title or x.original_name).casefold(), reverse=not r["ascending"])
        folder, position = place(r)
        cover = by_pk.get(r["cover"]) or (items[0] if items else None)
        found.append((position, Album(
            id=r["uuid"] or f"pk{pk}",
            title=r["title"] or "Untitled Album",
            folder=folder,
            shared=r["kind"] == KIND_SHARED,
            items=[x.uuid for x in items],
            cover=cover.uuid if cover else None,
        )))
    return [album for _, album in sorted(found, key=lambda p: p[0])]


async def _fetch_database(phone, folder: str, progress) -> tuple[str, float]:
    """Copy the database and its journal as one consistent pair, even while the phone writes to it."""
    afc = phone.media()
    local = os.path.join(folder, "Photos.sqlite")

    async def stamp():
        out = []
        for suffix in ("", "-wal"):
            try:
                s = await afc.stat(DB + suffix)
                out.append((s["st_size"], s["st_mtime"]))
            except AfcFileNotFoundError:
                out.append(None)
        return out

    speed, total, done, start, skipped = 0.0, 1, 0, 0.0, 0

    def advance(n: int) -> None:
        nonlocal done, start, skipped
        if not start:  # the wait before the first piece says nothing about the cable
            start, skipped = time.perf_counter(), n
        done += n
        progress(done / total)

    for attempt in range(4):
        before = await stamp()
        if before[0] is None:
            raise LibraryError("The photo library wasn't found on this phone.")
        total, done, start, skipped = sum(s[0] for s in before if s) or 1, 0, 0.0, 0
        for suffix, info in zip(("", "-wal"), before):
            if os.path.exists(local + suffix):
                os.remove(local + suffix)
        try:
            for suffix, info in zip(("", "-wal"), before):
                if info:
                    async with phone.reader(1, 0) as lane:  # not behind a huge video that is being copied
                        await download(lane, DB + suffix, info[0], Part(local + suffix), advance)
        except (CopyError, AfcException) as e:  # the phone shortened the file meanwhile
            log.info("photo database changed while reading: %s", e)
            await asyncio.sleep(0.5 * (attempt + 1))
            continue
        speed = (total - skipped) / max(time.perf_counter() - start, 1e-6) if total > skipped else 0.0
        if await stamp() == before:
            return local, speed
        await asyncio.sleep(0.5 * (attempt + 1))

    def intact() -> bool:
        if not os.path.exists(local):
            return False
        con = sqlite3.connect(local)
        try:
            return con.execute("pragma quick_check").fetchone()[0] == "ok"
        except sqlite3.Error:
            return False
        finally:
            con.close()

    if await asyncio.to_thread(intact):  # it kept changing, but this copy is sound
        return local, speed
    raise LibraryError("The phone is busy updating its photo library. Wait a minute, then refresh.")


async def load(phone, progress=lambda fraction: None) -> Library:
    with tempfile.TemporaryDirectory(prefix="plugdrop-", ignore_cleanup_errors=True) as folder:
        local, speed = await _fetch_database(phone, folder, progress)
        assets, albums, hidden = await asyncio.to_thread(parse, local)
    await _match_files(phone, assets)
    return Library(assets, albums, hidden, speed)


async def _match_files(phone, assets: dict[str, Asset]) -> None:
    """Check what is really on the phone: finds iCloud-only originals and each shot's extra files."""
    everything = [x for a in assets.values() for x in (a, *a.burst_frames)]
    limit = asyncio.Semaphore(8)

    async def listing(directory: str):
        async with limit:
            try:
                return directory, await phone.media().listdir("/" + directory)
            except OSError as e:
                if isinstance(e, ConnectionError):
                    raise
                return directory, []

    found = dict(await asyncio.gather(*(listing(x) for x in {a.directory for a in everything})))
    primary = {(a.directory, a.filename.lower()) for a in everything}
    names = {k: {n.lower() for n in v} for k, v in found.items()}
    stems: dict[tuple[str, str], list[str]] = defaultdict(list)
    for directory, files in found.items():
        for name in files:
            if (directory, name.lower()) not in primary:
                stems[directory, name.rsplit(".", 1)[0].lower()].append(name)
    for a in everything:
        a.on_phone = a.filename.lower() in names[a.directory]
        a.companions = sorted(stems.get((a.directory, a.stem.lower()), []))
