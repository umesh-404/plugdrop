"""A simulated iPhone screen: real HEVC video of a drawn Home Screen that reacts to touches, buttons and keys.

It answers like the screen service of pymobiledevice3, so that everything on PlugDrop's side is the real thing.
"""

import asyncio
import base64
import json
import math
import random
import secrets
import time

import av
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from pymobiledevice3.remote.core_device.screen_stream import hevc_codec_string_from_sps, hevc_decoder_configuration_record

from plugdrop import mirror, webtalk
from tests.fakephone import scene

WIDTH, HEIGHT = 632, 1376
PADDED = 1392  # like the phone's encoder, which rounds the height up and leaves a dark strip
APPS = [("Mail", "#2f7cf6"), ("Calendar", "#ffffff"), ("Photos", "#f5f5f7"), ("Camera", "#c9c9ce"), ("Maps", "#58c472"), ("Clock", "#111114"),
        ("Weather", "#4aa5f0"), ("Notes", "#ffd54a"), ("Stocks", "#1c1c1e"), ("Books", "#ff9330"), ("Podcasts", "#a653e0"), ("TV", "#101012"),
        ("Health", "#ffffff"), ("Home", "#ffb340"), ("Wallet", "#26262a"), ("Settings", "#8e8e93")]
DOCK = [("Phone", "#34c759"), ("Browser", "#e9f1ff"), ("Messages", "#30d158"), ("Music", "#fa3c55")]
KEYS = {0x04 + n: chr(97 + n) for n in range(26)} | {0x2C: " "}


def font(size, bold=False):
    return ImageFont.truetype("segoeuib.ttf" if bold else "segoeui.ttf", size)


class Picture:
    """What is on the simulated screen."""

    def __init__(self):
        wall = scene(random.Random(4), WIDTH, HEIGHT, 0.62).filter(ImageFilter.GaussianBlur(3))
        self.wall, self.app, self.touch, self.typed, self.locked, self.clipboard = wall, None, None, "", False, "From the iPhone"
        self.log = []

    @staticmethod
    def spots():
        for n, app in enumerate(APPS):
            yield app, 50 + n % 4 * 144, 160 + n // 4 * 170
        for n, app in enumerate(DOCK):
            yield app, 50 + n * 144, HEIGHT - 170

    def draw(self) -> Image.Image:
        if self.locked:
            return Image.new("RGB", (WIDTH, HEIGHT), "black")
        im = self.wall.copy() if not self.app else Image.new("RGB", (WIDTH, HEIGHT), "#f2f2f7")
        d = ImageDraw.Draw(im, "RGBA")
        ink = "black" if self.app else "white"
        d.text((74, 26), "9:41", font=font(32, True), fill=ink)
        d.rounded_rectangle((220, 22, 412, 76), 27, fill="black")
        d.rounded_rectangle((528, 38, 574, 60), 7, fill=ink)
        if self.app:
            d.text((36, 120), self.app[0], font=font(56, True), fill="black")
            d.rounded_rectangle((32, 220, WIDTH - 32, 330), 26, fill="white")
            d.text((60, 250), self.typed or "Type something", font=font(32), fill="black" if self.typed else "#9a9aa0")
        else:
            d.rounded_rectangle((22, HEIGHT - 198, WIDTH - 22, HEIGHT - 24), 62, fill=(255, 255, 255, 80))
            for (name, colour), x, y in self.spots():
                d.rounded_rectangle((x, y, x + 100, y + 100), 25, fill=colour)
                light = sum(int(colour[i:i + 2], 16) for i in (1, 3, 5)) > 560
                d.text((x + 50, y + 50), name[0], font=font(48, True), fill="#3a3a3c" if light else "white", anchor="mm")
                if y < HEIGHT - 200:
                    d.text((x + 50, y + 122), name, font=font(20, True), fill="white", anchor="mm")
        d.rounded_rectangle((WIDTH / 2 - 108, HEIGHT - 16, WIDTH / 2 + 108, HEIGHT - 8), 4, fill=ink)
        if self.touch:
            x, y = self.touch
            d.ellipse((x - 34, y - 34, x + 34, y + 34), fill=(120, 120, 128, 120))
        return im

    def act(self, kind: str, value: dict) -> None:
        self.log.append([kind, value])
        if kind == "touch":
            x, y = value["x"] / 65535 * WIDTH, value["y"] / 65535 * HEIGHT
            self.touch = None if value["type"] == "release" else (x, y)
            if value["type"] == "release" and not self.app:
                self.app = next((a for a, left, top in self.spots() if left <= x <= left + 100 and top <= y <= top + 100), None)
        elif kind == "button":
            if value["name"] == "home" and value.get("state", "press") != "up":
                self.app, self.typed = None, ""
            if value["name"] == "lock" and value.get("state", "press") != "up":
                self.locked = not self.locked
        elif kind == "key":
            if 0x19 in value["usages"] and 0xE3 in value["usages"]:
                self.typed += self.clipboard
            elif not {0xE3, 0xE7} & set(value["usages"]):
                self.typed += "".join(KEYS.get(u, "") for u in value["usages"][-1:])


