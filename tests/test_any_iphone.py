"""Any iPhone must work when it is plugged in, also one this PC has never seen, and several at once."""

import asyncio

import httpx
import pytest
from pymobiledevice3 import exceptions as ex

from plugdrop import device, server
from plugdrop.device import PhoneProblem, RealPhone
from tests.fakephone import Builder
from tests.test_plugdrop import run


class Plug:
    """What Apple's USB service says about a phone, and how that phone answers."""

    def __init__(self, serial, name="Test iPhone", trusted=False, answers=(), kind="iPhone"):
        self.serial, self.name, self.trusted, self.kind = serial, name, trusted, kind
        self.answers = list(answers)  # to each request to be trusted; when they run out, the owner has tapped Trust
        self.asked = 0
        self.is_usb = True

    def matches_udid(self, udid):
        return udid == self.serial


class Client:
    def __init__(self, plug):
        self.plug, self.paired, self.display_name, self.service = plug, plug.trusted, "iPhone 16 Pro Max", None
        self.short_info = {"UniqueDeviceID": plug.serial, "DeviceName": plug.name, "ProductType": "iPhone17,2", "DeviceClass": plug.kind}

    async def pair(self, timeout, private_key):
        assert timeout == 0
        self.plug.asked += 1
        if self.plug.answers:
            raise self.plug.answers.pop(0)
        self.plug.trusted = True

    async def close(self):
        pass


@pytest.fixture
def plugs(monkeypatch):
    plugs = []

    async def list_devices():
        return list(plugs)

    async def create(serial, connection_type, autopair):
        assert not autopair, "looking at a phone must never ask its owner anything"
        plug = next((p for p in plugs if p.serial == serial), None)
        if not plug:
            raise ex.NoDeviceConnectedError()
        return Client(plug)

    async def close(service):
        pass

    real = asyncio.sleep
    monkeypatch.setattr(device, "cable", device.Cable())
    monkeypatch.setattr(server, "cable", device.cable)
    monkeypatch.setattr(device.usbmux, "list_devices", list_devices)
    monkeypatch.setattr(device, "create_using_usbmux", create)
    monkeypatch.setattr(device, "_quietly_close", close)
    monkeypatch.setattr(device.asyncio, "sleep", lambda s: real(0.01))
    return plugs


def chosen():
    client, plug = run(RealPhone._choose())
    assert client.paired
    return plug.serial


def test_a_phone_this_pc_has_never_seen(plugs):
    plugs.append(Plug("NEW", answers=[ex.PasswordRequiredError(), ex.PairingDialogResponsePendingError(), ex.PairingDialogResponsePendingError()]))
    assert chosen() == "NEW" and plugs[0].asked == 4


def test_the_owner_is_told_what_to_do_while_the_phone_waits(plugs):
    plugs.append(Plug("NEW", "Asha's iPhone", answers=[ex.PasswordRequiredError()] * 3 + [ex.PairingDialogResponsePendingError()] * 500))

    async def go():
        state = server.State()
        loop, seen = asyncio.create_task(state.run()), []
        for _ in range(300):
            await asyncio.sleep(0.01)
            now = state.snapshot()
            if (now["status"], (now["asking"] or {}).get("name")) not in seen:
                seen.append((now["status"], (now["asking"] or {}).get("name")))
            if now["status"] == "untrusted":
                break
        plugs.clear()
        for _ in range(300):
            await asyncio.sleep(0.01)
            if state.snapshot()["status"] == "no_phone":
                break
        loop.cancel()
        return seen, state.snapshot()

    seen, after = run(go())
    assert seen[-1] == ("untrusted", "Asha's iPhone") and ("locked", "Asha's iPhone") in seen
    assert after["status"] == "no_phone" and not after["phones"] and not after["asking"]


def test_a_phone_that_is_ready_goes_before_one_that_is_not(plugs):
    plugs += [Plug("LOCKED", answers=[ex.PasswordRequiredError()] * 99), Plug("READY", trusted=True)]
    assert chosen() == "READY" and not plugs[0].asked
    assert [(p.udid, p.state) for p in device.cable.phones] == [("LOCKED", "untrusted"), ("READY", "ready")]


