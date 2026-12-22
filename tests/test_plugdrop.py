import asyncio
import hashlib
import json
import os
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx
import pytest

from plugdrop import files, library, server, transfer
from plugdrop.copying import CopyError, set_times
from tests.fakephone import Builder


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


@pytest.fixture
def b(tmp_path):
    return Builder(tmp_path / "phone")


async def copy(phone, dest, groups=None, lib=None, **options):
    lib = lib or await library.load(phone)
    job = transfer.Job("test", str(dest))
    groups = groups or [(None, list(lib.assets))]
    await transfer.copy_photos(phone, lib, job, groups, transfer.PhotoOptions(**{"layout": "flat"} | options))
    return job


def tree(folder) -> dict[str, bytes]:
    folder = Path(folder)
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


# -- library ------------------------------------------------------------------


def test_albums_folders_and_order(b):
    p = [b.photo(f"IMG_{n}.JPG", b"x", created=1_700_000_000 - n) for n in range(4)]
    folder = b.album("Trips", kind=4000)
    b.album("Goa", [p[0], p[1]], parent=folder)
    b.album("By hand", [p[2], p[0], p[3]], ZCUSTOMSORTKEY=0)
    b.album("Newest first", p[::-1], ZCUSTOMSORTASCENDING=0)
    b.album("Deleted", p, ZTRASHEDSTATE=1)
    lib = run(library.load(b.finish()))
    shown = {a.title: ([lib.assets[i].filename[4] for i in a.items], a.folder) for a in lib.albums}
    assert shown == {
        "Goa": (["1", "0"], ("Trips",)),
        "By hand": (["2", "0", "3"], ()),
        "Newest first": (["0", "1", "2", "3"], ()),
    }


def test_deleted_hidden_and_messages_items_are_left_out(b):
    keep = b.photo("IMG_1.JPG", b"1")
    gone = b.photo("IMG_2.JPG", b"2", ZTRASHEDSTATE=1)
    hidden = b.photo("IMG_3.JPG", b"3", ZHIDDEN=1)
    b.photo("IMG_4.JPG", b"4", ZSAVEDASSETTYPE=12)
    b.album("All", [keep, gone, hidden])
    lib = run(library.load(b.finish()))
    assert [a.filename for a in lib.assets.values()] == ["IMG_1.JPG"]
    assert lib.hidden == 1 and len(lib.albums[0].items) == 1


def test_changes_still_in_the_journal_are_seen(b):
    b.photo("IMG_1.JPG", b"1")
    b.db.commit()
    b.db.execute("pragma journal_mode=wal")
    b.db.execute("pragma wal_autocheckpoint=0")
    b.photo("IMG_2.JPG", b"2")
    b.db.commit()
    from tests.fakephone import FakePhone

    lib = run(library.load(FakePhone(b.root)))  # the writer is still connected, as on a live phone
    assert len(lib.assets) == 2


def test_unknown_database_is_reported_clearly(tmp_path):
    import sqlite3

    path = tmp_path / "x.sqlite"
    sqlite3.connect(path).execute("create table other (a)").connection.close()
    with pytest.raises(library.LibraryError):
        library.parse(str(path))


# -- photo copies -------------------------------------------------------------


