"""The helper process that shows and controls the iPhone's screen.

It runs apart from the rest: the private network to the phone can exist only once per process, and neither its work
nor a crash may get in the way of a copy. It talks to PlugDrop over a local connection, one JSON message per line,
and ends as soon as that connection does.

What it uses is Apple's own route for developers: a network over the cable (iOS 17 and later), Apple's developer
image on the phone, and the screen service in it (iOS 27 and later).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import socket
from collections.abc import Awaitable, Callable
from pathlib import Path

log = logging.getLogger("plugdrop.mirror")
LINK = "PLUGDROP_SCREEN"  # environment variable: where PlugDrop listens, and the word that proves who is calling
Report = Callable[..., None]


class Trouble(Exception):
    """Something the user can do something about. `state` tells the interface which help to show."""

    def __init__(self, state: str, detail: str = ""):
        super().__init__(detail or state)
        self.state, self.detail = state, detail


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def run(source: Callable[[Report], Awaitable[None]]) -> None:
    """Show the screen until PlugDrop hangs up or the phone does."""
    port, word = os.environ.pop(LINK).split(":")
    reader, writer = await asyncio.open_connection("127.0.0.1", int(port))

    def report(**message) -> None:
        writer.write(json.dumps(message).encode() + b"\n")

    report(word=word)
    work, hung_up = asyncio.create_task(source(report)), asyncio.create_task(reader.read())
    await asyncio.wait({work, hung_up}, return_when=asyncio.FIRST_COMPLETED)
    if not work.done():
        work.cancel()
    try:
        await work
        report(state="off")
    except asyncio.CancelledError:
        report(state="off")
    except Exception as e:
        trouble = e if isinstance(e, Trouble) else explain(e)
        log.warning("the screen can't be shown (%s): %r", trouble.state, e, exc_info=trouble.state == "failed")
        report(state=trouble.state, detail=trouble.detail)
    try:
        await writer.drain()
        writer.close()
        await writer.wait_closed()
    except OSError:
        pass
    hung_up.cancel()


def explain(error: Exception) -> Trouble:
    import requests
    from pymobiledevice3 import exceptions as ex

    from .device import LOST

    if isinstance(error, ex.CoreDeviceError) and getattr(error, "code", None) == 9022:
        return Trouble("in_use")
    if isinstance(error, ex.DeveloperModeIsNotEnabledError):
        return Trouble("developer_mode")
    if isinstance(error, (ex.DeviceVersionNotSupportedError, ex.DeviceFeatureNotSupportedError)):
        return Trouble("old_ios")
    if isinstance(error, ex.PasswordRequiredError) or "locked" in str(error).lower():
        return Trouble("locked")
    if isinstance(error, requests.RequestException):
        return Trouble("no_internet")
    if isinstance(error, (*LOST, TimeoutError)):
        return Trouble("lost")
    return Trouble("failed", str(error) or type(error).__name__)


def iphone(udid: str, data: Path) -> Callable[[Report], Awaitable[None]]:
    """The screen of a real iPhone."""

    async def source(report: Report) -> None:
        from pymobiledevice3.exceptions import AlreadyMountedError, InvalidServiceError
        from pymobiledevice3.remote.core_device.display_service import DisplayService
        from pymobiledevice3.remote.core_device.screen_stream import ScreenStreamServer
        from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel
        from pymobiledevice3.services import cryptexd

        cryptexd.get_home_folder = lambda: data  # keep the download with PlugDrop's other files
        for attempt in range(2):
            tunnel = UserspaceRsdTunnel(serial=udid, autopair=False, remotepairing_fallback=False)
            async with asyncio.timeout(30):
                rsd = await tunnel.aopen()
            try:
                if not await rsd.get_developer_mode_status():
                    raise Trouble("developer_mode")
                try:
                    rsd.get_service_port(DisplayService.SERVICE_NAME)
                except InvalidServiceError:
                    if attempt:
                        raise
                    report(state="downloading")
                    await asyncio.to_thread(cryptexd.fetch_cryptex_ddi)
                    report(state="preparing")
                    try:
                        async with asyncio.timeout(180), cryptexd.CryptexdService(rsd) as service:
                            await service.auto_install_ddi()
                    except AlreadyMountedError:
                        pass
                    report(state="starting")
                    continue  # the phone names its new services only to a new connection
                port, password = free_port(), secrets.token_urlsafe(24)
                server = ScreenStreamServer(rsd, bind="127.0.0.1", http_port=port, password=password)
                await show(server.serve(), port, password, report)
                return
            finally:
                try:
                    async with asyncio.timeout(5):
                        await tunnel.aclose()
                except Exception as e:
                    log.info("closing the connection: %r", e)

    return source


def check() -> str:
    """Try the parts that are otherwise first needed with a phone in Developer Mode. Empty if all is well."""
    import traceback

    try:
        import av
        from pymobiledevice3.remote.core_device.display_service import DisplayService  # noqa: F401
        from pymobiledevice3.remote.core_device.screen_stream import ScreenStreamServer  # noqa: F401
        from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel  # noqa: F401
        from pymobiledevice3.restore.tss import TSSRequest  # noqa: F401
        from pymobiledevice3.services import cryptexd  # noqa: F401

        from .recode import Converter

        encoder = av.CodecContext.create("libx265", "w")
        encoder.width, encoder.height, encoder.pix_fmt, encoder.framerate = 640, 1392, "yuv420p", 60
        encoder.options = {"preset": "ultrafast", "tune": "zerolatency", "x265-params": "log-level=none"}
        frame = av.VideoFrame(640, 1392, "yuv420p")
        frame.pts = 0
        units = b"".join(bytes(p) for p in [*encoder.encode(frame), *encoder.encode(None)]).replace(b"\0\0\0\1", b"\0\0\1").split(b"\0\0\1")[1:]
        pictures = Converter().convert(b"".join(len(u).to_bytes(4, "big") + u for u in units), True)
        return "" if pictures and pictures[0][0] else "the video converter gave no picture"
    except Exception:
        return traceback.format_exc()


async def show(serving: Awaitable[None], port: int, password: str, report: Report) -> None:
    """Run the screen server, and tell PlugDrop as soon as it answers."""
    task = asyncio.ensure_future(serving)
    plain = None
    try:
        while not task.done():
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.close()
                break
            except OSError:
                await asyncio.sleep(0.1)
        else:
            return await task
        from .recode import Recoder

        plain = Recoder(port, password)
        report(state="on", port=port, password=password, plain_port=await plain.start())
        await task
    finally:
        if plain:
            plain.stop()
        if not task.done():  # it ends its streams on the phone before it returns
            task.cancel()
            await asyncio.wait({task}, timeout=20)
