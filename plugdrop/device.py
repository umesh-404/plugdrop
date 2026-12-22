"""Connection to the iPhone through Apple's USB service (installed by "Apple Devices").

Everything under the photo library is only ever read. The only writes this program
makes on the phone are files the user sends into an app's own Documents folder.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric import rsa
from pymobiledevice3 import exceptions as ex
from pymobiledevice3 import usbmux
from pymobiledevice3.lockdown import LockdownClient, create_using_usbmux
from pymobiledevice3.services.afc import AfcService
from pymobiledevice3.services.amfi import AmfiService
from pymobiledevice3.services.house_arrest import HouseArrestService
from pymobiledevice3.services.installation_proxy import InstallationProxyService
from pymobiledevice3.services.springboard import SpringBoardServicesService

from .fastlane import FastLane, Pulse

log = logging.getLogger("plugdrop.device")

# The iPhone serves the connection opened last first, and lets older ones wait for as long as that one is busy.
# So the copying lanes are opened first, and the connections for thumbnails, checksums and control after them:
# they get their answers at once, and copying uses whatever the cable has left.
BULK_CONNECTIONS = 4
BIG = 16 << 20  # bytes; on a slow cable such files are copied one at a time, on the lane that yields to all others
SLOW = 80e6  # bytes/s; USB 2 manages about 40
PATIENCE = 15  # seconds
GLANCE = 8  # seconds a phone gets to say who it is
ASKING = 60  # seconds to wait for "Trust" before looking again at what is plugged in
KEEP_OPEN = 60  # seconds an app's folder stays open after its last use

# Models whose USB-C port runs at 10 Gb/s. Only used to word the slow-cable hint.
USB3_MODELS = {
    "iPhone16,1", "iPhone16,2",  # 15 Pro, 15 Pro Max
    "iPhone17,1", "iPhone17,2",  # 16 Pro, 16 Pro Max
    "iPhone18,1", "iPhone18,2",  # 17 Pro, 17 Pro Max
    "iPhone19,2",  # 18 Pro
}

# A lost cable shows up as any of these, depending on what was in flight.
LOST = (
    ex.ConnectionTerminatedError,
    ex.ConnectionFailedError,
    ex.NoDeviceConnectedError,
    ex.DeviceNotFoundError,
    ConnectionError,
    asyncio.IncompleteReadError,
)


class PhoneProblem(Exception):
    """The phone can't be used right now. `state` tells the interface which help to show."""

    def __init__(self, state: str, message: str = ""):
        super().__init__(message or state)
        self.state = state


class Phone:
    """What the rest of the program needs from a phone. Tests provide a simulated one."""

    udid: str
    name: str
    model: str
    product: str
    ios: str
    kind = "iPhone"  # or iPad, iPod

    def media(self):
        """Connection for small, interactive reads such as thumbnails."""
        raise NotImplementedError

    def bulk(self, n: int):
        """One of several connections reserved for large copies."""
        raise NotImplementedError

    @asynccontextmanager
    async def reader(self, n: int, size: int, stopped=lambda: False):
        """The connection that copying lane `n` should use for a file of this size. None if `stopped` while waiting."""
        yield self.bulk(n)

    async def freshen(self) -> None:
        """Call after opening another connection for a long copy: keeps small requests ahead of it."""

    def checker(self):
        """Connection used for on-device checksums, so they never hold up a copy."""
        raise NotImplementedError

    def app_files(self, bundle_id: str):
        """Async context manager giving file access to one app's shared folder."""
        raise NotImplementedError

    async def apps(self) -> list[dict]:
        raise NotImplementedError

    async def app_icon(self, bundle_id: str) -> bytes | None:
        """The app's Home Screen icon as PNG."""
        raise NotImplementedError

    async def storage(self) -> dict:
        raise NotImplementedError

    async def usage(self) -> dict:
        """What takes up the space: photos, and each app. Takes the phone several seconds."""
        raise NotImplementedError

    async def alive(self) -> bool:
        """Whether the phone is still plugged in."""
        raise NotImplementedError

    async def developer_mode(self) -> bool:
        """Whether the phone lets a computer see and control its screen."""
        raise NotImplementedError

    async def offer_developer_mode(self) -> None:
        """Make the switch for it appear in the phone's settings. iOS hides it until a computer asks."""
        raise NotImplementedError

    def screen_command(self) -> list[str]:
        """What to start the program with, so that it shows this phone's screen."""
        raise NotImplementedError

    async def look_around(self) -> None:
        """Notice other phones that are plugged in or taken away meanwhile."""

    async def repair(self) -> bool:
        """Reopen whatever connections have stopped answering. False if the phone can't be reached."""
        return await answers(self.media()) and await answers(self.checker())

    def pace(self, speed: float) -> None:
        """Suit the copying to the cable's speed in bytes/s."""

    async def close(self) -> None:
        raise NotImplementedError


