import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from secure_home import camera_net, cameras, files, first_setup, router_wifi, windows
from secure_home.first_setup import FirstSetup, FirstSetupError, read_scan

SCAN = """BSS 02:00:00:00:12:ab(on wlan1)
\tfreq: 2437
\tcapability: ESS ShortSlotTime (0x0401)
\tsignal: -41.00 dBm
\tSSID: Tapo_Cam_12AB
BSS 02:00:00:00:00:02(on wlan1)
\tfreq: 2412
\tcapability: ESS (0x0401)
\tsignal: -30.00 dBm
\tSSID: Free Cafe
BSS 02:00:00:00:00:03(on wlan1)
\tfreq: 2412
\tcapability: ESS Privacy ShortSlotTime (0x0411)
\tsignal: -35.00 dBm
\tSSID: Tapo_Cam_9999
\tRSN:\t * Version: 1
BSS 02:00:00:00:77:77(on wlan1)
\tfreq: 2462
\tcapability: ESS (0x0401)
\tsignal: -80.00 dBm
\tSSID: Tapo_Cam_7777
"""
CAMS = {"kind": "wifi", "interface": "wlan0", "name": "Cams", "password": "wifi secret"}
NEAR = {"name": "Tapo_Cam_12AB", "signal": -41, "bssid": "02:00:00:00:12:ab"}


class FirstSetupTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.patch(files, "TAPO_PASSWORD", self.base / "tapo.env")
        self.patch(files, "TAPO_CONFIG", self.base / "tapo.yml")
        self.patch(files, "SETTINGS", self.base / "settings.json")
        self.patch(first_setup, "REPORT", self.base / "report.json")
        self.patch(first_setup, "BORROWED", self.base / "borrowed")
        self.patch(camera_net, "load", lambda: CAMS)
        self.patch(router_wifi, "load", lambda: None)
        self.setup = FirstSetup()

    def patch(self, *arguments):
        return self.enterContext(mock.patch.object(*arguments))

    def test_only_open_networks_of_cameras_are_found(self):
        found = read_scan(SCAN)
        self.assertEqual(
            [one["name"] for one in found], ["Tapo_Cam_12AB", "Tapo_Cam_7777"]
        )
        self.assertEqual(found[0], NEAR)

    def test_a_far_or_unknown_one_is_not_joined(self):
        self.setup._state = {"step": "idle", "found": read_scan(SCAN)}
        for name in ("Tapo_Cam_7777", "Free Cafe", None):
            with self.assertRaises(FirstSetupError):
                self.setup.set_up({"camera": name, "name": "gate", "target": "cameras"})

    def test_the_adapters_in_use_are_never_taken(self):
        for name in ("wlan0", None):
            self.patch(
                first_setup.wifi_watch, "find_adapter", lambda _wanted, n=name: n
            )
            with self.assertRaisesRegex(FirstSetupError, "USB Wi-Fi adapter"):
                first_setup.adapter()

    def test_the_adapter_listens_again_after_a_failure(self):
        ran = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
        self.patch(first_setup.subprocess, "run", ran)
        self.patch(first_setup, "adapter", lambda: "wlan1")
        with self.assertRaises(FirstSetupError):
            with first_setup.borrowed():
                self.assertTrue(first_setup.BORROWED.exists())
                raise FirstSetupError("no")
        self.assertEqual(
            ran.call_args.args[0], ("systemctl", "start", "secure-home-wifi")
        )
        self.assertFalse(first_setup.BORROWED.exists())
        ran.reset_mock()
        first_setup.give_back()
        ran.assert_not_called()

    def begin(self, tool, connected):
        self.patch(first_setup, "tool", tool)
        self.patch(camera_net, "connected", connected)
        self.patch(first_setup, "borrowed", lambda: mock.MagicMock())
        self.patch(first_setup, "joined", lambda *_: mock.MagicMock())
        self.patch(first_setup, "APPEAR_SECONDS", 0.05)
        self.patch(first_setup.time, "sleep", lambda _seconds: None)
        self.added = self.patch(cameras, "add_camera", mock.Mock())
        self.setup._state = {"step": "idle", "found": [NEAR]}

    def test_a_camera_is_joined_claimed_and_added(self):
        orders = []

        def tool(**order):
            orders.append(order)
            return {"model": "C410", "battery": 80, "motion": True}

        lease = {"address": "10.42.0.60", "hardware": "02:00:00:00:12:ab", "name": ""}
        leases = iter([[]])
        self.begin(tool, lambda: next(leases, [lease]))
        self.setup._set_up(NEAR, "gate", "cameras", "my own one")
        self.assertEqual(
            orders[0]["target"], {"ssid": "Cams", "password": "wifi secret"}
        )
        self.assertEqual(
            orders[1], {"action": "claim", "host": "10.42.0.60", "new": "my own one"}
        )
        self.added.assert_called_once_with("gate", "10.42.0.60", "my own one", "lite")
        self.assertEqual(self.setup.view()["done"]["address"], "10.42.0.60")
        kept = first_setup.REPORT.read_text() + str(self.setup.view())
        self.assertNotIn("my own one", kept)
        self.assertNotIn("wifi secret", kept)

    def test_one_that_turns_up_late_can_be_finished(self):
        lease = {"address": "10.42.0.60", "hardware": "02:00:00:00:12:ab", "name": ""}
        there = []
        self.begin(lambda **_: {"motion": True}, lambda: there)
        with self.assertRaisesRegex(FirstSetupError, "did not turn up"):
            self.setup._set_up(NEAR, "gate", "cameras", "my own one")
        self.assertEqual(self.setup.view()["unfinished"], "Tapo_Cam_12AB")
        there.append(lease)
        self.setup._finish()
        self.added.assert_called_once()
        self.assertIsNone(self.setup.view()["unfinished"])

    def test_a_camera_that_was_added_is_finished_even_if_recording_fails(self):
        lease = {"address": "10.42.0.60", "hardware": "02:00:00:00:12:ab", "name": ""}
        self.begin(lambda **_: {"motion": True}, lambda: [lease])
        self.added.side_effect = subprocess.CalledProcessError(5, "systemctl")
        with self.assertRaisesRegex(FirstSetupError, "recording did not start"):
            self.setup._set_up(NEAR, "gate", "cameras", "my own one")
        self.assertIsNone(self.setup.view()["unfinished"])

    def test_the_saved_password_is_read_as_it_was_written(self):
        self.assertIsNone(cameras.saved_password())
        self.patch(camera_net, "reserve", lambda _host: None)
        self.patch(cameras, "restart_services", lambda _mode: None)
        self.patch(windows.files, "on_windows", lambda: False)
        cameras.add_camera("gate", "10.42.0.60", 'a"b\\c$d`e', "lite")
        self.assertEqual(cameras.saved_password(), 'a"b\\c$d`e')
