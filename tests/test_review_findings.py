"""Each of these was a real bug found in review."""

import asyncio
import os
import sqlite3
import threading
import time
import urllib.request

import pytest
import uvicorn

from plugdrop import copying, files, library, server, transfer
from tests.fakephone import Builder
from tests.test_plugdrop import VLC, chunks, client_for, copy, run, tree


@pytest.fixture
def b(tmp_path):
    return Builder(tmp_path / "phone")


def test_two_copies_into_one_folder_never_mix(b, tmp_path):
    one, two = os.urandom(20_000_000), os.urandom(20_000_000)
    b.photo("IMG_1.JPG", one, directory="DCIM/100APPLE", created=1)
    b.photo("IMG_1.JPG", two, directory="DCIM/101APPLE", created=2)
    phone, out = b.finish(), tmp_path / "out"

    async def go(through_server):
        async def connect():
            return phone

        state = server.State(connect)
        await state.step()
        phone.faults.slow = 0.001
        jobs = []
        for i in state.library.assets:
            job = transfer.Job("t", str(out))
            work = transfer.copy_photos(phone, state.library, job, [(None, [i])], transfer.PhotoOptions(layout="flat", sidecars=False))
            jobs.append(job)
            state.start(job, work) if through_server else state.tasks.add(asyncio.create_task(work))
        await asyncio.gather(*state.tasks)
        return jobs

    for through_server in (True, False):  # in turn, and even when nothing makes them take turns
        jobs = run(go(through_server))
        assert [(j.state, j.failures) for j in jobs] == [("done", [])] * 2
        assert sorted(tree(out).values()) == sorted([one, two])
        for f in out.iterdir():
            f.unlink()


def test_app_files_whose_names_collide_on_windows(b, tmp_path):
    phone, one, two = b.finish(), os.urandom(9_000_000), os.urandom(9_000_000)
    docs = phone.root / "apps" / VLC.id / "Documents"
    for folder, data in (("a", one), ("b", two)):
        (docs / folder).mkdir()
        (docs / folder / "Clip.mov").write_bytes(data)
    phone.faults.slow = 0.001

    async def go():
        job = transfer.Job("t", str(tmp_path / "out"))
        await transfer.copy_files(phone, job, VLC, ["a/Clip.mov", "b/Clip.mov"])
        return job

    job = run(go())
    assert job.state == "done" and not job.failures
    assert sorted(tree(tmp_path / "out").values()) == sorted([one, two])


def test_a_photo_in_several_albums_is_copied_once_per_folder(b, tmp_path):
    pk = b.photo("IMG_1.JPG", os.urandom(5_000_000))
    b.album("One", [pk])
    b.album("Two", [pk])
    phone = b.finish()

    async def go(layout):
        lib = await library.load(phone)
        return await copy(phone, tmp_path / layout, [((a.title,), a.items) for a in lib.albums], lib, layout=layout, sidecars=False)

    flat, album = run(go("flat")), run(go("album"))
    assert (flat.copied, flat.failures) == (1, []) and (album.copied, album.failures) == (2, [])


def test_someone_elses_part_file_is_left_alone(b, tmp_path):
    b.photo("IMG_1.JPG", b"photo")
    (tmp_path / "IMG_1.JPG.part").write_bytes(b"mine")
    run(copy(b.finish(), tmp_path))
    assert (tmp_path / "IMG_1.JPG.part").read_bytes() == b"mine"


def test_names_that_differ_only_in_accent_form(b):
    phone = b.finish()
    (phone.root / "apps" / VLC.id / "Documents" / "día.mov").write_bytes(b"old")
    assert run(files.send(phone, VLC, "", "día.mov", chunks(b"new")))["name"] == "día 2.mov"


def test_resuming_needs_room_only_for_the_rest(b, tmp_path, monkeypatch):
    for n in range(4):
        b.photo(f"IMG_{n}.JPG", os.urandom(1000), created=n)
    phone = b.finish()
    run(copy(phone, tmp_path / "out"))
    (tmp_path / "out/IMG_3.JPG").unlink()
    monkeypatch.setattr(transfer.shutil, "disk_usage", lambda _: type("U", (), {"free": 2000})())
    job = run(copy(phone, tmp_path / "out"))
    assert (job.state, job.copied, job.already_there) == ("done", 1, 3)