class FakeScreenServer:
    def __init__(self, port, password):
        self.port, self.password, self.picture = port, password, Picture()
        self.viewers: dict[asyncio.Queue, bool] = {}
        self.changed, self.key_wanted, self.rotation, self.sets = asyncio.Event(), True, 0, {}
        self.first, self.turned = None, 0

    async def serve(self):
        server = await asyncio.start_server(self.answer, "127.0.0.1", self.port)
        try:
            await self.film()
        finally:
            server.close()

    async def film(self):
        encoder = None
        for n in range(1 << 30):
            if encoder is None:
                encoder = av.CodecContext.create("libx265", "w")
                encoder.width, encoder.height, encoder.pix_fmt, encoder.framerate = WIDTH, PADDED, "yuv420p", 60
                encoder.options = {"preset": "ultrafast", "tune": "zerolatency", "forced-idr": "1", "x265-params": "repeat-headers=1:bframes=0:keyint=9999:log-level=none"}
            self.changed.clear()
            im = Image.new("RGB", (WIDTH, PADDED), "black")
            im.paste(self.picture.draw(), (0, 0))
            frame = av.VideoFrame.from_image(im)
            frame.pts, key = n, self.key_wanted
            frame.pict_type = av.video.frame.PictureType.I if key else av.video.frame.PictureType.NONE
            self.key_wanted = False
            for packet in await asyncio.to_thread(lambda: encoder.encode(frame.reformat(format="yuv420p"))):
                self.send(bytes(packet), packet.is_keyframe)
            try:
                await asyncio.wait_for(self.changed.wait(), 0.5)
            except TimeoutError:
                pass
            await asyncio.sleep(1 / 60)

    def send(self, data, key):
        parts = [p.rstrip(b"\0") if i else p for i, p in enumerate(data.replace(b"\0\0\0\1", b"\0\0\1").split(b"\0\0\1"))][1:]
        for part in parts:
            self.sets[part[0] >> 1 & 63] = part
        message = webtalk.message(0 if key else 1, b"".join(len(p).to_bytes(4, "big") + p for p in parts))
        for queue, started in self.viewers.items():
            if key or started:
                self.viewers[queue] = True
                queue.put_nowait(message)

    async def answer(self, reader, writer):
        try:
            while line := await reader.readline():
                method, path, _ = line.decode().split()
                headers = {}
                while (line := (await reader.readline()).decode()).strip():
                    name, _, value = line.partition(":")
                    headers[name.lower()] = value.strip()
                body = await reader.readexactly(int(headers.get("content-length", 0)))
                if headers.get("authorization") != webtalk.login(self.password):
                    writer.write(b"HTTP/1.1 401 No\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    return
                if path in ("/stream.bin", "/audio.bin"):
                    writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
                    await (self.stream if path == "/stream.bin" else self.sound)(writer)
                    return
                status, kind, content = self.respond(method, path, body)
                writer.write(f"HTTP/1.1 {status} X\r\nContent-Type: {kind}\r\nContent-Length: {len(content)}\r\n\r\n".encode() + content)
                await writer.drain()
                if headers.get("connection") == "close":
                    return
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    def respond(self, method, path, body):
        if path in ("/touch", "/button", "/key"):
            self.picture.act(path[1:], json.loads(body))
            self.changed.set()
            return 200, "text/plain", b"ok"
        if path == "/codec":
            if not {32, 33, 34} <= self.sets.keys():
                return 503, "text/plain", b""
            record = hevc_decoder_configuration_record(self.sets[32], self.sets[33], self.sets[34])
            return 200, "application/json", json.dumps({
                "codec": hevc_codec_string_from_sps(self.sets[33]), "description": base64.b64encode(record).decode(),
                "display": {"width": WIDTH, "height": HEIGHT, "rotation": self.rotation}}).encode()
        if path in ("/pli", "/restart"):
            self.key_wanted = True
            self.changed.set()
            return 202, "text/plain", b"ok"
        if path == "/rotate":
            self.rotation = (self.rotation + (-90 if json.loads(body)["direction"] == "left" else 90)) % 360
            for queue in self.viewers:
                queue.put_nowait(webtalk.message(4, json.dumps({"rotation": self.rotation}).encode()))
            return 200, "application/json", b'{"currentDeviceOrientation": "landscapeLeft"}'
        if path == "/clipboard":
            if method == "POST":
                self.picture.clipboard = json.loads(body)["text"]
                return 200, "application/json", b'{"ok":true}'
            return 200, "application/json", json.dumps({
                "text": self.picture.clipboard, "image": None,
                "app": self.picture.app and self.picture.app[0], "typed": self.picture.typed, "log": self.picture.log[-400:]}).encode()  # for tests
        return 404, "text/plain", b""

    async def stream(self, writer):
        queue = asyncio.Queue()
        self.viewers[queue], self.key_wanted = False, True
        self.changed.set()
        try:
            while True:
                data = await queue.get()
                writer.write(b"%x\r\n" % len(data) + data + b"\r\n")
                await writer.drain()
        finally:
            del self.viewers[queue]

    async def sound(self, writer):
        """A quiet, steady tone."""
        start, n = time.monotonic(), 0
        while True:
            samples = b"".join(int(1500 * math.sin((n * 480 + i) * math.tau * 440 / 48000)).to_bytes(2, "little", signed=True) * 2 for i in range(480))
            data = len(samples).to_bytes(4, "big") + samples
            writer.write(b"%x\r\n" % len(data) + data + b"\r\n")
            await writer.drain()
            n += 1
            await asyncio.sleep(max(0, start + n / 100 - time.monotonic()))


async def source(report):
    port, password = mirror.free_port(), secrets.token_urlsafe(16)
    await mirror.show(FakeScreenServer(port, password).serve(), port, password, report)
