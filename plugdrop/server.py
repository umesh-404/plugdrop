"""The local web server behind the window. Only this PC can reach it, and only with the launch key."""

from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import os
import secrets
import shutil
import subprocess
import time
from contextlib import aclosing, nullcontext
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

from pymobiledevice3.exceptions import PyMobileDevice3Exception
from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Route

from . import clipboard, files, transfer
from .copying import CopyError, read_chunks
from .device import LOST, USB3_MODELS, Phone, PhoneProblem, RealPhone, cable
from .history import History
from .library import Library, LibraryError, load
from .pictures import Pictures
from .screen import NotShown, Screen
from .updates import Updater

log = logging.getLogger("plugdrop")
WEB_DIR = Path(__file__).parent / "web"
APPLE_DEVICES = "shell:AppsFolder\\AppleInc.AppleDevices_nzyj5cx40ttqa!App"
COOKIE = "plugdrop"
COMES_BACK = 600  # seconds a copy waits for an unplugged iPhone
FRESH = {"Cache-Control": "no-cache"}
KEEP = {"Cache-Control": "no-store"}  # no copies of personal photos in the browser's disk cache


def stay_awake(busy: bool) -> None:
    """Keeps Windows from going to sleep in the middle of a copy. The screen may still turn off."""
    continuous, system_required = 0x80000000, 0x1
    ctypes.windll.kernel32.SetThreadExecutionState(continuous | (system_required if busy else 0))