def test_everything_belonging_to_a_photo_is_copied_unchanged(b, tmp_path):
    heic, mov = os.urandom(9_000_001), os.urandom(5000)
    b.album("Goa", [b.photo(
        "IMG_1.HEIC", heic, created=1_700_000_000.25, ZKINDSUBTYPE=2, ZPLAYBACKSTYLE=3, ZFAVORITE=1,
        companions=[("IMG_1.MOV", mov), ("IMG_1.AAE", b"aae")],
        edited={"FullSizeRender.heic": b"edit", "FullSizeRender.mov": b"editmov", "Adjustments.plist": b"p"},
        caption="Tea & <cake>", title="T", keywords=["sea"], ZLATITUDE=-15.5, ZLONGITUDE=73.75)])
    job = run(copy(b.finish(), tmp_path / "out"))
    assert (job.state, job.failures, job.verified, job.copied) == ("done", [], 5, 5)
    assert job.bytes_done == job.bytes_total and job.files_done == job.files_total
    out = tree(tmp_path / "out")
    note = out.pop("IMG_1.xmp").decode()
    assert out == {"IMG_1.HEIC": heic, "IMG_1.MOV": mov, "IMG_1.AAE": b"aae",
                   "IMG_1 (edited).heic": b"edit", "IMG_1 (edited).mov": b"editmov"}
    ET.fromstring(note[note.index("<x:xmpmeta"):note.index("<?xpacket end")])
    for expected in ("Tea &amp; &lt;cake&gt;", "<rdf:li>sea</rdf:li>", "Albums|Goa", "<xmp:Rating>5", "15,30.000000S", "73,45.000000E",
                     "2023-11-15T03:43:20+05:30"):
        assert expected in note
    info = os.stat(tmp_path / "out/IMG_1.HEIC")
    assert info.st_mtime == pytest.approx(1_700_000_000.25, abs=0.01)
    if os.name == "nt":
        assert info.st_birthtime == pytest.approx(1_700_000_000.25, abs=0.01)


def test_files_can_be_named_by_date_time_and_album(b, tmp_path):
    first = b.photo("IMG_1.HEIC", b"one", created=1_700_000_000, companions=[("IMG_1.MOV", b"clip")], edited={"FullSizeRender.heic": b"e"}, original="DSC 9.HEIC")
    same = b.photo("IMG_2.HEIC", b"two", created=1_700_000_000.4)
    b.album("Goa: day 1", [first, same])
    phone = b.finish()
    lib = run(library.load(phone))
    whole = [(("Trips", "Goa: day 1"), lib.albums[0].items)]
    options = {"lib": lib, "sidecars": False}
    for pattern, wanted in {
        "{date} {name}": {"2023-11-15 DSC 9.HEIC", "2023-11-15 DSC 9.MOV", "2023-11-15 DSC 9 (edited).heic", "2023-11-15 IMG_2.HEIC"},
        "{date} {time}": {"2023-11-15 03.43.20.HEIC", "2023-11-15 03.43.20.MOV", "2023-11-15 03.43.20 (edited).heic", "2023-11-15 03.43.20 (2).HEIC"},
        "{Album}, {year}{month}{day}": {"Goa_ day 1, 20231115.HEIC", "Goa_ day 1, 20231115.MOV", "Goa_ day 1, 20231115 (edited).heic", "Goa_ day 1, 20231115 (2).HEIC"},
        "a/b {other}": {"a_b {other}.HEIC", "a_b {other}.MOV", "a_b {other} (edited).heic", "a_b {other} (2).HEIC"},
    }.items():
        out = tmp_path / str(len(list(tmp_path.iterdir())))
        for again in (False, True):  # the second time everything is recognised, whatever the names
            job = run(copy(phone, out, whole, names=pattern, **options))
            assert (job.state, job.copied, job.already_there) == ("done", 0 if again else 4, 4 if again else 0)
            assert set(tree(out)) == wanted
    run(copy(phone, tmp_path / "none", names="{album} - {name}", **options))
    assert "DSC 9.HEIC" in tree(tmp_path / "none"), "without an album, nothing is left of it"
    run(copy(phone, tmp_path / "empty", names=" . ", **options))
    assert "DSC 9.HEIC" in tree(tmp_path / "empty")


def test_one_name_for_many_photos(b, tmp_path):
    for n in range(120):
        b.photo(f"IMG_{n}.JPG", b"%d" % n, created=1_700_000_000 + n)
    phone = b.finish()
    for copied in (120, 0):
        job = run(copy(phone, tmp_path / "out", names="Holiday", sidecars=False))
        assert (job.state, job.copied, job.failures) == ("done", copied, [])
    assert sorted(tree(tmp_path / "out").values()) == sorted(b"%d" % n for n in range(120))


