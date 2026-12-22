"""Start PlugDrop: a local server on its own thread, and a window that shows it."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import logging
import logging.handlers
import os
import secrets
import socket
import sys
import threading
import urllib.request
from pathlib import Path

import uvicorn

from .folderdialog import choose_folder
from .server import COOKIE, State, build
from .updates import Updater

FROZEN = getattr(sys, "frozen", False)
DATA = Path(os.environ["LOCALAPPDATA"], "PlugDrop") if FROZEN else Path(__file__).parent.parent / ".data"
ICON = Path(__file__).parent / "web" / "icon.ico"
PORT = 47321


class Server:
    """Runs the program's work away from the window's thread."""

    def __init__(self, state: State, port: int):
        self.state = state
        self._socket = listen(port)
        self.port, self.key = self._socket.getsockname()[1], secrets.token_urlsafe(24)
        self.url = f"http://127.0.0.1:{self.port}/?key={self.key}"
        self._server = uvicorn.Server(uvicorn.Config(
            build(state, self.key, self.port), log_config=None, access_log=False, timeout_graceful_shutdown=1, lifespan="off"))
        self._thread = threading.Thread(target=self.run, name="server")

    def run(self) -> None:
        asyncio.run(self._serve())

    async def _serve(self) -> None:
        asyncio.get_running_loop().set_exception_handler(quiet)
        background = [asyncio.create_task(self.state.run())]
        if self.state.updater:
            background.append(asyncio.create_task(self.state.updater.run()))
        try:
            await self._server.serve(sockets=[self._socket])
        finally:
            for task in background:
                task.cancel()
            for job in self.state.jobs.values():
                job.stop = True
            screen = asyncio.create_task(self.state.screen.stop())
            if self.state.tasks:  # lets a copy in progress remove its unfinished file
                await asyncio.wait(self.state.tasks, timeout=5)
            await asyncio.wait({screen}, timeout=6)  # the helper finishes on its own, even without us
            await self.state.drop()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        for job in self.state.jobs.values():
            job.stop = True
        logging.getLogger("uvicorn.error").setLevel(logging.CRITICAL)  # requests cut short by closing are expected
        self._server.should_exit = True
        self._thread.join(12)


def quiet(loop, context) -> None:
    """The window dropping a request it no longer needs is not worth a log entry."""
    if not isinstance(context.get("exception"), ConnectionError):
        loop.default_exception_handler(context)


def listen(port: int) -> socket.socket:
    for candidate in (port, 0):  # 0 = any free port, if the usual one is taken
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(("127.0.0.1", candidate))
            return sock
        except OSError:
            sock.close()
    raise SystemExit("No free port on this PC.")


def show_running() -> bool:
    """If PlugDrop is already open, bring that window forward instead of opening another."""
    try:
        session = json.loads((DATA / "session.json").read_text())
        request = urllib.request.Request(f"http://127.0.0.1:{int(session['port'])}/api/show", method="POST",
                                         headers={"Cookie": f"{COOKIE}={session['key']}"})
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
        with urllib.request.urlopen(request, timeout=3) as response:
            return response.status == 204
    except Exception:
        return False


class Window:
    def __init__(self, server: Server):
        import webview
        from webview.dom import _dnd_state

        _dnd_state["num_listeners"] = 1  # makes pywebview note the paths of files the page hands over
        self._handed_over = _dnd_state["paths"]
        self._webview, self._server, self._full, self._dark = webview, server, False, False
        dark = system_is_dark()
        self._window = webview.create_window(
            "PlugDrop", server.url, js_api=Bridge(self), width=1320, height=860, min_size=(860, 560),
            background_color="#1c1c1e" if dark else "#ffffff", text_select=True)
        self._window.events.before_show += lambda: self._ready(dark)
        self._window.events.closing += self._closing
        server.state.pick = self._pick
        server.state.show = self._show
        if server.state.updater:
            server.state.updater.quit = self._window.destroy

    def run(self) -> None:
        self._webview.start(private_mode=False, storage_path=str(DATA / "window"), icon=str(ICON))

    def _ready(self, dark: bool) -> None:
        self._server.state.window_handle = self._window.native.Handle.ToInt64()
        self._fit()
        self.paint_title_bar(dark)

    def _fit(self) -> None:
        """Keep the window within a small or strongly magnified screen."""
        from System.Drawing import Point, Size
        from System.Windows.Forms import Screen

        form = self._window.native
        area = Screen.FromControl(form).WorkingArea
        width, height = min(form.Width, int(area.Width * 0.95)), min(form.Height, int(area.Height * 0.95))
        if (width, height) != (form.Width, form.Height):
            form.Size = Size(width, height)
            form.Location = Point(area.X + (area.Width - width) // 2, area.Y + (area.Height - height) // 2)

    def paint_title_bar(self, dark: bool) -> None:
        """Make the Windows title bar part of the app's own surface."""
        self._dark = dark
        try:
            handle = ctypes.c_void_p(self._window.native.Handle.ToInt64())
            colour = 0x1E1C1C if dark else 0xFFFFFF  # blue, green, red
            for attribute, value in ((20, int(dark)), (35, colour), (36, colour)):  # dark mode, background, text
                ctypes.windll.dwmapi.DwmSetWindowAttribute(handle, attribute, ctypes.byref(ctypes.c_int(value)), 4)
        except Exception:
            logging.getLogger("plugdrop").debug("title bar", exc_info=True)

    def full_screen(self, on: bool) -> None:
        if on == self._full:
            return
        self._full = on
        self._window.toggle_fullscreen()
        if not on:
            self.paint_title_bar(self._dark)  # Windows forgets the colour with the frame

    def created(self, names: list[str]) -> list[float | None]:
        """Creation dates of the files the page just handed over. Web pages themselves only see the modified date."""
        paths = [path for _, path in self._handed_over[-len(names):]]
        self._handed_over.clear()
        if [os.path.basename(p) for p in paths] != names:
            return [None] * len(names)
        return [birth(p) for p in paths]

    def _closing(self):
        if not self._server.state.busy:
            return True
        yes_no_warning = 0x4 | 0x30 | 0x100  # "No" is the default
        handle = ctypes.c_void_p(self._window.native.Handle.ToInt64())
        answer = ctypes.windll.user32.MessageBoxW(
            handle, "Files are still being copied. Stop and close?\n\nFiles already copied are kept, and starting the same copy again skips them.",
            "PlugDrop", yes_no_warning)
        return answer == 6

    def _pick(self, start: str) -> str:
        while start and not os.path.isdir(start) and os.path.dirname(start) != start:
            start = os.path.dirname(start)  # the folder may not exist until the first copy
        return choose_folder(self._window.native.Handle.ToInt64(), start, "Copy to which folder?")

    def _show(self) -> None:
        self._window.restore()
        self._window.show()
        ctypes.windll.user32.SetForegroundWindow(ctypes.c_void_p(self._window.native.Handle.ToInt64()))


