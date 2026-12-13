"""New versions: found, downloaded and checked safely, and installed without ever leaving a broken program."""

import asyncio
import hashlib
import http.server
import json
import os
import threading
from pathlib import Path

import pytest

from plugdrop import installation, updates
from plugdrop.updates import UpdateError, Updater, download, newer, number

INSTALLER = os.urandom(700_000)


@pytest.fixture
def github(tmp_path):
    """A small stand-in for GitHub's releases."""
    folder = tmp_path / "site"
    folder.mkdir()

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args):
            super().__init__(*args, directory=str(folder))

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/"

    def publish(version="9.1.0", data=INSTALLER, name=None, **changes):
        name = name or f"PlugDrop-Setup-{version}.exe"
        (folder / name).write_bytes(data)
        asset = {"name": name, "size": len(INSTALLER), "digest": f"sha256:{hashlib.sha256(INSTALLER).hexdigest()}",
                 "browser_download_url": base + name}
        asset |= {k: v for k, v in changes.items() if k in asset}
        release = {"tag_name": f"v{version}", "body": "## New\n- Faster", "draft": False, "prerelease": False, "assets": [asset]}
        (folder / "latest").write_text(json.dumps(release | {k: v for k, v in changes.items() if k in release}))
        return {"source": base + "latest", "downloads": base}

    yield publish
    server.shutdown()


def test_versions_are_compared_as_numbers():
    assert number("v1.10.0") > number("1.9.9") > number("1.9.0") and number("nightly") == ()


@pytest.mark.parametrize("version, found", [("1.2.4", True), ("1.10.0", True), ("2.0.0", True), ("1.2.3", False), ("1.2.2", False), ("banana", False)])
def test_only_newer_versions_are_offered(github, version, found):
    release = newer(**github(version), than="1.2.3")
    assert (release is not None) == found
    if found:
        assert release.version == version and release.notes.startswith("## New")


@pytest.mark.parametrize("changes", [
    {"digest": None}, {"digest": "sha256:123"}, {"browser_download_url": "https://elsewhere.example/PlugDrop-Setup-9.1.0.exe"},
    {"prerelease": True}, {"draft": True}, {"assets": []}, {"name": "Other.exe"}])
def test_nothing_doubtful_is_offered(github, changes):
    assert newer(**github(**changes)) is None


def test_a_download_is_checked_before_it_gets_its_name(github, tmp_path):
    seen = []
    installer = download(newer(**github()), tmp_path / "update", seen.append)
    assert installer.name == "PlugDrop-Setup-9.1.0.exe" and installer.read_bytes() == INSTALLER and seen[-1] == 1
    for damaged in (INSTALLER[:-1], INSTALLER + b"x", b"x" + INSTALLER[1:]):
        with pytest.raises(UpdateError):
            download(newer(**github(data=damaged)), tmp_path / "update")
        assert not list((tmp_path / "update").iterdir()), "nothing that could be run by mistake"


def test_an_update_waits_for_copies_and_then_hands_over(github, tmp_path):
    updater, busy, events = Updater(tmp_path / "update", **github()), [True], []
    updater.start = lambda command, env: events.append((Path(command[0]).name, command[1:], env["PYINSTALLER_RESET_ENVIRONMENT"]))
    closed = threading.Event()
    updater.quit = lambda: (events.append("closed"), closed.set())

    async def go():
        await updater.check()
        assert updater.public()["version"] == "9.1.0"
        task = asyncio.create_task(updater.install(lambda: busy[0]))
        while updater.state != "waiting":
            await asyncio.sleep(0.01)
        assert not events, "a copy is never interrupted"
        busy[0] = False
        await task
        await asyncio.to_thread(closed.wait, 5)

    asyncio.run(asyncio.wait_for(go(), 20))
    assert events == [("PlugDrop-Setup-9.1.0.exe", ["--wait", str(os.getpid())], "1"), "closed"]


def test_a_failed_update_can_be_tried_again(github, tmp_path):
    updater, started = Updater(tmp_path / "update", **github(data=b"broken")), []
    updater.start = lambda *args, **kwargs: started.append(args)

    async def go():
        await updater.check()
        await updater.install(lambda: False)
        assert updater.state == "failed" and updater.public()["error"] and not started
        github()
        await updater.install(lambda: False)
        assert updater.state == "restarting" and len(started) == 1

    asyncio.run(go())


def test_no_internet_is_no_problem(tmp_path):
    updater = Updater(tmp_path / "update", source="http://127.0.0.1:9/latest")
    asyncio.run(updater.check())
    assert updater.public() is None


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """Installs into a temporary folder and leaves the real Start menu and registry alone."""
    monkeypatch.setattr(installation, "shortcut", lambda folder: tmp_path / f"{folder[:4]}.lnk")
    monkeypatch.setattr(installation, "register", lambda target, program: None)

    def build(version):
        source = tmp_path / "build" / version
        (source / "_internal").mkdir(parents=True)
        (source / "PlugDrop.exe").write_text(version)
        (source / "_internal" / f"only-in-{version}").write_text("")
        return source

    return build, tmp_path / "Programs" / "PlugDrop"


def test_installing_and_updating(pc, tmp_path):
    build, target = pc
    program = installation.install(build("1"), target)
    start_menu, desktop = tmp_path / "a77f.lnk", tmp_path / "b4bf.lnk"
    assert program.read_text() == "1" and start_menu.stat().st_size and desktop.stat().st_size
    desktop.unlink()
    installation.install(build("2"), target)
    assert program.read_text() == "2" and not desktop.exists(), "a shortcut the user deleted stays away"
    assert os.listdir(target / "_internal") == ["only-in-2"], "nothing of the old version remains"
    assert os.listdir(target.parent) == ["PlugDrop"]


def test_an_open_program_is_left_whole(pc):
    build, target = pc
    program = installation.install(build("1"), target)
    with open(program):  # Windows refuses to move a folder with open files, as with a running program
        with pytest.raises(installation.InUse):
            installation.install(build("2"), target)
    assert program.read_text() == "1" and os.listdir(target.parent) == ["PlugDrop"]


def test_the_version_is_the_same_everywhere():
    project = (Path(__file__).parent.parent / "pyproject.toml").read_text("utf-8")
    assert f'version = "{updates.__version__}"' in project