def test_only_real_edits_count_as_edited(b, tmp_path):
    """The Camera's own crop or blur gives a photo a finished version too, but nobody edited it."""
    render = {"FullSizeRender.heic": b"shown"}
    b.photo("IMG_1.HEIC", b"1", edited=render, editor="com.apple.camera", ZADJUSTMENTSSTATE=3)
    b.photo("IMG_2.MOV", b"2", edited={"FullSizeRender.mov": b"slow"}, editor="", ZADJUSTMENTSSTATE=3, ZKIND=1)
    b.photo("IMG_3.HEIC", b"3", edited=render, editor="com.apple.mobileslideshow", ZADJUSTMENTSSTATE=3)
    b.photo("IMG_4.HEIC", b"4", edited=render, editor="net.whatsapp.WhatsApp")
    b.photo("IMG_5.MOV", b"5", edited={"FullSizeRender.mov": b"cut"}, editor="com.apple.camera", ZKIND=1)
    b.photo("IMG_6.HEIC", b"6")
    phone = b.finish()
    lib = run(library.load(phone))
    assert {a.filename for a in lib.assets.values() if a.edited} == {"IMG_3.HEIC", "IMG_4.HEIC", "IMG_5.MOV"}
    run(copy(phone, tmp_path / "out"))
    out = tree(tmp_path / "out")
    assert out["IMG_1 (as shown).heic"] == b"shown" and out["IMG_2 (as shown).mov"] == b"slow"
    assert out["IMG_4 (edited).heic"] == b"shown" and out["IMG_5 (edited).mov"] == b"cut"


def test_options_leave_extras_out(b, tmp_path):
    b.photo("IMG_1.HEIC", b"h", companions=[("IMG_1.MOV", b"m"), ("IMG_1.AAE", b"a")], edited={"FullSizeRender.jpg": b"e"}, caption="c")
    run(copy(b.finish(), tmp_path / "out", edited=False, live_video=False, sidecars=False))
    assert set(tree(tmp_path / "out")) == {"IMG_1.HEIC"}


def test_same_names_never_overwrite_and_repeats_are_skipped(b, tmp_path):
    for n in range(6):
        b.photo("IMG_1.JPG", f"photo {n}".encode(), directory=f"DCIM/10{n}APPLE", created=1_700_000_000 + n)
    phone, out = b.finish(), tmp_path / "out"
    out.mkdir()
    (out / "IMG_1.JPG").write_bytes(b"already here")
    first = run(copy(phone, out))
    assert first.state == "done" and first.copied == 6
    result = tree(out)
    assert result["IMG_1.JPG"] == b"already here"
    assert sorted(result.values()) == sorted([b"already here", *(f"photo {n}".encode() for n in range(6))])
    again = run(copy(phone, out))
    assert (again.copied, again.already_there) == (0, 6)
    assert tree(out) == result


def test_a_video_and_a_photo_sharing_a_name_stay_apart(b, tmp_path):
    b.photo("A.HEIC", b"photo", original="clip.HEIC", created=1)
    b.photo("B.MOV", b"video", original="clip.MOV", created=2, ZKIND=1)
    phone = b.finish()
    run(copy(phone, tmp_path / "out"))
    run(copy(phone, tmp_path / "out"))
    assert sorted(tree(tmp_path / "out")) == ["clip (2).MOV", "clip.HEIC"]


def test_edited_sidecar_is_not_replaced(b, tmp_path):
    b.photo("IMG_1.JPG", b"1", caption="c")
    phone = b.finish()
    run(copy(phone, tmp_path))
    (tmp_path / "IMG_1.xmp").write_text("my Lightroom settings")
    run(copy(phone, tmp_path))
    assert (tmp_path / "IMG_1.xmp").read_text() == "my Lightroom settings"


def test_damaged_read_is_caught_and_retried(b, tmp_path):
    data = os.urandom(6_000_000)
    b.photo("IMG_1.JPG", data)
    phone = b.finish()

    async def go(damage):
        lib = await library.load(phone)
        phone.faults.corrupt_reads = damage
        return await copy(phone, tmp_path / str(damage), lib=lib)

    job = run(go(1))
    assert (job.state, job.copied, job.bytes_done) == ("done", 1, len(data))
    assert tree(tmp_path / "1")["IMG_1.JPG"] == data
    job = run(go(100))
    assert len(job.failures) == 1 and job.files_done == job.files_total
    assert tree(tmp_path / "100") == {}, "a damaged copy must never be left behind"