async def answers(afc) -> bool:
    """Whether a connection still works. It may have to wait behind checksums of large videos, or for a full cable."""
    try:
        async with asyncio.timeout(PATIENCE):
            await afc.stat("/DCIM")
        return True
    except (TimeoutError, *LOST):
        return False
    except Exception:  # an answer, even if not a pleasant one
        return True


class Turns:
    """Lets one request at a time use the phone's control connection, which mixes up answers otherwise."""

    def __init__(self, request):
        self._request, self._lock, self._owner = request, asyncio.Lock(), None

    async def __call__(self, *args, **kwargs):
        me = asyncio.current_task()
        if self._owner is me:  # reconnecting makes requests of its own
            return await self._request(*args, **kwargs)
        async with self._lock:
            self._owner = me
            try:
                return await self._request(*args, **kwargs)
            finally:
                self._owner = None


class AppFolder:
    """An app's folder that is open on the phone."""

    def __init__(self, service: HouseArrestService):
        self.service, self.users, self.broken, self.turn = service, 0, False, None


@dataclass
class Plugged:
    """An iPhone or iPad on the cable, whether or not it lets this PC in."""

    udid: str
    name: str = "iPhone"
    model: str = ""
    kind: str = "iPhone"  # or iPad, iPod
    state: str = "ready"  # ready, untrusted, locked, denied, error

    def public(self) -> dict:
        return {"udid": self.udid, "name": self.name, "model": self.model, "kind": self.kind, "state": self.state}


class Cable:
    """What is plugged in, and which one the user wants. The interface shows this while a phone isn't ready yet."""

    def __init__(self):
        self.prefer = ""  # the UDID to connect to if several are plugged in
        self.phones: list[Plugged] = []
        self.waiting: Plugged | None = None  # the one that has to be unlocked or trusted first
        self._known: dict[str, Plugged] = {}

    async def devices(self) -> list:
        """The devices on the cable, the preferred one first."""
        try:
            found = [d for d in await usbmux.list_devices() if d.is_usb]
        except (ex.ConnectionFailedToUsbmuxdError, ConnectionError, OSError) as e:
            raise PhoneProblem("no_service", str(e)) from e
        return sorted(found, key=lambda d: not d.matches_udid(self.prefer))

    async def look(self, device) -> tuple[Plugged | None, LockdownClient | None]:
        """Ask a device who it is, without asking its owner anything. With the connection if it lets this PC in."""
        client = None
        try:
            async with asyncio.timeout(GLANCE):
                client = await create_using_usbmux(serial=device.serial, connection_type="USB", autopair=False)
            seen = self._known[device.serial] = describe(client, device.serial)
            if seen.kind not in ("iPhone", "iPad", "iPod"):
                await _quietly_close(client)
                return None, None
            if client.paired:
                return seen, client
            seen.state = "untrusted"
            await _quietly_close(client)
        except LOST:
            return None, None  # unplugged this very moment
        except Exception as e:
            log.info("a device doesn't answer yet: %r", e)
            seen = self._known.setdefault(device.serial, Plugged(device.serial))
            seen.state = "locked" if isinstance(e, ex.PasswordRequiredError) else "error"
        return seen, None

    async def refresh(self) -> None:
        """Keep the list current while a phone is in use, so that another one can be chosen."""
        try:
            devices = await self.devices()
        except PhoneProblem:
            return
        serials = {d.serial for d in devices}
        self._known = {k: v for k, v in self._known.items() if k in serials}
        for d in devices:
            if d.serial not in self._known:
                _, client = await self.look(d)
                if client:
                    await _quietly_close(client)
        self.phones = [self._known[d.serial] for d in devices if d.serial in self._known and self._known[d.serial].kind in ("iPhone", "iPad", "iPod")]


def describe(client, serial: str) -> Plugged:
    info = client.short_info
    kind = info.get("DeviceClass") or "iPhone"
    return Plugged(info.get("UniqueDeviceID") or serial, info.get("DeviceName") or kind, client.display_name or info.get("ProductType") or kind, kind)


cable = Cable()


