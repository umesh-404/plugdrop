"""The iPhone's screen: the helper process, what is passed to it and back, and everything that can be in the way."""

import asyncio
import json
import time

import pytest
from pymobiledevice3 import exceptions as ex

from plugdrop import mirror, recode, screen, webtalk
from tests.fakephone import FakePhone


async def until(what, seconds=40):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, "took too long"
        await asyncio.sleep(0.05)


def phone(tmp_path, **changes):
    found = FakePhone(tmp_path)
    for name, value in changes.items():
        setattr(found, name, value)
    return found


async def first_messages(shown, count, plain=False):
    out = []
    parts = shown.watch("/stream.bin", plain)
    async for message in webtalk.messages(parts):
        out.append(message)
        if len(out) == count:
            break
    await parts.aclose()
    return out


def test_the_screen_is_shown_controlled_and_ended(tmp_path, monkeypatch):
    monkeypatch.setattr(screen, "UNWATCHED", 3)

    async def go():
        shown = screen.Screen()
        with pytest.raises(screen.NotShown):
            await shown.ask("GET", "/codec")
        await shown.start(phone(tmp_path))
        await shown.start(phone(tmp_path))  # asking twice starts one helper
        assert shown.state == "starting"
        await until(lambda: shown.state != "starting")
        assert (shown.state, shown.detail) == ("on", "")

        async def codec():
            while (answer := await shown.ask("GET", "/codec"))[0] == 503:
                await asyncio.sleep(0.1)
            return json.loads(answer[2])

        info = await codec()
        assert info["codec"].startswith("hev1.") and info["display"] == {"width": 632, "height": 1376, "rotation": 0}
        messages = await asyncio.wait_for(first_messages(shown, 3), 10)
        assert [kind for kind, _ in messages] == [0, 1, 1], "a viewer begins with a whole picture"

        plain = await asyncio.wait_for(first_messages(shown, 3, plain=True), 10)
        assert plain[0][0] == 0 and plain[0][1].startswith(b"\0\0\0\1"), "H.264 for PCs without HEVC"
        import av

        decoder = av.CodecContext.create("h264", "r")
        pictures = [f for _, data in plain for f in decoder.decode(av.Packet(data))] + decoder.decode(None)
        assert pictures and max(pictures[0].width, pictures[0].height) <= recode.TALLEST

        wanted = [["touch", {"type": "contact", "x": n, "y": n}] for n in range(200)] + [["key", {"usages": [4]}], ["button", {"name": "home", "state": "press"}]]
        await asyncio.gather(*(shown.act([dict([e]) for e in wanted[n:n + 20]]) for n in range(0, len(wanted), 20)))
        assert json.loads((await shown.ask("GET", "/clipboard"))[2])["log"] == wanted, "nothing lost, nothing out of order"
        with pytest.raises(ValueError):
            await shown.act([{"../secret": {}}])

        await until(lambda: shown.state == "off", 15)  # nobody watches
        await until(lambda: not shown.running, 15)
        await shown.start(phone(tmp_path))
        await until(lambda: shown.state == "on")
        await shown.stop()
        assert shown.state == "off" and not shown.running
        with pytest.raises(screen.NotShown):
            await shown.act([{"key": {"usages": []}}])

    asyncio.run(go())


def test_what_is_in_the_way(tmp_path):
    async def go():
        shown = screen.Screen()

        async def outcome(found):
            await shown.start(found)
            await until(lambda: shown.state != "starting")
            await until(lambda: not shown.running)
            return shown.state

        assert await outcome(phone(tmp_path, ios="26.4.1")) == "old_ios"
        (tmp_path / "no-developer-mode").touch()
        offered = []
        found = phone(tmp_path)

        async def offer():
            offered.append(1)

        found.offer_developer_mode = offer
        assert await outcome(found) == "developer_mode" and offered
        (tmp_path / "no-developer-mode").unlink()
        assert await outcome(phone(tmp_path, screen_command=lambda: ["--no-such-option"])) == "failed"
        assert "closed unexpectedly" in shown.detail

    asyncio.run(go())


def test_the_helper_explains_what_went_wrong():
    import requests

    for error, state in (
        (ex.CoreDeviceError("busy", code=9022), "in_use"), (ex.DeveloperModeIsNotEnabledError(), "developer_mode"),
        (ex.DeviceVersionNotSupportedError("old"), "old_ios"), (ex.PasswordRequiredError(), "locked"), (requests.ConnectionError(), "no_internet"),
        (ex.ConnectionTerminatedError(), "lost"), (TimeoutError(), "lost"), (RuntimeError("odd"), "failed"),
    ):
        assert mirror.explain(error).state == state
    assert mirror.explain(RuntimeError("odd")).detail == "odd"


def test_the_helper_reports_trouble_and_ends(monkeypatch):
    async def go():
        heard = asyncio.Queue()

        async def call(reader, writer):
            while line := await reader.readline():
                heard.put_nowait(json.loads(line))
            heard.put_nowait(None)
            writer.close()

        server = await asyncio.start_server(call, "127.0.0.1", 0)
        monkeypatch.setenv(mirror.LINK, f"{server.sockets[0].getsockname()[1]}:open sesame")

        async def source(report):
            report(state="downloading")
            raise mirror.Trouble("locked", "Unlock it")

        await asyncio.wait_for(mirror.run(source), 5)
        said = [await asyncio.wait_for(heard.get(), 5) for _ in range(4)]
        assert said == [{"word": "open sesame"}, {"state": "downloading"}, {"state": "locked", "detail": "Unlock it"}, None]
        server.close()

    asyncio.run(go())


def test_a_screenshot_is_saved(tmp_path):
    from starlette.testclient import TestClient

    from plugdrop.server import COOKIE, State, build

    state = State()
    state.default_dest, state.phone = str(tmp_path), phone(tmp_path, name="A/B phone")
    with TestClient(build(state, "key", 80), base_url="http://127.0.0.1:80", cookies={COOKIE: "key"}, headers={"host": "127.0.0.1:80"}) as client:
        for _ in range(2):
            saved = client.post("/api/screen/picture", content=b"png").json()
            assert saved["folder"] == str(tmp_path / "Screenshots") and saved["name"].startswith("A_B phone 20")
        assert [p.read_bytes() for p in (tmp_path / "Screenshots").iterdir()] == [b"png", b"png"]
        for path in ("codec", "stream", "sound"):
            assert client.get(f"/api/screen/{path}").status_code == 503
        assert client.post("/api/screen/input", json={"events": [{"key": {"usages": []}}]}).status_code == 503


def test_everything_the_screen_needs_is_there():
    assert mirror.check() == ""
