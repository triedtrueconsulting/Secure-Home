"""Pairs with a worker's phone once, to learn the key that identifies it.

This runs in the control center, as root, only while someone enrolls a phone.
It starts the standard Linux Bluetooth service, shows up as "Secure-Home" on the
phone, and asks for a matching code so that a stranger's phone can't be enrolled
by accident. Then it forgets the pairing, keeping only the identity key, and
gives the adapter back to the sensor.

Starting bluetooth.service stops the sensor, because its unit conflicts with it.
"""

import asyncio
import configparser
import logging
import subprocess
import threading
from pathlib import Path

from . import bluetooth_phones as phones

log = logging.getLogger("bluetooth")

BONDS = Path("/var/lib/bluetooth")
SENSOR = "secure-home-bluetooth.service"
RESUME = "secure-home-bluetooth-resume"
SECONDS = 150
BLUEZ = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
ROOT = "/securehome"
HEART_RATE = "0000180d-0000-1000-8000-00805f9b34fb"  # iPhones list this kind
MEASUREMENT = "00002a37-0000-1000-8000-00805f9b34fb"


class PairingError(Exception):
    """Carries a message for the person enrolling the phone."""


class Busy(PairingError):
    """The Bluetooth service is in the middle of something. Try again."""


def _run(*command: str) -> bool:
    try:
        return subprocess.run(command, timeout=30, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired) as error:
        log.warning("%s failed: %s", command[0], error)
        return False


def start_services() -> None:
    # If this program dies, the sensor still comes back and pairing ends.
    _run("systemctl", "stop", f"{RESUME}.timer")
    delay = f"--on-active={SECONDS + 60}"
    resume = ("systemctl", "start", SENSOR)
    if not _run("systemd-run", "--collect", f"--unit={RESUME}", delay, *resume):
        raise PairingError("Pairing could not start on this computer")
    if not _run("systemctl", "start", "bluetooth.service"):
        raise PairingError("The Bluetooth service did not start")


def stop_services() -> None:
    _run("systemctl", "stop", "bluetooth.service")
    _run("systemctl", "start", SENSOR)
    _run("systemctl", "stop", f"{RESUME}.timer")


def read_key(address: str, first_address: str) -> bytes | None:
    """Read the identity key that the Bluetooth service saved for a phone."""
    for info in BONDS.glob(f"*/{address}/info"):
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.read(info)
        text = parser.get("IdentityResolvingKey", "Key", fallback="")
        stored = bytes.fromhex(text.removeprefix("0x"))
        if len(stored) != 16 or not any(stored):
            return None
        # It is saved lowest byte first. The address the phone first used shows
        # whether that holds.
        for key in (stored[::-1], stored):
            if phones.matches(phones.expand_key(key), first_address):
                return key
        return stored[::-1]
    return None


class Pairing:
    """One attempt at a time, followed by the page through status()."""

    def __init__(self):
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.state: dict | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.answer: asyncio.Future | None = None
        self.task: asyncio.Task | None = None

    def status(self) -> dict | None:
        return self.state

    def _show(self, step: str, **details) -> None:
        self.state = {"step": step, "name": self.state["name"], **details}

    def start(self, name: str) -> None:
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError("A phone is already being paired")
            self.state = {"step": "starting", "name": name}
            self.thread = threading.Thread(target=self._work, args=(name,), daemon=True)
            self.thread.start()

    def reply(self, value) -> None:
        """The person confirmed the code (True or False) or typed it (a number)."""
        answer, loop = self.answer, self.loop
        if answer is None or loop is None:
            raise ValueError("Nothing is waiting for a code")
        loop.call_soon_threadsafe(
            lambda: None if answer.done() else answer.set_result(value)
        )

    def cancel(self) -> None:
        loop, task = self.loop, self.task
        if loop and task and self.thread.is_alive():
            loop.call_soon_threadsafe(task.cancel)
        else:
            self.state = None

    def _work(self, name: str) -> None:
        try:
            asyncio.run(self._attempt(name))
            self._show("done")
        except PairingError as error:
            self._show("failed", message=str(error))
        except TimeoutError:
            self._show("failed", message="No phone finished pairing in time")
        except asyncio.CancelledError:
            self.state = None
        except Exception:
            log.exception("Pairing failed")
            self._show("failed", message="Pairing stopped unexpectedly. Try again")
        finally:
            self.loop = self.task = self.answer = None

    async def _attempt(self, name: str) -> None:
        self.loop = asyncio.get_running_loop()
        self.task = asyncio.current_task()
        try:
            await asyncio.to_thread(start_services)
            async with asyncio.timeout(SECONDS):
                key = await Session(self).run()
            phones.add(name, key)
        finally:
            await asyncio.shield(asyncio.to_thread(stop_services))

    async def ask(self, step: str, **details):
        self.answer = asyncio.get_running_loop().create_future()
        self._show(step, **details)
        try:
            return await self.answer
        finally:
            self.answer = None
            self._show("saving")