def test_unplugging_then_resuming(b, tmp_path):
    for n in range(12):
        b.photo(f"IMG_{n}.JPG", os.urandom(5_000_000), created=n)
    phone = b.finish()

    async def go():
        lib = await library.load(phone)
        phone.faults.disconnect_after = 32_000_000
        return await copy(phone, tmp_path / "out", lib=lib)

    job = run(go())
    assert job.state == "failed" and job.lost and "disconnected" in job.message
    kept = tree(tmp_path / "out")
    assert kept and all(not k.endswith(".part") for k in kept)
    phone.faults.disconnected, phone.faults.disconnect_after = False, None
    job = run(copy(phone, tmp_path / "out"))
    assert job.state == "done" and job.already_there == len(kept) and job.copied == 12 - len(kept)
    for n in range(12):
        assert (tmp_path / f"out/IMG_{n}.JPG").read_bytes() == (phone.root / f"media/DCIM/100APPLE/IMG_{n}.JPG").read_bytes()


def test_stop(b, tmp_path):
    for n in range(8):
        b.photo(f"IMG_{n}.JPG", os.urandom(9_000_000), created=n)
    phone = b.finish()

    async def go():
        lib = await library.load(phone)
        phone.faults.slow = 0.002
        job = transfer.Job("t", str(tmp_path / "out"))
        task = asyncio.create_task(transfer.copy_photos(phone, lib, job, [(None, list(lib.assets))], transfer.PhotoOptions(layout="flat")))
        while job.bytes_done < 10_000_000:
            await asyncio.sleep(0.005)
        job.stop = True
        await task
        return job

    job = run(go())
    assert job.state == "cancelled"
    assert all(len(v) == 9_000_000 for v in tree(tmp_path / "out").values())
    assert phone.media().open_handles == 0


def test_icloud_only_items_are_counted_not_failed(b, tmp_path):
    b.photo("IMG_1.JPG", b"1")
    b.photo("IMG_2.JPG", b"2", on_phone=False)
    job = run(copy(b.finish(), tmp_path / "out"))
    assert (job.state, job.in_icloud, job.failures, job.copied) == ("done", 1, [], 1)


def test_without_phone_checksums_it_says_unverified(b, tmp_path):
    b.photo("IMG_1.JPG", b"1")
    phone = b.finish()
    phone.faults.no_hash = True
    job = run(copy(phone, tmp_path / "out"))
    assert (job.copied, job.verified) == (1, 0)


def test_burst_frames_come_along(b, tmp_path):
    b.photo("IMG_1.JPG", b"1", ZAVALANCHEUUID="B")
    b.photo("IMG_2.JPG", b"2", ZAVALANCHEUUID="B", ZVISIBILITYSTATE=2)
    phone = b.finish()
    assert len(run(library.load(phone)).assets) == 1
    run(copy(phone, tmp_path / "out"))
    assert set(tree(tmp_path / "out")) == {"IMG_1.JPG", "IMG_2.JPG"}


def test_folders_and_awkward_names(b, tmp_path):
    pk = b.photo("IMG_1.JPG", b"1", original='a:b?"c".JPG', created=1_704_047_400)  # 1 Jan 2024, 00:00 in India
    b.album("con", [pk])
    b.album("Day 1: sea/sun. ", [pk])
    phone = b.finish()

    async def go():
        lib = await library.load(phone)
        await copy(phone, tmp_path / "a", [((*x.folder, x.title), x.items) for x in lib.albums], lib, layout="album", sidecars=False)
        await copy(phone, tmp_path / "m", lib=lib, layout="month", sidecars=False)

    run(go())
    assert set(tree(tmp_path / "a")) == {"_con/a_b__c_.JPG", "Day 1_ sea_sun/a_b__c_.JPG"}
    assert set(tree(tmp_path / "m")) == {"2024/2024-01/a_b__c_.JPG"}


