"""A copy must outlive its connection: the iPhone may be unplugged, or a connection may simply break."""

import asyncio
import os
import socket
import threading
import time

import httpx
import pytest

from plugdrop import fastlane, server, transfer
from plugdrop.device import RealPhone, Turns, _quietly_close
from plugdrop.files import Place
from tests.fakephone import Builder, FakeAfc, FakePhone
from tests.test_plugdrop import run, tree

VLC = Place("org.videolan.vlc-ios")


@pytest.fixture
def b(tmp_path):
    return Builder(tmp_path / "phone")


def plugged(root, state_of):
    """Connects to a new FakePhone each time, as plugging in again does."""
    async def connect():
        if state_of["unplugged"]:
            raise server.PhoneProblem("no_phone")
        state_of["phones"].append(FakePhone(root))
        return state_of["phones"][-1]
    return connect


async def until(test, seconds=20):
    end = time.monotonic() + seconds
    while not test():
        assert time.monotonic() < end, "took too long"
        await asyncio.sleep(0.01)


async def start(root):
    cable = {"unplugged": False, "phones": []}
    state = server.State(connect=plugged(root, cable))
    loop = asyncio.create_task(state.run())
    await until(lambda: state.status == "ready")
    return cable, state, loop


def test_unplugged_and_plugged_in_again(b, tmp_path):
    for n in range(12):
        b.photo(f"IMG_{n}.JPG", os.urandom(5_000_000), created=n)
    root = b.finish().root

    async def go():
        cable, state, loop = await start(root)
        phone = state.phone
        phone.faults.disconnect_after = 32_000_000
        job = transfer.Job("t", str(tmp_path / "out"))
        state.start(job, transfer.copy_photos(phone, state.library, job, [(None, list(state.library.assets))], transfer.PhotoOptions(layout="flat")))
        cable["unplugged"] = True
        await until(lambda: job.state == "reconnecting")
        assert job.active and state.busy
        await until(lambda: state.phone is None)
        cable["unplugged"] = False
        state._recheck.set()
        await asyncio.gather(*state.tasks)
        loop.cancel()
        return job, cable

    job, cable = run(go())
    assert (job.state, job.files_done, job.copied, job.verified, job.failures) == ("done", 12, 12, 12, [])
    assert job.bytes_done == job.bytes_total and len(cable["phones"]) == 2
    out = tree(tmp_path / "out")
    assert out == {f"IMG_{n}.JPG": (root / f"media/DCIM/100APPLE/IMG_{n}.JPG").read_bytes() for n in range(12)}


def test_stop_works_while_waiting_for_the_iphone(b, tmp_path):
    for n in range(6):
        b.photo(f"IMG_{n}.JPG", os.urandom(5_000_000), created=n)
    root = b.finish().root

    async def go():
        cable, state, loop = await start(root)
        state.phone.faults.disconnect_after, cable["unplugged"] = 8_000_000, True
        job = transfer.Job("t", str(tmp_path / "out"))
        state.start(job, transfer.copy_photos(state.phone, state.library, job, [(None, list(state.library.assets))], transfer.PhotoOptions(layout="flat")))
        await until(lambda: job.state == "reconnecting")
        job.stop = True
        await asyncio.gather(*state.tasks)
        loop.cancel()
        return job

    job = run(go())
    assert job.state == "cancelled"
    assert all(not name.endswith(".part") for name in tree(tmp_path / "out"))


def test_app_files_survive_too(b, tmp_path):
    phone = b.finish()
    docs = phone.root / "apps" / VLC.id / "Documents" / "Trip"
    docs.mkdir()
    for n in range(8):
        (docs / f"{n}.mov").write_bytes(os.urandom(4_500_000))
    expected = {f"Trip/{f.name}": f.read_bytes() for f in docs.iterdir()}

    async def go():
        cable, state, loop = await start(phone.root)
        state.phone.faults.disconnect_after = 15_000_000
        job = transfer.Job("t", str(tmp_path / "out"))
        state.start(job, transfer.copy_files(state.phone, job, VLC, ["Trip"]))
        await asyncio.gather(*state.tasks)
        loop.cancel()
        return job

    job = run(go())
    assert (job.state, job.files_done, job.files_total, job.copied) == ("done", 8, 8, 8)
    assert job.bytes_done == job.bytes_total and tree(tmp_path / "out") == expected