def birth(path: str) -> float | None:
    try:
        s = os.stat(path)
        return getattr(s, "st_birthtime", s.st_ctime)
    except OSError:
        return None


class Bridge:
    """What the page may ask of the window."""

    def __init__(self, window: Window):
        self._window = window

    def theme(self, dark) -> None:
        self._window.paint_title_bar(bool(dark))

    def created(self, names) -> list[float | None]:
        return self._window.created([str(n) for n in names])

    def full_screen(self, on) -> None:
        self._window.full_screen(bool(on))


def system_is_dark() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def uninstall() -> None:
    """Started from Settings, Apps."""
    from . import installation

    user = ctypes.windll.user32
    if not FROZEN:
        raise SystemExit("Only the installed program can be uninstalled.")
    ask = "Remove PlugDrop from this PC?\n\nPhotos and files you copied are kept."
    if user.MessageBoxW(None, ask, "PlugDrop", 0x4 | 0x20 | 0x40000) != 6:  # Yes
        return
    while show_running():  # asks the program itself; a folder window may be called PlugDrop too
        if user.MessageBoxW(None, "PlugDrop is open. Close it, then choose Retry.", "PlugDrop", 0x5 | 0x30 | 0x40000) != 4:  # Retry
            return
    installation.uninstall(Path(sys.executable).parent)


def main() -> None:
    parser = argparse.ArgumentParser(prog="plugdrop", description="iPhone albums and files on Windows, over USB.")
    parser.add_argument("--no-window", action="store_true", help="print the address instead of opening a window")
    parser.add_argument("--demo", action="store_true", help="use a simulated iPhone (from the source folder only)")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--no-updates", action="store_true", help="don't ask GitHub for new versions")
    parser.add_argument("--uninstall", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--screen", metavar="UDID", help=argparse.SUPPRESS)  # the helper process for an iPhone's screen
    parser.add_argument("--check", metavar="FILE", help=argparse.SUPPRESS)  # build.py: is everything in the program?
    parser.add_argument("--updates", metavar="URL", help=argparse.SUPPRESS)  # another source, for testing
    args = parser.parse_args()
    if args.uninstall:
        uninstall()
        return
    if args.check:
        from . import mirror

        Path(args.check).write_text(mirror.check(), "utf-8")
        return
    DATA.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(DATA / ("screen.log" if args.screen else "plugdrop.log"), maxBytes=1 << 20, backupCount=1, encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, handlers=[handler], format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.screen:
        from . import mirror

        if args.demo:
            from tests.fakescreen import source
        else:
            source = mirror.iphone(args.screen, DATA)
        asyncio.run(mirror.run(source))
        logging.shutdown()
        os._exit(0)
    if args.demo:
        from tests.fakephone import FakePhone

        state = State(FakePhone.demo)
    else:
        if not args.no_window and show_running():
            return
        state = State(data=DATA)
    if (FROZEN or args.updates) and not args.no_updates:
        source = {"source": args.updates, "downloads": args.updates.rsplit("/", 1)[0] + "/"} if args.updates else {}
        state.updater = Updater(DATA / "update", **source)
    server = Server(state, args.port)
    if not args.demo:
        (DATA / "session.json").write_text(json.dumps({"port": server.port, "key": server.key}))
    if args.no_window:
        print(server.url, flush=True)
        server.run()
        return
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PlugDrop.App")  # its own taskbar button
    window = Window(server)
    server.start()
    try:
        window.run()
    except Exception:
        logging.getLogger("plugdrop").exception("window")
        ctypes.windll.user32.MessageBoxW(None, f"The window could not be opened. Details are in {DATA / 'plugdrop.log'}", "PlugDrop", 0x10)
    finally:
        server.stop()
    logging.shutdown()
    os._exit(0)  # no thread left behind by a library may keep the program, and its files, in use


if __name__ == "__main__":
    main()