def test_disk_space_is_checked_first(b, tmp_path, monkeypatch):
    b.photo("IMG_1.JPG", b"12345")
    monkeypatch.setattr(transfer.shutil, "disk_usage", lambda _: type("U", (), {"free": 3})())
    job = run(copy(b.finish(), tmp_path / "out"))
    assert job.state == "failed" and "not enough space" in job.message and tree(tmp_path / "out") == {}


def test_jpeg_copies_keep_metadata_and_colour(b, tmp_path):
    from PIL import Image, ImageCms

    from tests.fakephone import encode

    im = Image.new("RGB", (640, 480), (200, 40, 60))
    im.info["icc_profile"] = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    b.photo("IMG_1.HEIC", encode(im, "HEIF", 1_700_000_000), created=1_700_000_000, edited={"FullSizeRender.heic": encode(im, "HEIF", 1)})
    b.photo("IMG_2.PNG", encode(im, "PNG", 1))
    b.photo("IMG_3.HEIC", b"damaged")
    phone = b.finish()
    job = run(copy(phone, tmp_path, jpeg=True, sidecars=False))
    assert job.state == "done" and job.converted == 2 and [f["name"] for f in job.failures] == ["IMG_3.HEIC"]
    assert {p for p in tree(tmp_path) if not p.startswith("phone/")} == {
        "IMG_1.HEIC", "IMG_1.jpg", "IMG_1 (edited).heic", "IMG_1 (edited).jpg", "IMG_2.PNG", "IMG_3.HEIC"}
    with Image.open(tmp_path / "IMG_1.jpg") as made:
        assert made.size == (640, 480) and made.info.get("icc_profile")
        assert made.getexif()[272] == "iPhone 18 Pro" and made.getexif().get_ifd(0x8769)[34855] == 80
    assert os.stat(tmp_path / "IMG_1.jpg").st_mtime == 1_700_000_000
    again = run(copy(phone, tmp_path, jpeg=True, sidecars=False))
    assert (again.copied, again.converted) == (0, 0)


# -- files --------------------------------------------------------------------

VLC = files.Place("org.videolan.vlc-ios")


async def chunks(data, size=700_000):
    for n in range(0, len(data), size):
        yield data[n:n + size]


def test_send_and_fetch_files(b, tmp_path):
    phone, data = b.finish(), os.urandom(9_500_000)

    async def go():
        sent = await files.send(phone, VLC, "", "Clips/día 1.mov", chunks(data))
        again = await files.send(phone, VLC, "Clips", "día 1.mov", chunks(b"other"))
        empty = await files.send(phone, VLC, "", "empty.txt", chunks(b""))
        job = transfer.Job("t", str(tmp_path / "out"))
        await transfer.copy_files(phone, job, VLC, ["Clips", "empty.txt"])
        return sent, again, empty, job, await files.listing(phone, VLC, "Clips")

    sent, again, empty, job, listed = run(go())
    assert sent == {"name": "día 1.mov", "size": len(data), "verified": True, "dated": False}
    assert again["name"] == "día 1 2.mov" and empty["size"] == 0
    assert [e["name"] for e in listed] == ["día 1 2.mov", "día 1.mov"]
    assert job.state == "done", job.message
    assert tree(tmp_path / "out") == {"Clips/día 1.mov": data, "Clips/día 1 2.mov": b"other", "empty.txt": b""}
    assert sorted(job._paths) == [str(tmp_path / "out" / "Clips"), str(tmp_path / "out" / "empty.txt")]
    assert all(c.open_handles == 0 for c in phone.app_connections)