def test_one_broken_connection_is_repaired_without_starting_over(b, tmp_path, monkeypatch):
    for n in range(10):
        b.photo(f"IMG_{n}.JPG", os.urandom(3_000_000), created=n)
    root, broken = b.finish().root, []
    real = transfer.pull

    async def pull(*args):
        if len(broken) < 3 and args[2].endswith("IMG_4.JPG"):
            broken.append(1)
            raise ConnectionError("The iPhone stopped answering.")
        return await real(*args)

    monkeypatch.setattr(transfer, "pull", pull)

    async def go():
        cable, state, loop = await start(root)
        phone, job = state.phone, transfer.Job("t", str(tmp_path / "out"))
        state.start(job, transfer.copy_photos(phone, state.library, job, [(None, list(state.library.assets))], transfer.PhotoOptions(layout="flat")))
        await asyncio.gather(*state.tasks)
        loop.cancel()
        assert state.phone is phone and len(cable["phones"]) == 1, "the iPhone itself was fine"
        return job

    job = run(go())
    assert (job.state, job.copied, job.already_there, job.files_done) == ("done", 10, 0, 10) and len(broken) == 3


def test_a_connection_that_never_works_is_reported(b, tmp_path, monkeypatch):
    b.photo("IMG_1.JPG", b"x" * 1000)
    root = b.finish().root

    async def pull(*args):
        raise ConnectionError("The iPhone stopped answering.")

    monkeypatch.setattr(transfer, "pull", pull)

    async def go():
        _, state, loop = await start(root)
        job = transfer.Job("t", str(tmp_path / "out"))
        state.start(job, transfer.copy_photos(state.phone, state.library, job, [(None, list(state.library.assets))], transfer.PhotoOptions(layout="flat")))
        await asyncio.gather(*state.tasks)
        loop.cancel()
        return job

    assert run(go()).state == "failed"