def test_the_chosen_phone_goes_before_all_others(plugs):
    plugs += [Plug("A", trusted=True), Plug("B", trusted=True), Plug("C")]
    device.cable.prefer = "B"
    assert chosen() == "B"
    device.cable.prefer = "C"
    assert chosen() == "C" and plugs[2].asked == 1
    device.cable.prefer = "GONE"
    assert chosen() == "A"


def test_choosing_another_phone_ends_the_wait_for_the_first(plugs):
    plugs += [Plug("A", answers=[ex.PairingDialogResponsePendingError()] * 9999), Plug("B", answers=[ex.PairingDialogResponsePendingError()] * 9999)]

    async def go():
        waiting = asyncio.create_task(RealPhone._choose())
        while not plugs[0].asked:
            await asyncio.sleep(0.01)
        device.cable.prefer = "B"
        with pytest.raises(PhoneProblem):
            await asyncio.wait_for(waiting, 5)
        plugs[1].answers.clear()
        return (await RealPhone._choose())[1].serial

    assert run(go()) == "B"


def test_a_ready_phone_plugged_in_meanwhile_ends_the_wait(plugs):
    plugs.append(Plug("A", answers=[ex.PairingDialogResponsePendingError()] * 9999))

    async def go():
        waiting = asyncio.create_task(RealPhone._choose())
        while not plugs[0].asked:
            await asyncio.sleep(0.01)
        plugs.append(Plug("B", trusted=True))
        with pytest.raises(PhoneProblem):
            await asyncio.wait_for(waiting, 5)
        return (await RealPhone._choose())[1].serial

    assert run(go()) == "B"


@pytest.mark.parametrize("answer,state", [(ex.UserDeniedPairingError(), "denied"), (ex.ConnectionTerminatedError(), "no_phone"), (ex.PairingError(), "untrusted")])
def test_other_answers(plugs, answer, state):
    plugs.append(Plug("A", answers=[answer]))
    with pytest.raises(PhoneProblem) as e:
        run(RealPhone._choose())
    assert e.value.state == state


def test_a_watch_or_nothing_is_no_phone(plugs):
    for plugged in ([], [Plug("W", trusted=True, kind="Watch")]):
        plugs[:] = plugged
        with pytest.raises(PhoneProblem) as e:
            run(RealPhone._choose())
        assert e.value.state == "no_phone"


def test_an_ipad_works_too(plugs):
    plugs.append(Plug("PAD", trusted=True, kind="iPad"))
    assert chosen() == "PAD" and device.cable.phones[0].kind == "iPad"


def test_phones_plugged_in_later_can_be_chosen(plugs):
    plugs.append(Plug("A", trusted=True))
    assert chosen() == "A"
    plugs.append(Plug("B", "Second"))
    run(device.cable.refresh())
    assert [p.name for p in device.cable.phones] == ["Test iPhone", "Second"] and not plugs[1].asked
    plugs.pop()
    run(device.cable.refresh())
    assert len(device.cable.phones) == 1


def test_switching_waits_for_a_copy(plugs, tmp_path):
    phone = Builder(tmp_path / "phone").finish()

    async def go():
        async def connect():
            return phone
        state = server.State(connect=connect)
        await state.step()
        app = server.build(state, "key", 1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1:1", cookies={server.COOKIE: "key"}) as web:
            state.sending = 1
            busy = await web.post("/api/phone", json={"udid": "B"})
            still = state.phone
            state.sending = 0
            free = await web.post("/api/phone", json={"udid": "B"})
        return busy, still, free, state

    busy, still, free, state = run(go())
    assert busy.status_code == 400 and "Wait until" in busy.json()["error"] and still is phone
    assert free.status_code == 204 and state.phone is None and device.cable.prefer == "B"
    assert isinstance(state.snapshot(), dict)
