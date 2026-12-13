"""FastLane against a small server that answers real AFC packets, and sometimes misbehaves."""

import asyncio
import hashlib
import os
import socket
import struct
import threading

import pytest
from pymobiledevice3.exceptions import AfcException, AfcFileNotFoundError

from plugdrop import copying, fastlane
from plugdrop.fastlane import HEADER, MAGIC, FastLane, Part

FILES = {"/big.mov": os.urandom(21_000_003), "/small.jpg": os.urandom(5000), "/empty.txt": b"", "/exact.bin": os.urandom(8 << 20)}


class AfcServer:
    def __init__(self):
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.hang_up_after = None  # bytes
        self.shorten = False
        self.open_files = 0
        self.operations = set()
        threading.Thread(target=self._accept, daemon=True).start()

    def lane(self) -> FastLane:
        return FastLane(socket.create_connection(self.listener.getsockname()))

    def _accept(self):
        while True:
            client, _ = self.listener.accept()
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client):
        stream, handles, sent = client.makefile("rb"), {}, 0
        with client:
            while head := stream.read(HEADER.size):
                _, length, _, number, operation = HEADER.unpack(head)
                body = stream.read(length - HEADER.size)
                self.operations.add(operation)
                kind, data = fastlane.STATUS, struct.pack("<Q", 0)
                if operation == fastlane.OPEN:
                    assert struct.unpack_from("<Q", body)[0] == fastlane.READ_ONLY
                    name = body[8:].rstrip(b"\0").decode()
                    if name in FILES:
                        handle = number + 100
                        handles[handle] = FILES[name]
                        self.open_files += 1
                        kind, data = fastlane.OPENED, struct.pack("<Q", handle)
                    else:
                        data = struct.pack("<Q", 8)
                elif operation == fastlane.CLOSE:
                    handles.pop(struct.unpack("<Q", body)[0])
                    self.open_files -= 1
                elif operation == fastlane.READ_AT:
                    handle, size, offset = struct.unpack("<QQQ", body)
                    kind, data = fastlane.DATA, handles[handle][offset:offset + size]
                    if self.shorten:
                        data = data[:-1]
                sent += len(data)
                if self.hang_up_after and sent > self.hang_up_after:
                    return
                client.sendall(HEADER.pack(MAGIC, HEADER.size + len(data), HEADER.size + len(data), number, kind) + data)


@pytest.fixture
def phone():
    return AfcServer()


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


def test_files_arrive_intact(phone, tmp_path):
    async def go():
        lane, progress = phone.lane(), []
        await lane.check("/small.jpg", FILES["/small.jpg"][:12])
        with pytest.raises(RuntimeError):
            await lane.check("/small.jpg", b"something else")
        for n, (name, data) in enumerate(FILES.items()):
            digest = await lane.download(name, len(data), Part(tmp_path / str(n)), progress.append)
            assert (tmp_path / str(n)).read_bytes() == data
            assert digest == hashlib.sha1(data).digest()
        await asyncio.sleep(0)
        assert sum(progress) == sum(map(len, FILES.values()))
        await lane.close()

    run(go())
    assert phone.open_files == 0
    assert phone.operations == {fastlane.OPEN, fastlane.CLOSE, fastlane.READ_AT}, "it must never send anything else"


def test_the_lane_survives_errors_and_stops(phone, tmp_path):
    big, small = FILES["/big.mov"], FILES["/small.jpg"]

    async def go():
        lane = phone.lane()
        with pytest.raises(AfcFileNotFoundError):
            await lane.download("/gone.jpg", 10, Part(tmp_path / "a"))
        with pytest.raises(copying.Cancelled):
            await copying.download(lane, "/big.mov", len(big), Part(tmp_path / "b"), stopped=lambda: True)
        phone.shorten = True
        with pytest.raises(AfcException):
            await lane.download("/big.mov", len(big), Part(tmp_path / "c"))
        phone.shorten = False
        task = asyncio.create_task(lane.download("/big.mov", len(big), Part(tmp_path / "d")))
        await asyncio.sleep(0.002)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        (tmp_path / "d").unlink(missing_ok=True)  # only possible if the thread has let go of it
        await lane.download("/small.jpg", len(small), Part(tmp_path / "e"))
        assert (tmp_path / "e").read_bytes() == small
        await lane.close()

    run(go())
    assert phone.open_files == 0


def test_a_pulled_cable_is_a_connection_error(phone, tmp_path):
    phone.hang_up_after = 9_000_000

    async def go():
        lane = phone.lane()
        with pytest.raises(ConnectionError):
            await lane.download("/big.mov", len(FILES["/big.mov"]), Part(tmp_path / "a"))
        with pytest.raises(ConnectionError):
            await lane.download("/small.jpg", 5000, Part(tmp_path / "b"))
        await lane.close()

    run(go())


def test_a_file_carries_on_over_a_new_connection(phone, tmp_path):
    data, seen, part = FILES["/big.mov"], [], Part(tmp_path / "a")

    async def go():
        phone.hang_up_after = 9_000_000
        lane = phone.lane()
        with pytest.raises(ConnectionError):
            await lane.download("/big.mov", len(data), part, seen.append)
        await lane.close()
        first, phone.hang_up_after = part.done, None
        assert 0 < first < len(data) and first % fastlane.CHUNK == 0
        lane = phone.lane()
        digest = await lane.download("/big.mov", len(data), part, seen.append)
        await asyncio.sleep(0)
        await lane.close()
        assert digest == hashlib.sha1(data).digest() and (tmp_path / "a").read_bytes() == data
        assert sum(seen) == len(data), "nothing is fetched twice"

    run(go())


def test_closing_wakes_a_waiting_lane(tmp_path):
    silent = socket.create_server(("127.0.0.1", 0))

    async def go():
        lane = FastLane(socket.create_connection(silent.getsockname()))
        task = asyncio.create_task(lane.download("/x", 5, Part(tmp_path / "x")))
        await asyncio.sleep(0.1)
        await lane.close()
        with pytest.raises(ConnectionError):
            await task

    run(go())