def test_small_requests_failing_leave_a_copy_alone(b, tmp_path):
    """What happened on 13 December 2026: an unlucky request for the app list ended a copy of 139 photos."""
    for n in range(6):
        b.photo(f"IMG_{n}.JPG", os.urandom(8_000_000), created=n)
    root = b.finish().root

    async def go():
        _, state, loop = await start(root)
        phone = state.phone
        phone.faults.slow = 0.002

        async def no():
            return False

        async def refuse():
            raise ConnectionResetError("only this connection")

        phone.repair, phone.apps = no, refuse
        job = transfer.Job("t", str(tmp_path / "out"))
        state.start(job, transfer.copy_photos(phone, state.library, job, [(None, list(state.library.assets))], transfer.PhotoOptions()))
        await asyncio.sleep(0.05)
        app = server.build(state, "k", 1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:1", cookies={server.COOKIE: "k"}) as http:
            assert (await http.get("/api/apps")).status_code == 503
        assert state.phone is phone
        await asyncio.gather(*state.tasks)
        loop.cancel()
        return job

    job = run(go())
    assert (job.state, job.files_done) == ("done", 6)


def test_a_waiting_lane_is_patient_while_another_receives(monkeypatch):
    """The iPhone can serve one connection exclusively for minutes. That is no reason to give up on the others."""
    monkeypatch.setattr(fastlane, "SILENCE", 1.0)
    silent = socket.create_server(("127.0.0.1", 0))
    pulse = fastlane.Pulse()
    lane = fastlane.FastLane(socket.create_connection(silent.getsockname()), pulse)
    stop = threading.Event()

    def other_lane_receives():
        while not stop.wait(0.1):
            pulse.last = time.monotonic()

    threading.Thread(target=other_lane_receives).start()

    async def go():
        waiting = asyncio.create_task(lane.check("/x", b"x"))
        await asyncio.sleep(2.5)
        assert not waiting.done()
        stop.set()
        with pytest.raises(ConnectionError):
            await waiting
        assert lane.broken
        await lane.close()

    try:
        run(go())
    finally:
        stop.set()
        silent.close()


def test_a_big_file_goes_on_where_it_was(b, tmp_path, monkeypatch):
    data = os.urandom(60_000_000)
    b.photo("IMG_1.MOV", data, ZKIND=1)
    root, reads, shown = b.finish().root, [], set()
    real = FakeAfc.pread

    async def pread(self, handle, size, offset):
        got = await real(self, handle, size, offset)
        if self._open[handle].name.endswith(".MOV"):
            reads.append(len(got))
        return got

    monkeypatch.setattr(FakeAfc, "pread", pread)

    async def go():
        cable, state, loop = await start(root)
        state.phone.faults.disconnect_after = 33_000_000
        job = transfer.Job("t", str(tmp_path / "out"))
        state.start(job, transfer.copy_photos(state.phone, state.library, job, [(None, list(state.library.assets))], transfer.PhotoOptions(layout="flat")))
        lowest = 0
        while job.active:
            shown.add(job.state)
            assert job.bytes_done >= lowest, "the progress never falls back"
            lowest = job.bytes_done
            await asyncio.sleep(0.002)
        await asyncio.gather(*state.tasks)
        loop.cancel()
        return job, cable

    job, cable = run(go())
    assert (job.state, job.files_done, job.verified, job.bytes_done) == ("done", 1, 1, len(data)) and len(cable["phones"]) == 2
    assert tree(tmp_path / "out") == {"IMG_1.MOV": data}
    assert sum(reads) < len(data) + 4 * (4 << 20) + 1, "only what was under way is fetched again"
    assert "reconnecting" not in shown, "a brief interruption is not worth a message"


def test_a_playing_video_survives(b):
    data = os.urandom(12_000_000)
    b.photo("IMG_1.MOV", data, ZKIND=1)
    root = b.finish().root

    async def go():
        cable, state, loop = await start(root)
        state.phone.faults.disconnect_after = 5_000_000
        app = server.build(state, "k", 1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:1", cookies={server.COOKIE: "k"}, timeout=20) as http:
            reply = await http.get(f"/api/video/{next(iter(state.library.assets))}", headers={"range": "bytes=1000-11000000"})
        loop.cancel()
        assert reply.status_code == 206 and reply.content == data[1000:11_000_001] and len(cable["phones"]) == 2

    run(go())


def test_stop_does_not_wait_for_another_copys_big_file():
    phone = object.__new__(RealPhone)
    phone._lanes, phone._slow, phone._big = ["lane 0", "lane 1", "lane 2", "lane 3"], True, asyncio.Lock()

    async def go():
        async with phone.reader(0, 1 << 30) as first:
            assert first == "lane 0"
            begun = time.monotonic()
            async with phone.reader(1, 1 << 30, lambda: time.monotonic() > begun + 0.3) as second:
                assert second is None and time.monotonic() < begun + 1
            async with phone.reader(1, 1000) as small:
                assert small == "lane 2", "small files do not wait"
            waiting = asyncio.ensure_future(phone.reader(2, 1 << 30).__aenter__())
            await asyncio.sleep(0.15)
            assert not waiting.done()
        assert await asyncio.wait_for(waiting, 1) == "lane 0"
        assert phone._big.locked()

    run(go())


def photos(b, count, size=3_000_000):
    for n in range(count):
        b.photo(f"IMG_{n}.JPG", os.urandom(size), created=n)
    return b.finish().root


def copy_all(state, dest, ids=None):
    job = transfer.Job("t", str(dest))
    state.start(job, transfer.copy_photos(state.phone, state.library, job, [(None, ids or list(state.library.assets))], transfer.PhotoOptions(layout="flat")))
    return job


def test_copied_photos_stay_remembered_after_a_reconnection(b, tmp_path):
    root = photos(b, 8)

    async def go():
        cable = {"unplugged": False, "phones": []}
        state = server.State(connect=plugged(root, cable), data=tmp_path)
        loop = asyncio.create_task(state.run())
        await until(lambda: state.status == "ready")
        ids = list(state.library.assets)
        state.phone.faults.disconnect_after = 9_000_000
        for some in (ids[:7], ids[7:]):
            await until(lambda: state.status == "ready")
            copy_all(state, tmp_path / "out", some)
            await asyncio.gather(*state.tasks)
        loop.cancel()
        assert len(cable["phones"]) == 2 and state.history.ids == set(ids)
        assert server.History(tmp_path, state.phone.udid).ids == set(ids), "and on disk"

    run(go())


def test_a_full_disk_is_never_hidden_by_a_lost_connection(b, tmp_path, monkeypatch):
    root, real = photos(b, 8), transfer.pull

    async def pull(*args):
        if args[2].endswith("IMG_1.JPG"):
            await asyncio.sleep(0.05)
            raise ConnectionError("The iPhone stopped answering.")
        if args[2].endswith("IMG_2.JPG"):
            await asyncio.sleep(0.1)
            raise OSError(28, "No space left on device")
        return await real(*args)

    monkeypatch.setattr(transfer, "pull", pull)

    async def go():
        _, state, loop = await start(root)
        job = copy_all(state, tmp_path / "out")
        await asyncio.gather(*state.tasks)
        loop.cancel()
        assert (job.state, job.message) == ("failed", "The disk is full.")

    run(go())


def test_done_means_complete(b, tmp_path, monkeypatch):
    root = photos(b, 3)
    real = transfer._copy

    async def forgetful(phone, job, *args):
        done = job.files_done
        result = await real(phone, job, *args)
        if args[1].endswith("IMG_1.JPG"):
            job.files_done = done
        return result

    monkeypatch.setattr(transfer, "_copy", forgetful)

    async def go():
        _, state, loop = await start(root)
        job = copy_all(state, tmp_path / "out")
        await asyncio.gather(*state.tasks)
        loop.cancel()
        assert job.state == "failed" and "files arrived" in job.message

    run(go())


@pytest.mark.parametrize("no_hash", [False, True])
def test_files_with_one_name_keep_their_own_unfinished_parts(b, tmp_path, no_hash):
    docs, data = b.root / "apps" / VLC.id / "Documents", {}
    for folder in "ab":
        (docs / folder).mkdir()
        data[folder] = os.urandom(24_000_000)
        (docs / folder / "Clip.mov").write_bytes(data[folder])
    root = b.finish().root

    async def go():
        cable, state, loop = await start(root)
        state.phone.faults.disconnect_after, state.phone.faults.no_hash = 24_000_000, no_hash
        job = transfer.Job("t", str(tmp_path / "out"))
        state.start(job, transfer.copy_files(state.phone, job, VLC, ["a/Clip.mov", "b/Clip.mov"]))
        await asyncio.gather(*state.tasks)
        loop.cancel()
        assert len(cable["phones"]) == 2
        return job

    job = run(go())
    assert (job.state, job.files_done, job.bytes_done) == ("done", 2, job.bytes_total)
    out = tree(tmp_path / "out")
    assert set(out) == {"Clip.mov", "Clip 2.mov"} and set(out.values()) == set(data.values())


def test_the_next_paste_leaves_the_last_one_alone(tmp_path):
    state = server.State()
    state.default_dest = str(tmp_path)
    body = {"title": "t", "clipboard": True}
    first = state.job_for(body)
    state.jobs[first.id] = first
    os.makedirs(first.dest)
    state.job_for(body)
    assert os.path.isdir(first.dest), "still being prepared"
    first.finish("done")
    state.job_for(body)
    assert not os.path.isdir(first.dest), "empty and no longer needed"


def test_a_stopped_copy_continued_later_keeps_folder_dates(b, tmp_path):
    trip = b.root / "apps" / VLC.id / "Documents" / "Trip"
    trip.mkdir()
    for n in range(6):
        (trip / f"{n}.mov").write_bytes(os.urandom(3_000_000))
    os.utime(trip, (1_580_000_000, 1_580_000_000))
    phone = b.finish()

    async def go():
        phone.faults.slow = 0.01
        first = transfer.Job("t", str(tmp_path / "out"))
        task = asyncio.create_task(transfer.copy_files(phone, first, VLC, ["Trip"]))
        await until(lambda: first.copied)
        first.stop = True
        await task
        phone.faults.slow = 0
        second = transfer.Job("t", str(tmp_path / "out"))
        await transfer.copy_files(phone, second, VLC, ["Trip"])
        assert (first.state, second.state, second.files_done) == ("cancelled", "done", 6)

    run(go())
    assert os.path.getmtime(tmp_path / "out/Trip") == pytest.approx(1_580_000_000, abs=1)


def test_a_closed_connection_stays_closed():
    class Service:
        async def connect(self):
            raise AssertionError("it would reopen without being attached to an app, and never answer")

        async def aclose(self):
            pass

    async def go():
        service = Service()
        await _quietly_close(service)
        with pytest.raises(ConnectionError):
            await service.connect()

    run(go())


def test_stop_works_while_an_app_folder_is_silent(b, tmp_path):
    docs = b.root / "apps" / VLC.id / "Documents"
    (docs / "a.mov").write_bytes(os.urandom(20_000_000))
    phone = b.finish()

    async def go():
        job = transfer.Job("t", str(tmp_path / "out"))
        task = asyncio.create_task(transfer.copy_files(phone, job, VLC, ["a.mov"]))
        phone.faults.slow = 1000  # as good as never
        await until(lambda: job.state == "copying")
        await asyncio.sleep(0.2)
        begun, job.stop = time.monotonic(), True
        await task
        assert job.state == "cancelled" and time.monotonic() - begun < 4

    run(go())
    assert not list((tmp_path / "out").iterdir())


def test_control_requests_take_turns():
    running = []

    async def request(n):
        assert not running, "two requests at once would receive each other's answers"
        running.append(n)
        await asyncio.sleep(0.01)
        running.pop()
        return await turns(n - 1) if n > 10 else n  # reconnecting sends a request from within a request

    turns = Turns(request)

    async def go():
        assert await asyncio.gather(*(turns(n) for n in (1, 2, 11, 3))) == [1, 2, 10, 3]

    run(go())
