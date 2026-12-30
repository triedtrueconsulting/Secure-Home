"""Runs the whole listening loop on simulated radio frames and a simulated clock."""

import contextlib
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from secure_home import camera_net, camera_watch, files, wifi_watch

FARM = bytes.fromhex("001122334455")
CAMERA = bytes.fromhex("66778899aabb")
WORKER = bytes.fromhex("a2b4c6d8e0f2")
STRANGER = bytes.fromhex("025566778899")
EVERYONE = b"\xff" * 6
REPLUG = wifi_watch.replug
START = 1_790_000_000.0


class AirIsOver(Exception):
    pass


def radio(signal: int) -> bytes:
    return struct.pack("<BBHIBBHHb", 0, 0, 15, 0x2E, 0, 2, 2437, 0xA0, signal)


def header(kind: int, flags: int, *addresses: bytes) -> bytes:
    return bytes([kind, flags, 0, 0]) + b"".join(addresses) + b"\0\0"


def beacon(network: bytes, name: bytes, channel: int, now: float, signal=-50) -> bytes:
    fixed = struct.pack("<QHH", int(now * 1e6), 100, 0x11)
    fields = bytes([0, len(name)]) + name + bytes([3, 1, channel])
    return radio(signal) + header(0x80, 0, EVERYONE, network, network) + fixed + fields


class Air:
    """What the adapter would hear: a script of (from, to, every, channel, frame)."""

    def __init__(self, seconds: float) -> None:
        self.now = START
        self.end = START + seconds
        self.channel = 0
        self.script: list[dict] = []
        self.turns: list[int] = []

    def add(self, begin, end, every, channel, frame) -> None:
        self.script.append(
            {"next": START + begin, "end": START + end, "every": every}
            | {"channel": channel, "frame": frame}
        )

    def receive(self, _listener) -> tuple[bytes, float]:
        deadline = self.now + 1
        while True:
            due = [one for one in self.script if one["next"] < one["end"]]
            first = min(due, key=lambda one: one["next"], default=None)
            if self.now >= self.end:
                raise AirIsOver
            if first is None or first["next"] > deadline:
                self.now = deadline
                raise TimeoutError
            moment = first["next"]
            first["next"] += first["every"]
            if first["channel"] == self.channel and moment >= self.now:
                self.now = moment
                return first["frame"](moment), moment

    def iw(self, *arguments: str) -> str:
        if "channel" in arguments:
            self.channel = int(arguments[-1])
            self.turns.append(self.channel)
        if arguments[-1] == "dump":
            return f"Station {CAMERA.hex(':')} (on wlan0)\n\tsignal: -60 dBm\n"
        return ""


class ListenTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        for name in [
            "WIFI_LOG",
            "WIFI_NOW",
            "WIFI_EVENTS",
            "WIFI_HOURS",
            "PROTECTION_NOW",
            "DEVICES",
            "WAKE",
            "TAPO_CONFIG",
        ]:
            self.patch(files, name, self.base / name)
        self.patch(camera_net, "LEASES", self.base / "leases")
        self.patch(wifi_watch, "own_networks", lambda: {FARM.hex(":")})
        self.patch(wifi_watch, "start_listening", lambda _name: mock.Mock())
        self.alerts = mock.Mock()
        self.patch(wifi_watch, "alerts", self.alerts)
        self.patch(wifi_watch, "silent", mock.Mock(get=lambda: self.silent))
        self.silent = False
        self.replugged = mock.Mock()
        self.patch(wifi_watch, "replug", self.replugged)
        self.patch(camera_watch, "batteries", dict)
        self.patch(camera_net, "load", lambda: {"kind": "cable", "name": "Farm"})

    def patch(self, *arguments):
        patch = mock.patch.object(*arguments)
        patch.start()
        self.addCleanup(patch.stop)

    def run_air(self, air: Air) -> list[dict]:
        wifi = files.DEFAULT_SETTINGS["wifi"] | {"access_points": [FARM.hex(":")]}
        settings = files.DEFAULT_SETTINGS | {"mode": "lite", "wifi": wifi}
        with (
            mock.patch.object(wifi_watch, "receive", air.receive),
            mock.patch.object(wifi_watch, "run_iw", air.iw),
            mock.patch.object(wifi_watch.time, "time", lambda: air.now),
            contextlib.suppress(AirIsOver),
        ):
            guard = wifi_watch.Guard(settings, START)
            while True:  # it returns after restarting the adapter
                wifi_watch.listen("wlan1", settings, guard)
                air.now += wifi_watch.ADAPTER_START_SECONDS
        return files.read_json(files.WIFI_EVENTS, [])

    def farm_network(self, air: Air, *spans) -> None:
        for begin, end in spans:
            air.add(begin, end, 0.1024, 6, lambda t: beacon(FARM, b"Farm", 6, t))

    def test_a_quiet_night(self):
        air = Air(3600)
        self.farm_network(air, (0, 3600))
        air.add(0, 3600, 0.1024, 1, lambda t: beacon(STRANGER, b"Next door", 1, t))
        goodbye = radio(-50) + header(0xC0, 0, CAMERA, FARM, FARM)
        air.add(5, 3600, 60, 6, lambda _: goodbye)
        self.assertEqual(self.run_air(air), [])
        # Over half of the time goes to the farm's channel once it is found.
        self.assertGreater(air.turns.count(6), 0.45 * len(air.turns))
        now = files.read_json(files.PROTECTION_NOW, {})
        self.assertEqual((now["state"], now["channel"]), ("watching", 6))
        self.assertNotIn("Next door", files.PROTECTION_NOW.read_text())

    def test_attack_copy_hotspot_and_arrival(self):
        files.write_json(files.DEVICES, {WORKER.hex(":"): "Sam"})
        air = Air(2400)
        self.farm_network(air, (0, 2400))
        joined = radio(-60) + header(0x88, 0x41, FARM, WORKER, EVERYONE)
        air.add(700, 710, 0.5, 6, lambda _: joined)
        car = lambda t: beacon(STRANGER, b"Kim's truck", 11, t, -65)
        air.add(900, 1000, 0.1024, 11, car)
        forged = radio(-55) + header(0xC0, 0, CAMERA, FARM, FARM)
        air.add(1200, 1260, 0.05, 6, lambda _: forged)
        copy = STRANGER[::-1]
        air.add(1300, 1400, 0.1024, 1, lambda t: beacon(copy, b"Farm", 1, t))
        events = self.run_air(air)
        kinds = [(event["kind"], event["outcome"]) for event in events]
        expected = [("arrival", "log"), ("hotspot", "log")]
        expected += [("attack", "alert"), ("fake_network", "alert")]
        self.assertEqual(kinds, expected)
        self.assertTrue(all(event["end"] for event in events))
        self.assertLess(events[2]["start"] - START - 1200, 15)
        self.assertEqual(self.alerts.send.call_count, 2)
        self.assertTrue(files.WAKE.exists())
        written = files.WIFI_EVENTS.read_text()
        for secret in (STRANGER.hex(":"), copy.hex(":"), WORKER.hex(":"), "Kim"):
            self.assertNotIn(secret, written)

    def test_jamming_everything(self):
        air = Air(1200)
        self.farm_network(air, (0, 600))
        (event,) = self.run_air(air)
        self.assertEqual((event["kind"], event["end"]), ("blocked", None))
        self.assertLess(event["start"] - START - 600, 100)
        self.replugged.assert_called_once_with("wlan1")

    def test_an_adapter_that_hangs_is_restarted_without_an_alert(self):
        air = Air(1200)
        self.farm_network(air, (0, 1200))
        hears = air.receive
        hung = [True]
        self.replugged.side_effect = lambda _name: hung.clear()

        def receive(listener):
            packet = hears(listener)
            if hung and air.now > START + 600:
                raise TimeoutError
            return packet

        air.receive = receive
        self.assertEqual(self.run_air(air), [])
        self.replugged.assert_called_once()

    def test_replugging_switches_the_usb_device_and_not_its_parts(self):
        (self.base / "1-2" / "1-2:1.0").mkdir(parents=True)
        (self.base / "wlx00").mkdir()
        (self.base / "wlx00" / "device").symlink_to(self.base / "1-2" / "1-2:1.0")
        written = []
        with (
            mock.patch.object(wifi_watch, "Path", lambda _: self.base),
            mock.patch.object(wifi_watch.time, "sleep"),
            mock.patch.object(
                Path, "write_text", lambda path, text: written.append((path, text))
            ),
        ):
            REPLUG("wlx00")
        switch = (self.base / "1-2" / "authorized").resolve()
        self.assertEqual(written, [(switch, "0"), (switch, "1")])

    def test_a_full_drive_still_lets_the_alert_through(self):
        air = Air(120)
        self.farm_network(air, (0, 120))
        forged = radio(-55) + header(0xC0, 0, CAMERA, FARM, FARM)
        air.add(60, 90, 0.05, 6, lambda _: forged)

        def full(path, _data):
            if path in (files.WIFI_LOG, files.WIFI_EVENTS):
                raise OSError(28, "No space left on device")

        with mock.patch.object(files, "write_json", full):
            self.run_air(air)
        self.assertEqual(self.alerts.send.call_count, 1)
        self.assertIn("attack", self.alerts.send.call_args[0][0])

    def test_goes_on_after_the_clock_was_set_back(self):
        air = Air(60)
        receive, jumps = air.receive, []

        def receive_and_jump(listener):
            if air.now > START + 30 and not jumps:
                jumps.append(air.now)
                air.now -= 5 * 3600
                air.end = air.now + 60
                air.turns.clear()
            return receive(listener)

        air.receive = receive_and_jump
        self.run_air(air)
        self.assertGreater(len(air.turns), 10)

    def test_notices_everything_again_after_the_clock_was_set_back(self):
        hour = 3600
        air = Air(2 * hour)
        self.farm_network(air, (0, 2 * hour))
        heard = radio(-60) + header(0x40, 0, EVERYONE, STRANGER, EVERYONE)
        air.add(0, 2 * hour, 5, 6, lambda _: heard)
        receive, jumps = air.receive, []

        def receive_and_jump(listener):
            if air.now > START + 1200 and not jumps:
                jumps.append(air.now)
                back = START - 5 * hour
                air.now, air.end = back, back + 1500
                air.script.clear()
                began = back - START
                # Jammed after a while, and the stranger is still there at first.
                self.farm_network(air, (began, began + 900))
                air.add(began, began + 300, 5, 6, lambda _: heard)
            return receive(listener)

        air.receive = receive_and_jump
        (event,) = self.run_air(air)
        self.assertEqual(event["kind"], "blocked")
        self.assertLess(event["start"], START - 4 * hour)
        visits = files.read_json(files.WIFI_LOG, [])
        self.assertEqual(len(visits), 2)
        self.assertLess(visits[1]["end"], START - 4 * hour)

    def test_silent_mode_logs_without_alerting(self):
        self.silent = True
        air = Air(1200)
        self.farm_network(air, (0, 600))
        (event,) = self.run_air(air)
        self.assertEqual(event["outcome"], "silent")
        self.alerts.send.assert_not_called()
        self.assertFalse(files.WAKE.exists())

    def test_uses_the_channel_of_the_network_made_here(self):
        info = (
            "Interface wlan0\n\taddr 00:11:22:33:44:55\n\tssid Farm\n\ttype AP\n"
            "\tchannel 6 (2437 MHz), width: 20 MHz, center1: 2437 MHz\n"
        )
        self.assertEqual(wifi_watch.access_point(info), (FARM.hex(":"), 6))
        self.assertIsNone(wifi_watch.access_point("Interface wlan1\n\ttype monitor"))
        self.assertEqual(wifi_watch.turns(6), [(6, 3), (1, 2), (6, 3), (11, 2)])


if __name__ == "__main__":
    unittest.main()