def test_dates_survive_both_ways(b, tmp_path):
    """Created and modified stay as they were, whichever way a file goes."""
    phone, born, changed = b.finish(), 1_400_000_000.25, 1_500_000_000.5

    async def go():
        await files.send(phone, VLC, "", "Trip/a.txt", chunks(b"a"), born, changed)
        await files.send(phone, VLC, "", "Trip/b.txt", chunks(b"b"), changed, born)  # Windows shows this after copying
        await files.send(phone, VLC, "", "Trip/c.txt", chunks(b"c"), None, changed)
        assert (await files.send(phone, VLC, "", "Trip/d.txt", chunks(b"d"), 1e300, 1e300))["dated"] is False
        job = transfer.Job("t", str(tmp_path / "out"))
        set_times(str(phone.root / "apps" / VLC.id / "Documents" / "Trip"), born, changed)
        await transfer.copy_files(phone, job, VLC, ["Trip"])
        assert job.state == "done", job.message

    run(go())

    def seen(name):
        s = os.stat(tmp_path / "out" / name)
        return getattr(s, "st_birthtime", s.st_ctime), s.st_mtime

    assert seen("Trip/a.txt") == pytest.approx((born, changed), abs=1e-3)
    assert seen("Trip/b.txt") == pytest.approx((born, born), abs=1e-3)
    assert seen("Trip/c.txt") == pytest.approx((changed, changed), abs=1e-3)
    assert seen("Trip") == pytest.approx((born, changed), abs=1e-3)


def test_interrupted_or_damaged_send_leaves_nothing(b):
    phone = b.finish()

    async def broken():
        yield b"x" * 5_000_000
        raise RuntimeError("window closed")

    async def go():
        with pytest.raises(RuntimeError):
            await files.send(phone, VLC, "", "a.mov", broken())
        phone.faults.corrupt_reads = 1
        with pytest.raises(CopyError):
            await files.send(phone, VLC, "", "a.mov", chunks(b"hello"))
        return await files.listing(phone, VLC, "")

    assert run(go()) == []


@pytest.mark.parametrize("path", ["../x", "a/../../x", "..", "a/./b"])
def test_paths_cannot_escape(path):
    with pytest.raises(files.BadPath):
        VLC.full(path)


def test_media_area_is_read_only(b):
    with pytest.raises(files.BadPath):
        run(files.send(b.finish(), files.Place("media"), "DCIM", "x.jpg", chunks(b"1")))


# -- server -------------------------------------------------------------------


def client_for(phone):
    async def connect():
        return phone

    state = server.State(connect)
    app = server.build(state, "secret", 5000)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1:5000", cookies={"plugdrop": "secret"})
    return state, http


def test_only_this_window_gets_in(b):
    async def go():
        state, http = client_for(b.finish())
        async with http:
            assert (await http.get("/")).status_code == 200
            assert (await http.get("/", headers={"Host": "evil.example"})).status_code == 403
            assert (await http.post("/api/refresh", headers={"Origin": "https://evil.example"})).status_code == 403
            http.cookies.clear()
            assert (await http.get("/api/library")).status_code == 403
            assert (await http.get("/?key=wrong")).status_code == 403
            response = await http.get("/?key=secret")
            assert response.status_code == 303 and "HttpOnly" in response.headers["set-cookie"]
    run(go())


