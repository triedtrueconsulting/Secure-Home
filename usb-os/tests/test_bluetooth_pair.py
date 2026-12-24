"""Pairs with a stand-in for the Linux Bluetooth service, over a real D-Bus."""

import asyncio
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

from test_bluetooth import private_address

from secure_home import (
    bluetooth_pair,
    bluetooth_phones,
    bluetooth_store,
    bluetooth_view,
)

KEY = bytes.fromhex("ec0234a357c8ad05341010a60a397d9b")
IDENTITY = "AC:DE:48:00:11:22"
RANDOM = private_address(KEY, 7)
PHONE = "/org/bluez/hci0/dev_" + RANDOM.replace(":", "_")
READY = importlib.util.find_spec("dbus_next") and shutil.which("dbus-daemon")

BUS = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><listen>unix:path={path}</listen><auth>EXTERNAL</auth>
<policy context="default"><allow send_destination="*" eavesdrop="true"/>
<allow eavesdrop="true"/><allow own="*"/></policy></busconfig>"""


class FakeBluez:
    """Answers like bluetoothd and plays the part of one phone."""

    def __init__(self, bonds: Path, method="RequestConfirmation", share_key=True):
        self.bonds = bonds
        self.method = method
        self.share_key = share_key
        self.calls = []
        self.adverts = {}
        self.answer = None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=lambda: asyncio.run(self.serve()))
        self.thread.start()
        self.ready.wait(5)

    async def serve(self):
        from dbus_next import BusType
        from dbus_next.aio import MessageBus

        self.loop = asyncio.get_running_loop()
        self.stopped = asyncio.Event()
        self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        self.bus.add_message_handler(self.handle)
        await self.bus.request_name("org.bluez")
        self.ready.set()
        await self.stopped.wait()
        self.bus.disconnect()

    def stop(self):
        self.loop.call_soon_threadsafe(self.stopped.set)
        self.thread.join(5)

    def changed(self, **properties):
        from dbus_next import Message, Variant

        values = {name: Variant("b", value) for name, value in properties.items()}
        self.bus.send(
            Message.new_signal(
                PHONE,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                ["org.bluez.Device1", values, []],
            )
        )

    def announce(self):
        """The real service announces a new phone with Connected already set."""
        from dbus_next import Message, Variant

        self.bus.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesAdded",
                "oa{sa{sv}}",
                [PHONE, {"org.bluez.Device1": {"Connected": Variant("b", True)}}],
            )
        )

    def handle(self, message):
        from dbus_next import Message, MessageType, Variant

        if message.message_type != MessageType.METHOD_CALL or message.path == "/x":
            return None
        if message.destination not in ("org.bluez", self.bus.unique_name):
            return None
        self.calls.append((message.member, message.body))
        if message.member == "GetManagedObjects":
            objects = {"/org/bluez/hci0": {"org.bluez.Adapter1": {}}}
            return Message.new_method_return(message, "a{oa{sa{sv}}}", [objects])
        if message.member == "Set" and len(self.calls) < 5:
            return Message.new_error(message, "org.bluez.Error.Busy", "powering on")
        if message.member == "Get":
            return Message.new_method_return(message, "v", [Variant("s", IDENTITY)])
        if message.member == "RegisterAdvertisement":
            asyncio.ensure_future(self.read_advert(message))
            return Message.new_method_return(message)
        if message.member == "Pair":
            asyncio.ensure_future(self.pair(message))
            return True
        return Message.new_method_return(message)

    async def read_advert(self, message):
        from dbus_next import Message

        answer = await self.bus.call(
            Message(
                destination=message.sender,
                path=message.body[0],
                interface="org.freedesktop.DBus.Properties",
                member="GetAll",
                signature="s",
                body=["org.bluez.LEAdvertisement1"],
            )
        )
        self.adverts = {name: value.value for name, value in answer.body[0].items()}
        self.announce()

    async def pair(self, request):
        from dbus_next import Message, MessageType

        signatures = {
            "RequestConfirmation": ("ou", [PHONE, 1234]),
            "RequestPasskey": ("o", [PHONE]),
            "RequestAuthorization": ("o", [PHONE]),
        }
        signature, body = signatures[self.method]
        answer = await self.bus.call(
            Message(
                destination=request.sender,
                path="/securehome/agent",
                interface="org.bluez.Agent1",
                member=self.method,
                signature=signature,
                body=body,
            )
        )
        self.answer = answer
        if answer.message_type == MessageType.ERROR:
            name = "org.bluez.Error.AuthenticationFailed"
            self.bus.send(Message.new_error(request, name, "refused"))
            return
        folder = self.bonds / "00:00:00:00:00:01" / IDENTITY
        folder.mkdir(parents=True)
        text = "[General]\nName=100% Sam's phone\n"
        if self.share_key:
            text += f"[IdentityResolvingKey]\nKey={KEY[::-1].hex().upper()}\n"
        (folder / "info").write_text(text)
        self.bus.send(Message.new_method_return(request))
        self.changed(Paired=True)


@unittest.skipUnless(READY, "needs python3-dbus-next and dbus-daemon")
class PairTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        config = self.folder / "bus.conf"
        config.write_text(BUS.format(path=self.folder / "bus"))
        daemon = subprocess.Popen(
            ["dbus-daemon", f"--config-file={config}", "--nofork"]
        )
        self.addCleanup(daemon.wait)
        self.addCleanup(daemon.terminate)
        while not (self.folder / "bus").exists():
            time.sleep(0.01)
        self.services = []
        self.pairing = bluetooth_pair.Pairing()
        address = f"unix:path={self.folder / 'bus'}"
        for patch in (
            mock.patch.dict(os.environ, {"DBUS_SYSTEM_BUS_ADDRESS": address}),
            mock.patch.object(bluetooth_pair, "BONDS", self.folder / "bonds"),
            mock.patch.object(
                bluetooth_pair, "_run", lambda *c: self.services.append(c) or True
            ),
            mock.patch.object(bluetooth_phones, "KEYS", self.folder / "keys.json"),
            mock.patch.object(bluetooth_store, "DATABASE", self.folder / "b.db"),
            mock.patch.object(bluetooth_view, "pairing", self.pairing),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def begin(self, **options):
        self.bluez = FakeBluez(self.folder / "bonds", **options)
        self.addCleanup(self.bluez.stop)
        bluetooth_view.act("pair", {"name": "Sam", "agreed": True})

    def step(self, *steps):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            state = self.pairing.status()
            if (state["step"] if state else None) in steps:
                return state
            time.sleep(0.01)
        self.fail(f"Stuck at {self.pairing.status()}")

    def finish(self):
        self.pairing.thread.join(10)
        self.assertIn(("systemctl", "stop", "bluetooth.service"), self.services)
        self.assertIn(("systemctl", "start", bluetooth_pair.SENSOR), self.services)

    def test_matching_code_enrolls_the_phone(self):
        self.begin()
        self.assertEqual(self.step("confirm")["code"], "001234")
        with self.assertRaises(ValueError):
            bluetooth_view.act("pair", {"name": "Lee", "agreed": True})
        bluetooth_view.act("pair_code", {"code": True})
        self.step("done")
        self.finish()
        (phone,) = bluetooth_phones.load().values()
        self.assertEqual(phone, {"name": "Sam", "key": KEY.hex()})
        self.assertIn(("RemoveDevice", [PHONE]), self.bluez.calls)
        self.assertEqual(self.bluez.adverts["LocalName"], "Secure-Home")
        self.assertIn(
            ("RegisterAgent", ["/securehome/agent", "KeyboardDisplay"]),
            self.bluez.calls,
        )

    def test_code_typed_from_the_phone(self):
        self.begin(method="RequestPasskey")
        self.step("enter")
        with self.assertRaises(ValueError):
            bluetooth_view.act("pair_code", {"code": "12x"})
        bluetooth_view.act("pair_code", {"code": "004321"})
        self.step("done")
        self.assertEqual(self.bluez.answer.body, [4321])

    def test_wrong_code_enrolls_nobody(self):
        self.begin()
        self.step("confirm")
        bluetooth_view.act("pair_code", {"code": False})
        self.step("waiting")
        deadline = time.monotonic() + 5
        while self.bluez.answer is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.bluez.answer.error_name, "org.bluez.Error.Rejected")
        bluetooth_view.act("pair_cancel", {})
        self.step(None)
        self.finish()
        self.assertEqual(bluetooth_phones.load(), {})

    def test_pairing_without_a_code_is_refused(self):
        self.begin(method="RequestAuthorization")
        deadline = time.monotonic() + 5
        while self.bluez.answer is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.bluez.answer.error_name, "org.bluez.Error.Rejected")
        self.pairing.cancel()
        self.finish()
        self.assertEqual(bluetooth_phones.load(), {})

    def test_phone_that_keeps_its_key_is_explained(self):
        self.begin(share_key=False)
        self.step("confirm")
        bluetooth_view.act("pair_code", {"code": True})
        self.assertIn("tag", self.step("failed")["message"])
        self.finish()

    def test_no_phone_in_time(self):
        with mock.patch.object(bluetooth_pair, "SECONDS", 4):
            self.begin(method="RequestConfirmation")
            self.step("confirm")
            self.assertIn("in time", self.step("failed")["message"])
        self.finish()

    def test_nobody_is_enrolled_without_agreeing(self):
        with self.assertRaisesRegex(ValueError, "agree"):
            bluetooth_view.act("pair", {"name": "Sam"})
        with self.assertRaises(ValueError):
            bluetooth_view.act("pair_code", {"code": True})