class Session:
    """The conversation with the Bluetooth service over D-Bus."""

    def __init__(self, pairing: Pairing):
        self.pairing = pairing
        self.phone: str | None = None  # the first phone to reach a code
        self.paired: asyncio.Future | None = None
        self.tasks: set[asyncio.Task] = set()

    async def run(self) -> bytes:
        # Loaded here so that the rest of the page works without it.
        from dbus_next import BusType
        from dbus_next.aio import MessageBus

        self.paired = asyncio.get_running_loop().create_future()
        self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        adapter = None
        try:
            self.bus.add_message_handler(self._message)
            await self._watch_signals()
            adapter = await self._adapter()
            await self._advertise(adapter)
            self.pairing._show("waiting")
            device = await self.paired
            key = await self._key(device)
            if key is None:
                raise PairingError(
                    "This phone did not share its identity key. Use a tag instead"
                )
            return key
        finally:
            for task in self.tasks:
                task.cancel()
            if adapter and self.phone:
                await self._forget(adapter)
            self.bus.disconnect()

    async def call(self, path, interface, member, signature="", *body):
        from dbus_next import Message, MessageType

        answer = await self.bus.call(
            Message(
                destination=BLUEZ,
                path=path,
                interface=interface,
                member=member,
                signature=signature,
                body=list(body),
            )
        )
        if answer.message_type == MessageType.ERROR:
            busy = answer.error_name in (
                "org.bluez.Error.Busy",
                "org.bluez.Error.InProgress",
                "org.bluez.Error.NotReady",
            )
            raise (Busy if busy else PairingError)(
                f"Bluetooth refused: {answer.error_name}"
            )
        return answer.body

    async def _patient_call(self, *arguments):
        """The service refuses changes while it is still turning the adapter on."""
        for _ in range(20):
            try:
                return await self.call(*arguments)
            except Busy:
                await asyncio.sleep(0.5)
        return await self.call(*arguments)

    async def _watch_signals(self) -> None:
        from dbus_next import Message

        for interface in ("Properties", "ObjectManager"):
            await self.bus.call(
                Message(
                    destination="org.freedesktop.DBus",
                    path="/org/freedesktop/DBus",
                    interface="org.freedesktop.DBus",
                    member="AddMatch",
                    signature="s",
                    body=[
                        f"type='signal',interface='org.freedesktop.DBus.{interface}'"
                    ],
                )
            )

    async def _adapter(self) -> str:
        for _ in range(20):  # the adapter shows up shortly after the service
            try:
                (objects,) = await self.call(
                    "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"
                )
            except PairingError:
                objects = {}
            for path, interfaces in objects.items():
                if ADAPTER in interfaces:
                    return path
            await asyncio.sleep(0.5)
        raise PairingError("No Bluetooth adapter was found in the netbook")

    async def _advertise(self, adapter: str) -> None:
        from dbus_next import Variant

        for path, interface in make_interfaces().items():
            self.bus.export(path, interface)
        properties = "org.freedesktop.DBus.Properties"
        for name, value in (
            ("Powered", Variant("b", True)),
            ("Alias", Variant("s", "Secure-Home")),
            ("Pairable", Variant("b", True)),
        ):
            await self._patient_call(
                adapter, properties, "Set", "ssv", ADAPTER, name, value
            )
        manager = "org.bluez.AgentManager1"
        agent = f"{ROOT}/agent"
        await self._patient_call(
            "/org/bluez", manager, "RegisterAgent", "os", agent, "KeyboardDisplay"
        )
        await self._patient_call(
            "/org/bluez", manager, "RequestDefaultAgent", "o", agent
        )
        await self._patient_call(
            adapter,
            "org.bluez.GattManager1",
            "RegisterApplication",
            "oa{sv}",
            f"{ROOT}/app",
            {},
        )
        await self._patient_call(
            adapter,
            "org.bluez.LEAdvertisingManager1",
            "RegisterAdvertisement",
            "oa{sv}",
            f"{ROOT}/advertisement",
            {},
        )

    def _message(self, message):
        if message.path == f"{ROOT}/agent" and message.interface == "org.bluez.Agent1":
            self._start(self._agent(message))
            return True
        self._signal(message)
        return None

    def _start(self, work) -> None:
        task = asyncio.ensure_future(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _agent(self, message) -> None:
        """Answer the Bluetooth service's questions about codes.

        Pairing without a code (RequestAuthorization) is always refused.
        """
        from dbus_next import Message

        signature, body, accepted = "", [], False
        if message.member == "RequestConfirmation":
            device, number = message.body
            answer = await self.code(device, "confirm", code=f"{number:06d}")
            accepted = answer is True
        elif message.member == "RequestPasskey":
            answer = await self.code(message.body[0], "enter")
            if not isinstance(answer, bool):
                signature, body, accepted = "u", [answer], True
        elif message.member == "DisplayPasskey":
            device, number, _ = message.body
            if self.phone in (None, device):
                self.phone = device
                self.pairing._show("show", code=f"{number:06d}")
                accepted = True
        elif message.member == "Cancel":
            answer = self.pairing.answer
            if answer and not answer.done():
                answer.set_result(False)
            accepted = True
        elif message.member == "Release":
            accepted = True
        if accepted:
            reply = Message.new_method_return(message, signature, body)
        else:
            reply = Message.new_error(message, "org.bluez.Error.Rejected", "Refused")
        await self.bus.send(reply)

    def _signal(self, message) -> None:
        # A phone seen for the first time is announced already connected.
        if message.member == "PropertiesChanged":
            path = message.path
            interface, changed = message.body[0], message.body[1]
        elif message.member == "InterfacesAdded":
            path, interface = message.body[0], DEVICE
            changed = message.body[1].get(DEVICE, {})
        else:
            return
        if interface != DEVICE:
            return
        if "Connected" in changed and changed["Connected"].value and not self.phone:
            self._start(self._request_pairing(path))
        if path != self.phone or self.paired.done():
            return
        if "Paired" in changed and changed["Paired"].value:
            self.paired.set_result(path)
        elif "Connected" in changed and not changed["Connected"].value:
            self._release()

    async def _request_pairing(self, path: str) -> None:
        try:
            await self.call(path, DEVICE, "Pair")
        except PairingError as error:
            # The phone may have started pairing itself, which is just as good.
            log.info("%s", error)

    def _release(self) -> None:
        """Let the phone, or another one, try again."""
        self.phone = None
        answer = self.pairing.answer
        if answer and not answer.done():
            answer.set_result(False)
        self.pairing._show("waiting")

    async def code(self, path: str, step: str, **details):
        """Ask the person about a code, for one phone only."""
        if self.phone not in (None, path):
            return False
        self.phone = path
        value = await self.pairing.ask(step, **details)
        if value is False:
            self.phone = None
            self.pairing._show("waiting")
        return value

    async def _key(self, path: str) -> bytes | None:
        first_address = path.rsplit("/dev_", 1)[-1].replace("_", ":")
        for _ in range(10):  # saved shortly after pairing finishes
            address = await self.call(
                path, "org.freedesktop.DBus.Properties", "Get", "ss", DEVICE, "Address"
            )
            key = read_key(address[0].value, first_address)
            if key:
                return key
            await asyncio.sleep(0.5)
        return None

    async def _forget(self, adapter: str) -> None:
        try:
            await self.call(adapter, ADAPTER, "RemoveDevice", "o", self.phone)
        except PairingError as error:
            log.warning("Could not forget the pairing: %s", error)


def make_interfaces() -> dict:
    """The objects the Bluetooth service calls back on."""
    from dbus_next import PropertyAccess
    from dbus_next.service import ServiceInterface, dbus_property, method

    read = PropertyAccess.READ

    class Advertisement(ServiceInterface):
        def __init__(self):
            super().__init__("org.bluez.LEAdvertisement1")
            self.power = 0

        @method()
        def Release(self):
            pass

        @dbus_property(access=read)
        def Type(self) -> "s":  # noqa: F821
            return "peripheral"

        @dbus_property(access=read)
        def ServiceUUIDs(self) -> "as":
            return [HEART_RATE]

        @dbus_property(access=read)
        def LocalName(self) -> "s":  # noqa: F821
            return "Secure-Home"

        @dbus_property()
        def TxPower(self) -> "n":  # noqa: F821
            return self.power

        @TxPower.setter
        def TxPower(self, value: "n"):  # noqa: F821
            self.power = value  # newer adapters report the power they chose

        @dbus_property(access=read)
        def Discoverable(self) -> "b":  # noqa: F821
            return True

    class Service(ServiceInterface):
        def __init__(self):
            super().__init__("org.bluez.GattService1")

        @dbus_property(access=read)
        def UUID(self) -> "s":  # noqa: F821
            return HEART_RATE

        @dbus_property(access=read)
        def Primary(self) -> "b":  # noqa: F821
            return True

    class Characteristic(ServiceInterface):
        def __init__(self):
            super().__init__("org.bluez.GattCharacteristic1")

        @method()
        def ReadValue(self, options: "a{sv}") -> "ay":  # noqa: F821
            return bytes(2)

        @dbus_property(access=read)
        def UUID(self) -> "s":  # noqa: F821
            return MEASUREMENT

        @dbus_property(access=read)
        def Service(self) -> "o":  # noqa: F821
            return f"{ROOT}/app/service"

        @dbus_property(access=read)
        def Flags(self) -> "as":
            return ["encrypt-authenticated-read"]

    return {
        f"{ROOT}/advertisement": Advertisement(),
        f"{ROOT}/app/service": Service(),
        f"{ROOT}/app/service/value": Characteristic(),
    }


pairing = Pairing()