class RealPhone(Phone):
    def __init__(self, lockdown):
        info = lockdown.short_info
        self._lockdown = lockdown
        lockdown._request = Turns(lockdown._request)
        self._repairing = asyncio.Lock()
        self._slow = True
        self._big = asyncio.Lock()
        self._pulse = Pulse()
        self._device = None
        self.udid = info["UniqueDeviceID"] or ""
        self.name = info["DeviceName"] or "iPhone"
        self.product = info["ProductType"] or ""
        self.kind = info.get("DeviceClass") or "iPhone"
        self.model = lockdown.display_name or self.product or "iPhone"
        self.ios = info["ProductVersion"] or ""
        self._services: list[AfcService] = []  # thumbnails and other small reads; checksums
        self._standard: list[AfcService] = []  # stand in for the fast lanes if those can't be used
        self._folders: dict[str, AppFolder] = {}
        self._opening: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._retiring: set[asyncio.Task] = set()
        self._lanes: list[FastLane] = []
        self._closed = False

    @classmethod
    async def connect(cls) -> "RealPhone":
        lockdown, device = await cls._choose()
        cable.waiting = None
        phone = cls(lockdown)
        phone._device = device
        try:
            try:
                for _ in range(BULK_CONNECTIONS):
                    phone._lanes.append(await phone._open_lane())
            except ex.PasswordRequiredError:
                raise
            except Exception as e:
                log.warning("fast lanes unavailable, using the standard route: %r", e)
                for lane in phone._lanes:
                    await lane.close()
                phone._lanes.clear()
                for _ in range(BULK_CONNECTIONS):
                    phone._standard.append(await phone._open_service())
            await phone.freshen()
        except ex.PasswordRequiredError as e:  # trusted, but not unlocked since it was switched on
            await phone.close()
            raise PhoneProblem("locked") from e
        except BaseException:
            await phone.close()
            raise
        return phone

    @classmethod
    async def _choose(cls):
        """The phone to use: the one asked for, else the first that lets this PC in, else one that still has to."""
        devices = await cable.devices()
        looks = await asyncio.gather(*(cable.look(d) for d in devices))
        found = [(seen, client, d) for (seen, client), d in zip(looks, devices) if seen]
        cable.phones = [seen for seen, *_ in found]
        if not found:
            cable.waiting = None
            raise PhoneProblem("no_phone")
        asked = found[0][2].matches_udid(cable.prefer)
        chosen = found[0] if asked else next((f for f in found if f[1]), found[0])
        for _, client, _ in found:
            if client and client is not chosen[1]:
                await _quietly_close(client)
        seen, client, device = chosen
        return client or await cls._ask(seen, device), device

    @staticmethod
    async def _ask(seen: Plugged, device) -> LockdownClient:
        """Have the phone ask its owner to trust this PC, and wait for the answer."""
        others = {d.serial for d in await cable.devices()}
        client = None
        try:
            async with asyncio.timeout(GLANCE):
                client = await create_using_usbmux(serial=device.serial, connection_type="USB", autopair=False)
            key = await asyncio.to_thread(rsa.generate_private_key, public_exponent=65537, key_size=2048)
            asked, end = cable.prefer, time.monotonic() + ASKING
            while time.monotonic() < end:
                try:
                    async with asyncio.timeout(GLANCE):
                        await client.pair(timeout=0, private_key=key)
                    seen.state = "ready"
                    await _quietly_close(client)
                    async with asyncio.timeout(GLANCE):
                        client = await create_using_usbmux(serial=device.serial, connection_type="USB", autopair=False)
                    if not client.paired:
                        raise PhoneProblem("untrusted")
                    fresh, client = client, None
                    return fresh
                except ex.PairingDialogResponsePendingError:
                    seen.state = "untrusted"
                except ex.PasswordRequiredError:
                    seen.state = "locked"
                cable.waiting = seen
                await asyncio.sleep(1)
                if cable.prefer != asked or {d.serial for d in await cable.devices()} != others:
                    break  # another phone was chosen, plugged in or taken away: look again
            raise PhoneProblem(seen.state)
        except ex.UserDeniedPairingError as e:
            seen.state = "denied"
            raise PhoneProblem("denied") from e
        except ex.PasswordRequiredError as e:
            seen.state = "locked"
            raise PhoneProblem("locked") from e
        except (ex.PairingError, ex.NotPairedError, ex.NotTrustedError, TimeoutError) as e:
            seen.state = "untrusted"
            raise PhoneProblem("untrusted") from e
        except LOST as e:
            cable.waiting = None
            raise PhoneProblem("no_phone", str(e)) from e
        finally:
            if client:
                await _quietly_close(client)

    async def _open_service(self) -> AfcService:
        service = AfcService(self._lockdown)
        await service.__aenter__()
        return service

    async def freshen(self) -> None:
        async with self._repairing:
            await self._freshen()

    async def _freshen(self) -> None:
        """Open the control connection and those for small requests anew, which puts them first in line."""
        old_control, old_services, services = self._lockdown, self._services, []
        control = None
        try:
            async with asyncio.timeout(PATIENCE):
                control = await create_using_usbmux(serial=self.udid, connection_type="USB", autopair=False)
                control._request = Turns(control._request)
                for _ in range(2):
                    services.append(AfcService(control))
                    await services[-1].__aenter__()
            if self._closed:
                raise ConnectionError("The iPhone was disconnected.")
        except BaseException as e:
            for service in (*services, control):
                if service:
                    self._later(_quietly_close(service))
            if isinstance(e, TimeoutError):
                raise ConnectionError("The iPhone stopped answering.") from None
            raise
        self._lockdown, self._services = control, services
        for service in (*old_services, old_control):
            self._later(_retire(service))  # whoever is still using it gets to finish

    async def _open_lane(self) -> FastLane:
        attributes = await self._lockdown.get_service_connection_attributes(AfcService.SERVICE_NAME)
        if attributes.get("EnableServiceSSL"):
            raise RuntimeError("this iOS encrypts file access")
        sock = await self._device.connect(attributes["Port"])
        sock.setblocking(True)
        lane = FastLane(sock, self._pulse)
        try:
            await lane.check("/PhotoData/Photos.sqlite", b"SQLite format 3")
        except BaseException:
            await lane.close()
            raise
        return lane

    def pace(self, speed: float) -> None:
        self._slow = speed < SLOW

    @asynccontextmanager
    async def reader(self, n: int, size: int, stopped=lambda: False):
        if not self._lanes or not self._slow:
            yield self.bulk(n)
        elif size < BIG:
            yield self._lanes[1 + n % (BULK_CONNECTIONS - 1)]
        else:
            turn = asyncio.ensure_future(self._big.acquire())  # another copy may be busy with a huge file
            try:
                while not (await asyncio.wait([turn], timeout=0.1))[0]:
                    if stopped():
                        break
                yield self._lanes[0] if turn.done() else None
            finally:
                if not turn.cancel():  # it had been our turn
                    self._big.release()

    async def repair(self) -> bool:
        async with self._repairing:
            if self._closed:
                return False
            broken = [n for n, lane in enumerate(self._lanes) if lane.broken]
            services = () if broken else (*self._services, *self._standard)  # those are opened anew in any case
            working = await asyncio.gather(*(answers(s) for s in services))
            if all(working) and not broken:
                return True
            log.warning("reopening connections: %s of %s answer, fast lanes %s are broken", sum(working), len(working), broken)
            try:
                async with asyncio.timeout(PATIENCE):
                    await self._freshen()  # the old control connection may be what is broken
                    for n in broken:
                        old, self._lanes[n] = self._lanes[n], await self._open_lane()
                        await old.close()
                    if self._standard:
                        self._standard = [await self._open_service() for _ in self._standard]
                    if broken or self._standard:
                        await self._freshen()  # those are newer now, so step in front of them again
                return not self._closed
            except Exception as e:
                log.warning("the connections could not be repaired: %r", e)
                return False

    def media(self):
        return self._service(0)

    def checker(self):
        return self._service(1)

    def _service(self, n: int) -> AfcService:
        if self._closed:  # a closed service would quietly reopen itself
            raise ConnectionError("The iPhone was disconnected.")
        return self._services[n]

    def bulk(self, n: int):
        return self._lanes[n % BULK_CONNECTIONS] if self._lanes else self._standard[n % BULK_CONNECTIONS]

    @asynccontextmanager
    async def app_files(self, bundle_id: str):
        # iOS takes a second to open an app's folder, so it stays open for a while for the next request.
        async with self._opening[bundle_id]:
            if self._closed:
                raise ConnectionError("The iPhone was disconnected.")
            if not (folder := self._folders.get(bundle_id)):
                service = await HouseArrestService.create(self._lockdown, bundle_id, documents_only=True)
                folder = self._folders[bundle_id] = AppFolder(service)
            folder.users += 1
        try:
            yield folder.service
        except LOST:
            folder.broken = True
            raise
        finally:
            folder.users -= 1
            if folder.broken:
                self._shut(bundle_id, folder)
            elif not folder.users:
                turn = folder.turn = object()
                asyncio.get_running_loop().call_later(KEEP_OPEN, lambda: folder.turn is turn and not folder.users and self._shut(bundle_id, folder))

    def _shut(self, bundle_id: str, folder: "AppFolder") -> None:
        if self._folders.get(bundle_id) is folder:
            del self._folders[bundle_id]
        if not folder.users and not self._closed:
            self._later(_quietly_close(folder.service))

    def _later(self, work) -> None:
        """Do something nobody needs to wait for."""
        task = asyncio.create_task(work)
        self._retiring.add(task)
        task.add_done_callback(self._retiring.discard)

    async def apps(self) -> list[dict]:
        async with InstallationProxyService(self._lockdown) as proxy:
            found = await proxy.get_apps("Any")
        items, few = {}, asyncio.Semaphore(12)

        async def look(bundle: str) -> None:
            async with few:
                try:
                    async with self.app_files(bundle) as afc:
                        items[bundle] = sum(not n.startswith(".") for n in await afc.listdir("/Documents"))
                except LOST:
                    raise
                except (ex.PyMobileDevice3Exception, OSError):
                    if not bundle.startswith("com.apple."):  # some of Apple's own apps claim to share files but refuse
                        items[bundle] = 0

        await asyncio.gather(*(look(b) for b, a in found.items() if a.get("UIFileSharingEnabled")))
        apps = [
            {
                "id": bundle,
                "name": a.get("CFBundleDisplayName") or a.get("CFBundleName") or bundle,
                # Such apps also show their folder in the iPhone's own Files app.
                "in_files": bool(a.get("LSSupportsOpeningDocumentsInPlace")),
                "items": items[bundle],
            }
            for bundle, a in found.items()
            if bundle in items
        ]
        return sorted(apps, key=lambda a: a["name"].casefold())

    async def app_icon(self, bundle_id: str) -> bytes | None:
        async with SpringBoardServicesService(self._lockdown) as board:
            return await board.get_icon_pngdata(bundle_id)

    async def storage(self) -> dict:
        info = await self.media().get_device_info()
        return {"total": int(info["FSTotalBytes"]), "free": int(info["FSFreeBytes"])}

    async def usage(self) -> dict:
        disk = await self._lockdown.get_value("com.apple.disk_usage.factory") or {}
        async with InstallationProxyService(self._lockdown) as proxy:
            found = await proxy.get_apps("Any", calculate_sizes=True)
        apps = [{"id": bundle, "name": a.get("CFBundleDisplayName") or a.get("CFBundleName") or bundle,
                 "app": int(a.get("StaticDiskUsage") or 0), "data": int(a.get("DynamicDiskUsage") or 0)}
                for bundle, a in found.items()]
        return {"photos": int(disk.get("CameraUsage") or 0), "apps": [a for a in apps if a["app"] + a["data"]]}

    async def alive(self) -> bool:
        try:
            return any(d.is_usb and d.matches_udid(self.udid) for d in await usbmux.list_devices())
        except Exception:
            return False

    async def look_around(self) -> None:
        await cable.refresh()

    async def developer_mode(self) -> bool:
        return bool(await self._lockdown.get_developer_mode_status())

    async def offer_developer_mode(self) -> None:
        await AmfiService(self._lockdown).reveal_developer_mode_option_in_ui()

    def screen_command(self) -> list[str]:
        return ["--screen", self.udid]

    async def close(self) -> None:
        self._closed = True
        for task in self._retiring:
            task.cancel()
        services = (*(f.service for f in self._folders.values()), *self._services, *self._standard, self._lockdown)
        await asyncio.gather(*(lane.close() for lane in self._lanes), *(_quietly_close(s) for s in services))


async def _refuse(*args, **kwargs):
    raise ConnectionError("This connection has been closed.")


async def _quietly_close(service) -> None:
    # Left alone, a closed connection reopens itself for the next request, and an app's folder reopens as a
    # connection that isn't attached to any app and never answers.
    if isinstance(service, LockdownClient):
        service._request = _refuse
    else:
        service.connect = _refuse
    try:
        await asyncio.wait_for(service.close() if isinstance(service, LockdownClient) else service.aclose(), 3)
    except Exception as e:
        log.debug("closing connection: %s", e)


async def _retire(service) -> None:
    try:
        await asyncio.sleep(PATIENCE)
    finally:
        await _quietly_close(service)