def test_a_failed_library_read_is_shown_and_can_be_retried(b, monkeypatch):
    b.photo("IMG_1.JPG", b"1")
    phone, real, calls = b.finish(), library.download, []

    async def unstable(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise copying.CopyError("changed while it was being read")
        return await real(*args, **kwargs)

    async def go():
        state, _ = client_for(phone)
        monkeypatch.setattr(library, "download", unstable)
        await state.step()
        assert state.status == "ready", "one change while reading is simply tried again"

        async def broken(*_):
            raise ValueError("boom")

        monkeypatch.setattr(server, "load", broken)
        state.refresh()
        await state.step()
        assert state.status == "library_error" and state.detail == "boom"

    run(go())


def test_skipping_through_videos_leaves_nothing_open(b):
    b.photo("IMG_1.MOV", os.urandom(40_000_000), ZKIND=1)
    phone = b.finish()

    async def connect():
        return phone

    state = server.State(connect)
    asyncio.run(state.step())
    phone.faults.slow = 0.001
    sock = __import__("socket").create_server(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    web = uvicorn.Server(uvicorn.Config(server.build(state, "k", port), log_level="critical", lifespan="off"))
    thread = threading.Thread(target=lambda: web.run(sockets=[sock]))
    thread.start()
    try:
        url = f"http://127.0.0.1:{port}/api/video/{next(iter(state.library.assets))}"
        for _ in range(8):
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Cookie": "plugdrop=k"})) as r:
                r.read(100_000)
        deadline = time.time() + 5
        while phone.media().open_handles and time.time() < deadline:
            time.sleep(0.05)
        assert phone.media().open_handles == 0
    finally:
        web.should_exit = True
        thread.join()


def test_one_refused_request_does_not_stop_a_copy(b, tmp_path):
    for n in range(6):
        b.photo(f"IMG_{n}.JPG", os.urandom(8_000_000), created=n)
    phone = b.finish()

    async def refuse():
        raise ConnectionResetError("only this connection")

    async def go():
        state, http = client_for(phone)
        async with http:
            await state.step()
            phone.faults.slow = 0.002
            job = transfer.Job("t", str(tmp_path / "out"))
            state.start(job, transfer.copy_photos(phone, state.library, job, [(None, list(state.library.assets))], transfer.PhotoOptions()))
            await asyncio.sleep(0.05)
            phone.apps = refuse
            assert (await http.get("/api/apps")).status_code == 503
            assert state.phone is phone and state.library
            await asyncio.gather(*state.tasks)
            assert job.state == "done"

    run(go())


@pytest.mark.parametrize("created", [-62_135_769_600.0, 1e14, -1_000_000_000.0])
def test_nonsense_dates_do_not_stop_a_copy(b, tmp_path, created):
    b.photo("IMG_1.JPG", b"odd", created=created, caption="c")
    b.photo("IMG_2.JPG", b"fine")
    job = run(copy(b.finish(), tmp_path / "out", layout="month"))
    assert (job.state, job.copied, job.failures) == ("done", 2, [])


def test_files_dated_1970_and_files_that_vanish(b, tmp_path):
    phone = b.finish()
    folder = phone.root / "apps" / VLC.id / "Documents" / "Dir"
    folder.mkdir()
    for name in ("a", "b", "c"):
        (folder / name).write_bytes(name.encode())
    real = files.Place.open

    class Odd:
        def __init__(self, afc):
            self._afc = afc

        def __getattr__(self, name):
            return getattr(self._afc, name)

        async def stat(self, path):
            if path.endswith("/b"):
                raise OSError(8, "gone")
            info = await self._afc.stat(path)
            if path.endswith("/a"):
                from datetime import datetime
                info["st_mtime"] = datetime(1970, 1, 1)
            return info

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def opened(self, phone):
        async with real(self, phone) as afc:
            yield Odd(afc)

    async def go():
        files.Place.open = opened
        try:
            job = transfer.Job("t", str(tmp_path / "out"))
            await transfer.copy_files(phone, job, VLC, ["Dir"])
            return job, await files.listing(phone, VLC, "Dir")
        finally:
            files.Place.open = real

    job, listed = run(go())
    assert set(tree(tmp_path / "out")) == {"Dir/a", "Dir/c"} and len(job.failures) == 1
    assert [e["name"] for e in listed] == ["a", "c"]


def test_a_changed_edit_is_added_once(b, tmp_path):
    b.photo("IMG_1.JPG", b"original", edited={"FullSizeRender.jpg": b"first edit"})
    phone, out = b.finish(), tmp_path / "out"
    run(copy(phone, out))
    (phone.root / "media/PhotoData/Mutations/DCIM/100APPLE/IMG_1/Adjustments/FullSizeRender.jpg").write_bytes(b"later edit")
    for _ in range(3):
        run(copy(phone, out))
    assert tree(out) == {"IMG_1.JPG": b"original", "IMG_1 (edited).jpg": b"first edit", "IMG_1 (edited) 2.jpg": b"later edit"}


def test_a_note_is_whole_or_absent(tmp_path, monkeypatch):
    path = tmp_path / "IMG_1.xmp"
    monkeypatch.setattr(transfer.os, "rename", lambda *_: (_ for _ in ()).throw(OSError(28, "full")))
    with pytest.raises(OSError):
        transfer.write_once(str(path), "text", 1_600_000_000.0)
    assert list(tmp_path.iterdir()) == []


def test_leftovers_of_a_pulled_cable_are_removed_from_the_app(b):
    phone = b.finish()
    docs = phone.root / "apps" / VLC.id / "Documents"
    (docs / ".plugdrop-0123abcd.part").write_bytes(b"half")
    (docs / ".plugdrop-notes.part").write_bytes(b"not ours")
    run(files.send(phone, VLC, "", "a.txt", chunks(b"a")))
    assert set(os.listdir(docs)) == {"a.txt", ".plugdrop-notes.part"}


def test_database_shorter_than_expected_is_reported(tmp_path):
    (tmp_path / "x").write_bytes(b"SQLite format 3\0 cut off")
    with pytest.raises((library.LibraryError, sqlite3.Error)):
        library.parse(str(tmp_path / "x"))