class State:
    """Owns the phone connection and everything the window shows."""

    def __init__(self, connect=RealPhone.connect, data: Path | None = None, updater: Updater | None = None):
        self._connect, self._data, self.updater = connect, data, updater
        self.history = History(None, "")
        self.default_dest = str(pictures_folder() / "iPhone")
        self.phone: Phone | None = None
        self.library: Library | None = None
        self.storage: dict = {}
        self.status = "connecting"
        self.detail = ""
        self.progress = 0.0
        self.version = 0  # changes whenever the library is reloaded
        self.jobs: dict[str, transfer.Job] = {}
        self._turns: dict[str, asyncio.Lock] = {}
        self.tasks: set[asyncio.Task] = set()
        self.pictures = Pictures()
        self.screen = Screen()
        self.icons: dict[str, bytes | None] = {}
        self.icon_turn = asyncio.Lock()
        self.usage: dict | None = None
        self._histories: dict[str, History] = {}  # one each, shared by copies from before and after a reconnection
        self._last: tuple[str, Library | None] = ("", None)
        self.cable = 0.0  # bytes per second, measured while nothing else was using it
        self.usage_turn = asyncio.Lock()
        self.pick = self.show = None  # set by the window
        self.window_handle = 0
        self.sending = 0
        self._recheck = asyncio.Event()
        self._reload = False

    # -- connection -------------------------------------------------------

    async def run(self) -> None:
        while True:
            stay_awake(self.busy)
            try:
                await self.step()
            except Exception:
                log.exception("connection loop")
            try:
                await asyncio.wait_for(self._recheck.wait(), 2)
            except TimeoutError:
                pass
            self._recheck.clear()

    async def step(self) -> None:
        if self.phone and not await self.phone.alive() and not await self._still_there():
            self.status, self.detail = "no_phone", ""
            await self.drop()
            return
        if not self.phone:
            try:
                self.phone = await self._connect()
            except PhoneProblem as e:
                self.status, self.detail = e.state, str(e)
                return
            except Exception as e:
                log.warning("connecting failed: %r", e)
                self.status, self.detail = "error", f"{type(e).__name__}: {e}"
                return
            udid = self.phone.udid
            self.history = self._histories.setdefault(udid, History(self._data, udid))
            if self._last[0] == udid:  # only a hiccup: what was on screen stays usable while the library is read again
                self.library = self._last[1]
            self._reload = True
        if self._reload:
            self._reload = False
            await self._load()
        if self.phone:
            await self.phone.look_around()

    async def _still_there(self) -> bool:
        """Apple's service sometimes misses a beat; ask twice before giving up on a running copy."""
        await asyncio.sleep(0.7)
        return self.phone is not None and await self.phone.alive()

    async def _load(self) -> None:
        self.status, self.progress = "loading", 0.0

        def progress(fraction: float) -> None:
            self.progress = fraction

        try:
            self.storage, self.usage = await self.phone.storage(), None
            self.library = await load(self.phone, progress)
            if self.library.read_speed and not self.busy:
                self.cable = self.library.read_speed
            if self.cable:
                self.phone.pace(self.cable)
            self.pictures.clear()
            self.version += 1
            self.status, self.detail = "ready", ""
        except LibraryError as e:
            self.status, self.detail = "library_error", str(e)
        except LOST as e:
            log.warning("connection lost while reading the library: %r", e)
            await self.lost()
        except Exception as e:
            log.exception("reading the library")
            self.status, self.detail = "library_error", str(e)

    async def drop(self) -> None:
        phone, self.phone, library, self.library, self.usage = self.phone, None, self.library, None, None
        if phone and library:
            self._last = phone.udid, library
        self.icons.clear()
        self.pictures.clear()
        if phone:
            await phone.close()

    def refresh(self) -> None:
        self._reload = self.phone is not None
        self._recheck.set()

    async def again(self, broken: Phone, stopped, wait: float = COMES_BACK) -> Phone | None:
        """The phone for a copy whose connection broke: repaired, reconnected, or plugged in again."""
        if broken is self.phone and await broken.alive() and await broken.repair():
            return broken
        cable.prefer = broken.udid
        if broken is self.phone:
            await self.lost()
        deadline = time.monotonic() + wait
        while not stopped() and time.monotonic() < deadline:
            if self.phone and self.phone is not broken and self.phone.udid == broken.udid:
                return self.phone
            await asyncio.sleep(0.2)
        return None

    async def lost(self) -> None:
        """A connection broke for good. Start over, even if the phone still answers."""
        self.status = "connecting"  # first: closing may take longer than connecting again
        await self.drop()
        self._recheck.set()

    async def choose(self, udid: str) -> None:
        """Use another of the iPhones that are plugged in."""
        if self.busy and self.phone and self.phone.udid != udid:
            raise files.BadPath("Wait until the current copy has finished, or stop it, before you switch.")
        cable.prefer = udid
        if self.phone and self.phone.udid != udid:
            await asyncio.gather(self.screen.stop(), self.lost())

    # -- jobs -------------------------------------------------------------

    def job_for(self, body: dict) -> transfer.Job:
        """A new job, going to the chosen folder or to the one kept for pasting."""
        title = str(body["title"])[:200]
        if body.get("clipboard"):
            # Kept, not temporary: a video project may go on using a file that was pasted into it. Each copy gets a
            # folder of its own, because pasting in File Explorer moves the files out.
            top = os.path.join(self.default_dest, "Clipboard")
            in_use = {j.dest for j in self.jobs.values() if j.active}
            for folder in os.listdir(top) if os.path.isdir(top) else ():
                try:
                    if os.path.join(top, folder) not in in_use:
                        os.rmdir(os.path.join(top, folder))  # only succeeds if it is empty
                except OSError:
                    pass
            return transfer.Job(title, os.path.join(top, f"{datetime.now():%Y-%m-%d %H.%M.%S.%f}"[:-3]), clipboard=True)
        return transfer.Job(title, destination(body["dest"]))

    def start(self, job: transfer.Job, work) -> dict:
        self.jobs[job.id] = job
        job._again = self.again
        history = self.history

        async def run():
            # Copies into one folder take turns, so they always see each other's finished files.
            turn = self._turns.setdefault(os.path.normcase(job.dest), asyncio.Lock())
            while turn.locked() and not job.stop:
                await asyncio.sleep(0.1)
            async with turn if not job.stop else nullcontext():
                await work
            if job.clipboard:
                if job.state == "done" and job._paths:
                    try:
                        await asyncio.to_thread(clipboard.set_files, list(dict.fromkeys(job._paths)), self.window_handle)
                    except OSError as e:
                        job.finish("failed", str(e))
            elif history.add(job._finished):
                self.version += 1
            if job.state == "failed":
                log.warning("a copy failed after %s of %s files: %s", job.files_done, job.files_total, job.message)

        task = asyncio.create_task(run())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return {"id": job.id}

    @property
    def busy(self) -> bool:
        return self.sending > 0 or any(j.active for j in self.jobs.values())

    def snapshot(self) -> dict:
        phone, lib = self.phone, self.library
        asking = None if phone else cable.waiting  # its owner has to unlock it or tap Trust
        out = {
            "status": asking.state if asking and self.status != "no_phone" else self.status,
            "phones": [p.public() for p in cable.phones], "asking": asking and asking.public(), "detail": self.detail, "progress": round(self.progress, 2),
            "version": self.version, "default_dest": self.default_dest, "jobs": [j.public() for j in self.jobs.values()],
            "update": self.updater and self.updater.public(), "screen": self.screen.public(),
        }
        if phone:
            out["phone"] = {"udid": phone.udid, "name": phone.name, "kind": phone.kind, "model": phone.model, "ios": phone.ios, **self.storage}
            if lib:
                out["phone"]["speed"] = round(self.cable)
                out["phone"]["slow_cable"] = phone.product in USB3_MODELS and 0 < self.cable < 60e6
        return out


