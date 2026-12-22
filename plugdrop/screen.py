"""PlugDrop's side of the iPhone screen: starts the helper process, follows it, and passes the page's wishes on."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from contextlib import aclosing
from pathlib import Path

from . import webtalk
from .device import LOST, Phone
from .mirror import LINK

log = logging.getLogger("plugdrop.screen")
FIRST_IOS = 27
UNWATCHED = 20  # seconds the screen goes on being sent when nobody is looking
LET_GO = 25  # seconds the helper gets to end things properly on the phone
CALL_BACK = 60  # seconds the helper gets to start; antivirus programs like to look at it first
INPUTS = {"touch", "button", "key"}


class Screen:
    def __init__(self):
        self.state, self.detail = "off", ""
        self._port = self._plain_port = 0
        self._password = ""
        self._task: asyncio.Task | None = None
        self._watching, self._seen = 0, 0.0
        self._input: tuple | None = None
        self._turn = asyncio.Lock()

    def public(self) -> dict:
        return {"state": self.state, "detail": self.detail}

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self, phone: Phone) -> None:
        if self.running:
            return
        self.state, self.detail = "starting", ""
        self._task = asyncio.create_task(self._run(phone))

    async def stop(self) -> None:
        if self.running:
            self._task.cancel()
            await asyncio.wait({self._task})
        self.state, self.detail = "off", ""

    async def _run(self, phone: Phone) -> None:
        try:
            if int(phone.ios.split(".")[0] or 0) < FIRST_IOS:
                self.state = "old_ios"
            elif not await phone.developer_mode():
                await phone.offer_developer_mode()
                self.state = "developer_mode"
            else:
                await self._follow(phone.screen_command())
        except asyncio.CancelledError:
            raise
        except LOST as e:
            log.warning("starting the screen: %r", e)
            self.state = "lost"
        except Exception as e:
            log.exception("the screen helper")
            self.state, self.detail = "failed", str(e) or type(e).__name__

    async def _follow(self, command: list[str]) -> None:
        """Start the helper, and keep up with what it reports until it ends."""
        calls: asyncio.Queue = asyncio.Queue()
        server = await asyncio.start_server(lambda r, w: calls.put_nowait((r, w)), "127.0.0.1", 0)
        word = secrets.token_urlsafe(24)
        frozen = getattr(sys, "frozen", False)
        process = subprocess.Popen(
            [sys.executable, *([] if frozen else ["-m", "plugdrop"]), *command], creationflags=subprocess.CREATE_NO_WINDOW,
            cwd=None if frozen else Path(__file__).parent.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=os.environ | {LINK: f"{server.sockets[0].getsockname()[1]}:{word}"})
        writer, ended = None, False
        try:
            async with asyncio.timeout(CALL_BACK):
                while not writer:
                    try:
                        reader, caller = await asyncio.wait_for(calls.get(), 0.5)
                    except TimeoutError:
                        if process.poll() is not None:
                            raise RuntimeError(f"The screen helper closed unexpectedly ({process.returncode}).") from None
                        continue
                    if secrets.compare_digest(json.loads(await reader.readline() or b"{}").get("word", ""), word):
                        writer = caller
                    else:
                        caller.close()
            self._seen, line = time.monotonic(), asyncio.ensure_future(reader.readline())
            while not ended:
                await asyncio.wait({line}, timeout=1)
                if self._watching:
                    self._seen = time.monotonic()
                elif self.state == "on" and time.monotonic() - self._seen > UNWATCHED:
                    line.cancel()
                    self.state = "off"
                    break
                if not line.done():
                    continue
                if not (said := line.result()):
                    ended = True
                    if self.state not in ("off", "lost") and process.wait(5):
                        raise RuntimeError(f"The screen helper closed unexpectedly ({process.returncode}).")
                    break
                self._heard(json.loads(said))
                line = asyncio.ensure_future(reader.readline())
        except TimeoutError:
            raise RuntimeError("The screen helper didn't start.") from None
        finally:
            self._port = 0
            self._hang_up()
            server.close()
            if writer:
                writer.close()  # which tells the helper to finish
            await asyncio.shield(asyncio.to_thread(_finish, process, LET_GO if writer else 0))

    def _heard(self, message: dict) -> None:
        if message.get("state") == "on":
            self._port, self._plain_port, self._password = message["port"], message["plain_port"], message["password"]
            self._seen = time.monotonic()
        elif self.state == "on":
            self._port = 0
            if message["state"] not in ("off", "in_use"):
                log.warning("the screen ended: %s", message)
        self.state, self.detail = message["state"], message.get("detail", "")

    # -- what the page asks for ---------------------------------------------

    def _ready(self) -> int:
        if not self._port:
            raise NotShown()
        return self._port

    async def ask(self, method: str, path: str, body: bytes = b"") -> tuple[int, str, bytes]:
        async with asyncio.timeout(20):
            return await webtalk.request(self._ready(), self._password, method, path, body)

    async def watch(self, path: str, plain: bool = False) -> AsyncIterator[bytes]:
        """The picture or the sound, for as long as the page wants it."""
        port = self._ready()
        self._watching += 1
        try:
            async with aclosing(webtalk.stream(self._plain_port if plain else port, self._password, path)) as parts:
                async for part in parts:
                    yield part
        except OSError as e:
            log.info("%s ended: %r", path, e)
        finally:
            self._watching -= 1
            self._seen = time.monotonic()

    async def act(self, events: list[dict]) -> None:
        """Touches, keys and buttons, strictly one after the other."""
        async with self._turn:
            for event in events:
                (kind, value), = event.items()
                if kind not in INPUTS:
                    raise ValueError(f"unknown input {kind}")
                body = json.dumps(value).encode()
                for attempt in range(2):
                    try:
                        if not self._input:
                            self._input = await asyncio.open_connection("127.0.0.1", self._ready())
                        reader, writer = self._input
                        async with asyncio.timeout(5):
                            await webtalk.send(writer, self._port, self._password, "POST", f"/{kind}", body, keep=True)
                            _, headers = await webtalk.receive(reader)
                            async for _ in webtalk.content(reader, headers):
                                pass
                        break
                    except (OSError, asyncio.IncompleteReadError):
                        self._hang_up()
                        if attempt:
                            raise NotShown() from None

    def _hang_up(self) -> None:
        if self._input:
            self._input[1].close()
            self._input = None


class NotShown(Exception):
    def __init__(self):
        super().__init__("The iPhone's screen isn't being shown right now.")


def _finish(process: subprocess.Popen, seconds: float) -> None:
    try:
        process.wait(seconds)
    except subprocess.TimeoutExpired:
        log.warning("the screen helper had to be stopped")
        process.kill()
        process.wait(5)
