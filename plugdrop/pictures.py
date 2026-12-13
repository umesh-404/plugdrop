"""Thumbnails and large previews. Nothing is written to disk."""

from __future__ import annotations

import asyncio
import io
from collections import OrderedDict

from PIL import ExifTags, Image, ImageOps

from .device import LOST, Phone
from .library import Asset
from .transfer import edited_files

Image.MAX_IMAGE_PIXELS = 250_000_000  # 48 MP photos and long panoramas are normal here

PREVIEW_EDGE = 2560


class Cache:
    """Keeps recent pictures in memory, up to a size limit."""

    def __init__(self, limit: int):
        self._items: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
        self._limit, self._size = limit, 0

    def get(self, key: str):
        if item := self._items.get(key):
            self._items.move_to_end(key)
            return item
        return None

    def put(self, key: str, data: bytes, kind: str) -> None:
        if old := self._items.pop(key, None):
            self._size -= len(old[0])
        self._items[key] = (data, kind)
        self._size += len(data)
        while self._size > self._limit and len(self._items) > 1:
            _, (gone, _) = self._items.popitem(last=False)
            self._size -= len(gone)

    def clear(self) -> None:
        self._items.clear()
        self._size = 0


def shrink(data: bytes, edge: int) -> bytes:
    with Image.open(io.BytesIO(data)) as source:
        source.draft("RGB", (edge, edge))
        icc = source.info.get("icc_profile")  # keeps Display P3 colours right
        im = ImageOps.exif_transpose(source)
        im.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        if im.mode != "RGB":
            im = im.convert("RGB")
        out = io.BytesIO()
        im.save(out, "JPEG", quality=88, icc_profile=icc)
        return out.getvalue()


class Pictures:
    def __init__(self):
        self.thumbs, self.previews = Cache(200 << 20), Cache(150 << 20)
        self._reading = asyncio.Semaphore(12)
        self._decoding = asyncio.Semaphore(3)

    def clear(self) -> None:
        self.thumbs.clear()
        self.previews.clear()

    async def thumb(self, phone: Phone, asset: Asset):
        """The thumbnail iOS already made, or a fresh one if it has none."""
        if hit := self.thumbs.get(asset.uuid):
            return hit
        async with self._reading:
            found = await self._ios_thumb(phone, asset)
            if not found and not asset.video and asset.on_phone and asset.size < 60 << 20:
                found = await self._render(phone, asset.path, 480)
        if found:
            self.thumbs.put(asset.uuid, *found)
        return found

    async def _ios_thumb(self, phone: Phone, asset: Asset):
        folder = f"/PhotoData/Thumbnails/V2/{asset.directory}/{asset.filename}"
        media = phone.media()
        try:
            return await media.get_file_contents(f"{folder}/5005.JPG"), "image/jpeg"
        except LOST:
            raise
        except OSError:
            pass
        try:
            names = sorted(n for n in await media.listdir(folder) if n.lower().endswith((".jpg", ".jpeg")))
            if names:
                return await media.get_file_contents(f"{folder}/{names[-1]}"), "image/jpeg"
        except LOST:
            raise
        except OSError:
            pass
        return None

    async def _render(self, phone: Phone, path: str, edge: int):
        async with self._decoding:
            try:
                data = await phone.media().get_file_contents(path)
                return await asyncio.to_thread(shrink, data, edge), "image/jpeg"
            except LOST:
                raise
            except Exception:  # a format Pillow can't decode, such as ProRAW
                return None

    async def preview(self, phone: Phone, asset: Asset):
        """The photo as the iPhone shows it, edits included."""
        if hit := self.previews.get(asset.uuid):
            return hit
        paths = [p for p in await edited_files(phone, asset) if not p.lower().endswith((".mov", ".mp4"))]
        if asset.on_phone and not asset.video:
            paths.append(asset.path)
        # A RAW file's matching JPEG or HEIC is a better preview than a small thumbnail.
        paths += [f"/{asset.directory}/{c}" for c in asset.companions if c.lower().endswith((".jpg", ".jpeg", ".heic"))]
        for path in paths:
            if found := await self._render(phone, path, PREVIEW_EDGE):
                self.previews.put(asset.uuid, *found)
                return found
        return await self.thumb(phone, asset)

    async def camera_details(self, phone: Phone, asset: Asset) -> dict:
        """Camera settings from the original file."""
        if asset.video or not asset.on_phone or asset.size > 150 << 20:
            return {}
        try:
            data = await phone.media().get_file_contents(asset.path)
            return await asyncio.to_thread(read_exif, data)
        except LOST:
            raise
        except Exception:
            return {}


def read_exif(data: bytes) -> dict:
    with Image.open(io.BytesIO(data)) as im:
        exif = im.getexif()
        shot = exif.get_ifd(ExifTags.IFD.Exif)
    base = ExifTags.Base
    make, model = (str(exif.get(t) or "").strip("\0 ") for t in (base.Make, base.Model))
    out = {
        "camera": model if model.lower().startswith(make.lower()) else f"{make} {model}".strip(),
        "lens": str(shot.get(base.LensModel) or "").strip("\0 "),
    }
    if t := float(shot.get(base.ExposureTime) or 0):
        out["exposure"] = f"1/{round(1 / t)} s" if 0 < t < 0.5 else f"{t:g} s"
    if f := float(shot.get(base.FNumber) or 0):
        out["aperture"] = f"ƒ/{f:.3g}"
    if iso := shot.get(base.ISOSpeedRatings):
        out["iso"] = f"ISO {iso[0] if isinstance(iso, tuple) else iso}"
    if mm := shot.get(base.FocalLengthIn35mmFilm):
        out["focal"] = f"{mm} mm"
    return {k: v for k, v in out.items() if v}