class Guard:
    """Keeps other websites, open in the same browser, from reaching the phone through this server."""

    def __init__(self, app, key: str, port: int):
        self.app, self.key = app, key
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    def check(self, request: Request) -> Response | None:
        def matches(value: str | None) -> bool:
            return secrets.compare_digest((value or "").encode(), self.key.encode())

        if request.headers.get("host") not in self.hosts:
            return Response("Wrong host", 403)
        origin = request.headers.get("origin")
        if origin and origin.removeprefix("http://") not in self.hosts:
            return Response("Wrong origin", 403)
        if request.url.path == "/" and matches(request.query_params.get("key")):
            response = RedirectResponse("/", 303)
            response.set_cookie(COOKIE, self.key, httponly=True, samesite="strict")
            return response
        if not matches(request.cookies.get(COOKIE)):
            return Response("Open PlugDrop from its shortcut.", 403)
        return None

    async def __call__(self, scope, receive, send):
        refusal = self.check(Request(scope)) if scope["type"] == "http" else None
        await (refusal or self.app)(scope, receive, send)


def build(state: State, key: str, port: int) -> Starlette:
    def ready() -> tuple[Phone, Library]:
        if not state.phone or not state.library:
            raise PhoneProblem("no_phone", "The iPhone isn't connected.")
        return state.phone, state.library

    def asset_of(request):
        phone, library = ready()
        asset = library.assets.get(request.path_params["id"])
        if not asset:
            raise files.BadPath("That photo is no longer in the library. Refresh to update.")
        return phone, asset

    def page(name: str, kind: str):
        async def serve(request):
            return FileResponse(WEB_DIR / name, media_type=kind, headers=FRESH)
        return serve

    async def events(request):
        async def stream():
            last, sent = "", 0.0
            while True:
                now = json.dumps(state.snapshot())
                if now != last or time.monotonic() - sent > 10:
                    yield f"data: {now}\n\n"
                    last, sent = now, time.monotonic()
                await asyncio.sleep(0.25)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    async def library(request):
        _, lib = ready()
        index = {u: n for n, u in enumerate(lib.assets)}
        return JSONResponse({
            "assets": [
                [a.uuid, round(a.created), a.tz_offset or 0, a.width, a.height, round(a.duration, 1), a.subtype,
                 a.original_name, a.size,
                 a.video | a.live << 1 | a.favorite << 2 | a.edited << 3 | a.selfie << 4 | a.raw << 5
                 | bool(a.burst_frames) << 6 | (not a.on_phone) << 7 | (a.uuid in state.history.ids) << 8,
                 a.caption or a.title or ""]
                for a in lib.assets.values()
            ],
            "albums": [
                {"id": x.id, "title": x.title, "folder": x.folder, "shared": x.shared,
                 "items": [index[i] for i in x.items], "cover": x.cover}
                for x in lib.albums
            ],
            "hidden": lib.hidden,
        })

    def picture(source: str):
        async def serve(request):
            phone, asset = asset_of(request)
            found = await getattr(state.pictures, source)(phone, asset)
            if not found:
                return Response(status_code=404)
            return Response(found[0], media_type=found[1], headers=KEEP)
        return serve

    async def video(request):
        """The video itself, or a Live Photo's clip, with seeking."""
        phone, asset = asset_of(request)
        movies = (".mov", ".mp4", ".m4v")
        edited = [p for p in await transfer.edited_files(phone, asset) if p.lower().endswith(movies)]
        clips = [f"/{asset.directory}/{c}" for c in asset.companions if c.lower().endswith(movies)]
        path = next(iter(edited or ([asset.path] if asset.video else clips)), None)
        if not path:
            return Response(status_code=404)
        size = (await phone.media().stat(path))["st_size"]
        return ranged(request, phone, path, size)

    async def stream(phone: Phone, path: str, start: int, end: int):
        """Part of a file, for playing. After a lost connection it goes on where it was."""
        while True:
            try:
                async with aclosing(read_chunks(phone.media(), path, end - start, start, 1 << 20)) as chunks:
                    async for chunk in chunks:
                        yield chunk
                        start += len(chunk)
                return
            except LOST as e:
                log.warning("a video lost its connection: %r", e)
                if not (phone := await state.again(phone, lambda: False, 20)):
                    raise

    def ranged(request, phone: Phone, path: str, size: int) -> Response:
        start, end, status = 0, size - 1, 200
        header = request.headers.get("range", "")
        if header.startswith("bytes=") and "," not in header:
            first, _, last = header[6:].partition("-")
            try:
                if first:
                    start, end = int(first), min(int(last) if last else size - 1, size - 1)
                else:
                    start = max(0, size - int(last))
            except ValueError:
                start, end = 1, 0
            if not 0 <= start <= end:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
            status = 206
        headers = {"Accept-Ranges": "bytes", "Content-Length": str(end - start + 1), "Cache-Control": "no-store"}
        if status == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        return StreamingResponse(stream(phone, path, start, end + 1), status, headers, "video/mp4")

    async def details(request):
        phone, a = asset_of(request)
        edited = set(await transfer.edited_files(phone, a))
        listed = []
        for path in (a.path, *(f"/{a.directory}/{c}" for c in a.companions), *sorted(edited)):
            try:
                size = (await phone.media().stat(path))["st_size"]
                listed.append({"name": path.rsplit("/", 1)[-1], "size": size, "edited": path in edited})
            except LOST:
                raise
            except OSError:
                pass
        return JSONResponse({
            "name": a.original_name, "title": a.title, "caption": a.caption, "albums": a.albums, "keywords": a.keywords,
            "latitude": a.latitude, "longitude": a.longitude, "files": listed,
            "when": transfer.local_time(a).replace(tzinfo=None).isoformat(timespec="seconds"),
            "camera": await state.pictures.camera_details(phone, a),
        })

    async def copy_photos(request):
        phone, lib = ready()
        body = await request.json()
        opts = transfer.PhotoOptions(**{k: body["options"][k] for k in ("edited", "live_video", "sidecars", "layout", "jpeg")},
                                     names=str(body["options"].get("names") or "{name}")[:200])
        albums = {x.id: x for x in lib.albums}
        groups = [((*albums[i].folder, albums[i].title), albums[i].items) for i in body.get("albums", [])]
        if body.get("photos"):
            source = albums.get(body.get("from_album"))
            groups.append(((*source.folder, source.title) if source else None, body["photos"]))
        job = state.job_for(body)
        return JSONResponse(state.start(job, transfer.copy_photos(phone, lib, job, groups, opts)))

    async def example_name(request):
        """What the first photo of a copy would be called."""
        _, lib = ready()
        asset = lib.assets.get(request.query_params["photo"])
        album = next((x for x in lib.albums if x.id == request.query_params.get("album")), None)
        if not asset:
            raise files.BadPath("That photo is no longer in the library.")
        name = transfer.wanted_name(asset, (*album.folder, album.title) if album else None, request.query_params["names"][:200])
        return JSONResponse({"name": name + (f".{asset.filename.rpartition('.')[2]}" if "." in asset.filename else "")})

    async def copy_files(request):
        phone, _ = ready()
        body = await request.json()
        place, paths = files.Place(body["place"]), [str(p) for p in body["paths"]]
        for p in paths:
            place.full(p)  # refuses paths outside the folder
        job = state.job_for(body)
        return JSONResponse(state.start(job, transfer.copy_files(phone, job, place, paths)))

    async def space(request):
        """Free space on the drive a copy would go to."""
        path = Path(destination(request.query_params["path"]))
        while not path.exists() and path != path.parent:
            path = path.parent
        if not path.exists():
            raise files.BadPath("That drive isn't available.")
        return JSONResponse({"free": shutil.disk_usage(path).free, "drive": path.drive})

    async def usage(request):
        """What takes up the phone's storage."""
        phone, _ = ready()
        async with state.usage_turn:
            if state.usage is None:
                state.usage = await phone.usage() | await phone.storage()
            return JSONResponse(state.usage)

    async def stop_job(request):
        if job := state.jobs.get(request.path_params["id"]):
            job.stop = True
        return Response(status_code=204)

    async def show_job(request):
        job = state.jobs.get(request.path_params["id"])
        if not job or not os.path.isdir(job.dest):
            raise files.BadPath("That folder no longer exists.")
        os.startfile(job.dest)
        return Response(status_code=204)

    async def clear_jobs(request):
        state.jobs = {k: j for k, j in state.jobs.items() if j.active}
        return Response(status_code=204)

    def patient(endpoint):
        """Tries once more if the connection broke but could be repaired."""
        async def run(request):
            try:
                return await endpoint(request)
            except LOST as e:
                phone = state.phone
                if not phone or not await phone.alive() or not await phone.repair():
                    raise
                log.warning("%s: %r, trying again", request.url.path, e)
                return await endpoint(request)
        return run

    async def apps(request):
        phone, _ = ready()
        return JSONResponse(await phone.apps())

    async def app_icon(request):
        phone, _ = ready()
        app = request.path_params["id"]
        if app not in state.icons:
            async with state.icon_turn:  # one at a time: each opens its own connection
                if app not in state.icons:
                    try:
                        state.icons[app] = await phone.app_icon(app)
                    except LOST:
                        raise
                    except Exception:  # a missing icon is only cosmetic
                        state.icons[app] = None
        data = state.icons[app]
        return Response(data, media_type="image/png", headers=KEEP) if data else Response(status_code=404)

    async def list_files(request):
        phone, _ = ready()
        place = files.Place(request.query_params["place"])
        return JSONResponse(await files.listing(phone, place, request.query_params.get("path", "")))

    def moment(request, header: str) -> float | None:
        """A Unix time sent along with a file."""
        try:
            return float(request.headers[header])
        except (KeyError, ValueError):
            return None

    async def send_file(request):
        phone, _ = ready()
        place = files.Place(request.query_params["place"])
        folder, name = (unquote(request.headers.get(h, "")) for h in ("x-folder", "x-name"))
        state.sending += 1
        try:
            return JSONResponse(await files.send(
                phone, place, folder, name, request.stream(), moment(request, "x-created"), moment(request, "x-modified")))
        except ClientDisconnect:
            return Response(status_code=499)
        finally:
            state.sending -= 1

    async def pick_folder(request):
        start = (await request.json()).get("start") or str(pictures_folder())
        if not state.pick:
            raise files.BadPath("Type the folder here. The folder chooser needs the PlugDrop window.")
        return JSONResponse({"folder": await asyncio.to_thread(state.pick, start)})

    async def show_window(request):
        if state.show:
            await asyncio.to_thread(state.show)
        return Response(status_code=204)

    # -- the iPhone's screen --

    async def start_screen(request):
        phone, _ = ready()
        await state.screen.start(phone)
        return Response(status_code=204)

    async def stop_screen(request):
        task = asyncio.create_task(state.screen.stop())
        state.tasks.add(task)
        task.add_done_callback(state.tasks.discard)
        return Response(status_code=204)

    def ask_screen(path: str):
        """Hand a request on to the screen helper as it is."""
        async def serve(request):
            try:
                status, kind, body = await state.screen.ask(request.method, path, await request.body())
            except (OSError, asyncio.IncompleteReadError, TimeoutError):
                raise NotShown() from None
            return Response(body, status, KEEP, kind)
        return serve

    def watch_screen(path: str):
        async def serve(request):
            if state.screen.state != "on":
                raise NotShown()
            parts = state.screen.watch(path, plain="plain" in request.query_params)
            return StreamingResponse(parts, media_type="application/octet-stream", headers=KEEP)
        return serve

    async def screen_input(request):
        await state.screen.act((await request.json())["events"])
        return Response(status_code=204)

    async def save_screenshot(request):
        folder = Path(state.default_dest, "Screenshots")
        folder.mkdir(parents=True, exist_ok=True)
        name, picture = f"{state.phone.name if state.phone else 'iPhone'} {datetime.now():%Y-%m-%d %H.%M.%S.%f}"[:-3], await request.body()
        path = folder / f"{transfer.clean_name(name, 120)}.png"
        await asyncio.to_thread(path.write_bytes, picture)
        return JSONResponse({"name": path.name, "folder": str(folder)})

    async def choose_phone(request):
        await state.choose(str((await request.json())["udid"]))
        return Response(status_code=204)

    async def refresh(request):
        state.refresh()
        return Response(status_code=204)

    async def install_update(request):
        if state.updater:
            task = asyncio.create_task(state.updater.install(lambda: state.busy))
            state.tasks.add(task)
            task.add_done_callback(state.tasks.discard)
        return Response(status_code=204)

    async def open_apple_devices(request):
        subprocess.Popen(["explorer.exe", APPLE_DEVICES])
        return Response(status_code=204)

    async def disconnected(request, exc):
        """One request failed. That alone never ends the connection: copies may be using it very well."""
        phone = state.phone
        log.warning("%s: %r", request.url.path, exc)
        if phone and (await phone.alive() or await state._still_there()):
            if state.busy or await phone.repair():
                return JSONResponse({"error": "The iPhone didn't answer. Unlock it and try again."}, 503)
        if phone and phone is state.phone:
            await state.lost()
        return JSONResponse({"error": "The iPhone was disconnected."}, 503)

    async def refused(request, exc):
        log.warning("%s: %r", request.url.path, exc)
        return JSONResponse({"error": "The iPhone refused this. Unlock it and try again."}, 502)

    def failed(status: int):
        async def handle(request, exc):
            return JSONResponse({"error": str(exc) or type(exc).__name__}, status)
        return handle

    post = {"methods": ["POST"]}
    app = Starlette(
        routes=[
            Route("/", page("index.html", "text/html")),
            Route("/app.js", page("app.js", "text/javascript")),
            Route("/screen.js", page("screen.js", "text/javascript")),
            Route("/style.css", page("style.css", "text/css")),
            Route("/icon.svg", page("icon.svg", "image/svg+xml")),
            Route("/inter.woff2", page("inter.woff2", "font/woff2")),
            Route("/api/events", events),
            Route("/api/library", library),
            Route("/api/thumb/{id}", patient(picture("thumb"))),
            Route("/api/preview/{id}", patient(picture("preview"))),
            Route("/api/video/{id}", video),
            Route("/api/details/{id}", patient(details)),
            Route("/api/copy/photos", copy_photos, **post),
            Route("/api/copy/files", copy_files, **post),
            Route("/api/space", space),
            Route("/api/name", example_name),
            Route("/api/usage", patient(usage)),
            Route("/api/jobs/clear", clear_jobs, **post),
            Route("/api/jobs/{id}/stop", stop_job, **post),
            Route("/api/jobs/{id}/show", show_job, **post),
            Route("/api/apps", patient(apps)),
            Route("/api/app-icon/{id}", patient(app_icon)),
            Route("/api/files", patient(list_files)),
            Route("/api/files", send_file, methods=["PUT"]),
            Route("/api/pick", pick_folder, **post),
            Route("/api/refresh", refresh, **post),
            Route("/api/phone", choose_phone, **post),
            Route("/api/screen/start", start_screen, **post),
            Route("/api/screen/stop", stop_screen, **post),
            Route("/api/screen/codec", ask_screen("/codec")),
            Route("/api/screen/stream", watch_screen("/stream.bin")),
            Route("/api/screen/sound", watch_screen("/audio.bin")),
            Route("/api/screen/input", screen_input, **post),
            Route("/api/screen/clearer", ask_screen("/pli"), **post),
            Route("/api/screen/restart", ask_screen("/restart"), **post),
            Route("/api/screen/rotate", ask_screen("/rotate"), **post),
            Route("/api/screen/clipboard", ask_screen("/clipboard"), methods=["GET", "POST"]),
            Route("/api/screen/clipboard/image", ask_screen("/clipboard/image"), methods=["GET", "POST"]),
            Route("/api/screen/picture", save_screenshot, **post),
            Route("/api/show", show_window, **post),
            Route("/api/update", install_update, **post),
            Route("/api/open-apple-devices", open_apple_devices, **post),
        ],
        exception_handlers={
            PhoneProblem: failed(503), NotShown: failed(503), files.BadPath: failed(400), KeyError: failed(400),
            CopyError: failed(502), PyMobileDevice3Exception: refused, OSError: failed(502), **dict.fromkeys(LOST, disconnected),
        },
    )
    app.add_middleware(Guard, key=key, port=port)
    return app


def pictures_folder() -> Path:
    """The real Pictures folder, even when OneDrive or the user has moved it."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
            return Path(os.path.expandvars(winreg.QueryValueEx(k, "My Pictures")[0]))
    except (ImportError, OSError):
        return Path.home() / "Pictures"


def destination(path: str) -> str:
    path = os.path.normpath(str(path).strip().strip('"'))
    if not os.path.isabs(path):
        raise files.BadPath("Choose a folder on this PC first.")
    return path
