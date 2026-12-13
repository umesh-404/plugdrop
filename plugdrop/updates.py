"""Looks for a newer PlugDrop on GitHub, and downloads its installer when the user wants it.

This is the only thing PlugDrop ever does on the internet. It sends nothing but the request itself.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import __version__

log = logging.getLogger("plugdrop.updates")
EVERY = 6 * 3600  # seconds
SOURCE = "https://api.github.com/repos/umesh-404/plugdrop/releases/latest"
DOWNLOADS = "https://github.com/umesh-404/plugdrop/releases/download/"
HEADERS = {"User-Agent": f"PlugDrop/{__version__}"}


class UpdateError(Exception):
    pass


@dataclass(frozen=True)
class Release:
    version: str
    notes: str
    url: str
    size: int
    sha256: str


def number(version: str) -> tuple[int, ...]:
    """1.10.0 is newer than 1.9.0, so versions are compared as numbers."""
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", version.strip())
    return tuple(int(n) for n in match.groups()) if match else ()


def newer(source: str = SOURCE, downloads: str = DOWNLOADS, than: str = __version__) -> Release | None:
    """The latest release, if it is newer than this program and can be installed safely."""
    with urllib.request.urlopen(urllib.request.Request(source, headers=HEADERS | {"Accept": "application/vnd.github+json"}), timeout=15) as reply:
        latest = json.load(reply)
    version = latest.get("tag_name", "").lstrip("v")
    if latest.get("draft") or latest.get("prerelease") or number(version) <= number(than):
        return None
    for asset in latest.get("assets", []):
        digest = re.fullmatch(r"sha256:([0-9a-f]{64})", asset.get("digest") or "")
        if re.fullmatch(r"PlugDrop-Setup[\w.-]*\.exe", asset["name"]) and digest and asset["browser_download_url"].startswith(downloads):
            return Release(version, latest.get("body") or "", asset["browser_download_url"], asset["size"], digest[1])
    return None  # nothing to install, or no checksum to check it with


def download(release: Release, folder: Path, progress=lambda fraction: None) -> Path:
    """Fetch the installer. It only gets its real name once its checksum is the one GitHub published."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("PlugDrop-Setup-*"):
        old.unlink(missing_ok=True)
    target = folder / f"PlugDrop-Setup-{release.version}.exe"
    part, sha, done = target.with_suffix(".part"), hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(urllib.request.Request(release.url, headers=HEADERS), timeout=30) as reply, open(part, "wb") as out:
            while block := reply.read(1 << 18):
                done += len(block)
                if done > release.size:
                    break
                sha.update(block)
                out.write(block)
                progress(done / release.size)
        if done != release.size or sha.hexdigest() != release.sha256:
            raise UpdateError("The download was damaged. Try again.")
        part.replace(target)
        return target
    except OSError as e:
        raise UpdateError("The update could not be downloaded. Check your internet connection and try again.") from e
    finally:
        part.unlink(missing_ok=True)


class Updater:
    """Keeps an eye on new releases for as long as PlugDrop is open, and installs one when asked to."""

    def __init__(self, folder: Path, source: str = SOURCE, downloads: str = DOWNLOADS):
        self._folder, self._source, self._downloads = folder, source, downloads
        self.release: Release | None = None
        self.state = "available"  # available, downloading, waiting (for a copy to finish), restarting, failed
        self.progress, self.error = 0.0, ""
        self.quit = lambda: None  # closes the window; set by it
        self.start = subprocess.Popen

    async def run(self) -> None:
        await asyncio.to_thread(shutil.rmtree, self._folder, True)  # the installer of the last update
        while True:
            await self.check()
            await asyncio.sleep(EVERY)

    async def check(self) -> None:
        if self.state not in ("available", "failed"):
            return
        try:
            self.release = await asyncio.to_thread(newer, self._source, self._downloads) or self.release
        except Exception as e:  # no internet, or GitHub is busy: simply try again later
            log.info("no word about updates: %r", e)

    async def install(self, busy) -> None:
        """Download the new version, wait for copies to finish, and hand over to its installer."""
        if not self.release or self.state not in ("available", "failed"):
            return

        def progress(fraction: float) -> None:
            self.progress = fraction

        self.state, self.progress, self.error = "downloading", 0.0, ""
        try:
            installer = await asyncio.to_thread(download, self.release, self._folder, progress)
            while busy():
                self.state = "waiting"
                await asyncio.sleep(0.5)
            self.state = "restarting"
            self.start([installer, "--wait", str(os.getpid())], env=clean_environment())
        except (UpdateError, OSError) as e:
            log.warning("update failed: %r", e)
            self.state, self.error = "failed", str(e)
            return
        threading.Thread(target=self.quit, daemon=True).start()  # not awaited: closing the window ends this loop too

    def public(self) -> dict | None:
        return self.release and {
            "version": self.release.version, "current": __version__, "notes": self.release.notes[:8000],
            "state": self.state, "progress": round(self.progress, 2), "error": self.error}


def clean_environment() -> dict[str, str]:
    """For starting another PyInstaller program, which would otherwise look for its files in this one's folder."""
    return {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