def test_server_end_to_end(b, tmp_path):
    video = os.urandom(5_000_000)
    b.photo("IMG_1.JPG", b"not really a jpeg", thumb=b"thumb")
    b.album("Clips", [b.photo("IMG_2.MOV", video, ZKIND=1, created=1_760_000_000)])
    phone = b.finish()

    async def go():
        state, http = client_for(phone)
        async with http:
            assert (await http.get("/api/library")).status_code == 503
            await state.step()
            assert state.status == "ready"
            lib = (await http.get("/api/library")).json()
            photo, clip = (a[0] for a in lib["assets"])
            assert lib["albums"][0]["items"] == [1]
            assert (await http.get(f"/api/thumb/{photo}")).content == b"thumb"
            assert (await http.get(f"/api/thumb/{clip}")).status_code == 404
            part = await http.get(f"/api/video/{clip}", headers={"Range": "bytes=4999990-"})
            assert part.status_code == 206 and part.content == video[-10:]
            assert part.headers["content-range"] == "bytes 4999990-4999999/5000000"
            assert (await http.get(f"/api/video/{clip}", headers={"Range": "bytes=9999999-"})).status_code == 416
            assert (await http.get(f"/api/video/{clip}")).content == video
            details = (await http.get(f"/api/details/{clip}")).json()
            assert details["files"] == [{"name": "IMG_2.MOV", "size": 5_000_000, "edited": False}]
            body = {"title": "Clips", "dest": str(tmp_path / "out"), "albums": [lib["albums"][0]["id"]],
                    "options": {"edited": True, "live_video": True, "sidecars": False, "jpeg": False, "layout": "album"}}
            assert (await http.post("/api/copy/photos", json=body | {"dest": "relative"})).status_code == 400
            await http.post("/api/copy/photos", json=body)
            await asyncio.gather(*state.tasks)
            assert tree(tmp_path / "out") == {"Clips/IMG_2.MOV": video}
            assert json.dumps(state.snapshot()) and state.snapshot()["jobs"][0]["state"] == "done"
            put = await http.put("/api/files?place=org.videolan.vlc-ios", content=b"hi", headers={"x-name": "a%20%C3%A9.txt"})
            assert put.json()["name"] == "a é.txt"
            listed = (await http.get("/api/files?place=org.videolan.vlc-ios&path=")).json()
            assert [e["name"] for e in listed] == ["a é.txt"]
            assert (await http.get("/api/files?place=org.videolan.vlc-ios&path=../..")).status_code == 400

            assert (await http.get("/api/app-icon/org.videolan.vlc-ios")).headers["content-type"] == "image/png"
            assert (await http.get("/api/app-icon/unknown")).status_code == 404
            before = state.version
            phone.faults.disconnected = True
            assert (await http.get("/api/files?place=media&path=")).status_code == 503
            assert state.library is None
            with pytest.raises(Exception):
                await phone.media().listdir("/")
            phone.faults.disconnected = False
            await state.step()
            assert state.status == "ready" and state.version == before + 1
    run(go())


def test_copied_photos_are_remembered(b, tmp_path):
    b.photo("IMG_1.JPG", b"1", caption="Sunset")
    b.photo("IMG_2.JPG", b"2")
    phone = b.finish()

    async def connect():
        return phone

    async def copied(state):
        app = server.build(state, "k", 5000)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1:5000", cookies={"plugdrop": "k"}) as http:
            return [bool(a[9] & 256) for a in (await http.get("/api/library")).json()["assets"]]

    async def go():
        state = server.State(connect, tmp_path)
        await state.step()
        assert await copied(state) == [False, False]
        job = transfer.Job("t", str(tmp_path / "out"))
        first = next(iter(state.library.assets))
        state.start(job, transfer.copy_photos(phone, state.library, job, [(None, [first])], transfer.PhotoOptions()))
        await asyncio.gather(*state.tasks)
        assert await copied(state) == [True, False]
        restarted = server.State(connect, tmp_path)
        await restarted.step()
        assert await copied(restarted) == [True, False]

    run(go())


def test_copying_for_the_clipboard(b, tmp_path, monkeypatch):
    b.photo("IMG_1.HEIC", b"h", companions=[("IMG_1.MOV", b"m")], caption="c")
    phone, pasted = b.finish(), []
    monkeypatch.setattr(server.clipboard, "set_files", lambda paths, owner: pasted.extend(paths))

    async def go():
        state, http = client_for(phone)
        state.default_dest = str(tmp_path / "iPhone")
        async with http:
            await state.step()
            options = {"edited": False, "live_video": False, "sidecars": False, "jpeg": False, "layout": "flat"}
            response = await http.post("/api/copy/photos", json={
                "title": "1 item", "clipboard": True, "photos": list(state.library.assets), "options": options})
            assert response.status_code == 200
            await asyncio.gather(*state.tasks)
        assert not state.history.ids, "a paste is not a backup"

    run(go())
    [file] = pasted
    assert os.path.exists(file) and os.path.basename(file) == "IMG_1.HEIC"
    assert Path(file).parent.parent == tmp_path / "iPhone" / "Clipboard"


def test_nothing_was_changed_on_the_phone(b, tmp_path):
    b.photo("IMG_1.HEIC", b"h", companions=[("IMG_1.MOV", b"m")], edited={"FullSizeRender.jpg": b"e"})
    phone = b.finish()

    def state():
        return {k: hashlib.sha1(v).hexdigest() for k, v in tree(phone.root / "media").items()}

    before = state()
    run(copy(phone, tmp_path / "out"))
    assert state() == before
