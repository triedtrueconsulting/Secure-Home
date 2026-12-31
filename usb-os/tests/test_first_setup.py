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
NEAR = {
    "name": "Tapo_Cam_12AB",
    "signal": -41,
    "bssid": "02:00:00:00:12:ab",
    "open": True,
    "near": True,
    "likely": True,
}
TARGET = {"ssid": "Cams", "password": "wifi secret"}
CAFE, LOCKED, FAR = (f"02:00:00:00:{end}" for end in ("00:02", "00:03", "77:77"))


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
        self.patch(router_wifi, "home_networks", lambda: [])
        self.setup = FirstSetup()

    def patch(self, *arguments):
        return self.enterContext(mock.patch.object(*arguments))

    def test_all_networks_are_found_and_cameras_come_first(self):
        found = read_scan(SCAN)
        self.assertEqual(
            [(one["name"], one["likely"], one["open"]) for one in found],
            [
                ("Tapo_Cam_12AB", True, True),
                ("Tapo_Cam_7777", True, True),
                ("Free Cafe", False, True),
                ("Tapo_Cam_9999", False, False),
            ],
        )
        self.assertEqual(found[0], NEAR)

    def test_unusual_names_are_read(self):
        for shown, name in (
            (r"Caf\xc3\xa9", "Café"),
            (r"\x00\x00", ""),
            ("", ""),
            (r"a\x5cb", "a\\b"),
        ):
            listing = SCAN.replace("Free Cafe", shown)
            found = {one["bssid"]: one["name"] for one in read_scan(listing)}
            self.assertEqual(found[CAFE], name)

    def test_a_failed_search_is_not_an_empty_one(self):
        self.patch(first_setup.time, "sleep", lambda _seconds: None)
        failed = subprocess.CompletedProcess([], 240, "", "busy (-16)")
        self.patch(first_setup, "_run", lambda *_, **__: failed)
        with self.assertRaisesRegex(FirstSetupError, "could not search"):
            first_setup.search("wlan1")

    def test_another_open_network_is_asked_only_if_somebody_says_so(self):
        self.setup._state = {"step": "idle", "found": read_scan(SCAN)}
        start = self.patch(self.setup, "_start", mock.Mock())
        for order in ({"bssid": CAFE}, {"bssid": LOCKED, "mine": True}):
            with self.assertRaises(FirstSetupError):
                self.setup.look(order)
        start.assert_not_called()
        self.setup.look({"bssid": CAFE, "mine": True})
        start.assert_called_once()

    def test_only_a_network_that_answered_like_a_camera_gets_the_wifi(self):
        order = {"camera": CAFE, "name": "gate", "target": "cameras"}
        order["password"] = "my-0wn-pass"
        start = self.patch(self.setup, "_start", mock.Mock())
        for asked, can in ((None, False), (CAFE, False), (NEAR["bssid"], True)):
            self.setup._state = {"found": read_scan(SCAN), "asked": asked, "can": can}
            with self.assertRaisesRegex(FirstSetupError, "Ask this camera first"):
                self.setup.set_up(order)
        start.assert_not_called()
        self.setup._state |= {"asked": CAFE, "can": True}
        self.setup.set_up(order)
        start.assert_called_once()

    def test_new_networks_are_marked_and_others_stay_out_of_the_report(self):
        self.patch(first_setup, "borrowed", lambda: mock.MagicMock())
        all_found = read_scan(SCAN)
        searches = iter([all_found[1:], all_found])
        self.patch(first_setup, "search", lambda _card: next(searches))
        self.setup._search()
        self.assertEqual(self.setup.view()["new"], [])
        self.setup._search()
        self.assertEqual(self.setup.view()["new"], [NEAR["bssid"]])
        self.assertNotIn("Cafe", first_setup.REPORT.read_text())

    def test_a_far_or_unknown_one_is_not_joined(self):
        self.setup._state = {"step": "idle", "found": read_scan(SCAN)}
        for bssid in (FAR, "02:00:00:00:00:99", None):
            with self.assertRaises(FirstSetupError):
                self.setup.set_up(
                    {"camera": bssid, "name": "gate", "target": "cameras"}
                )

    def test_the_adapters_in_use_are_never_taken(self):
        for name in ("wlan0", None):
            self.patch(
                first_setup.wifi_watch, "find_adapter", lambda _wanted, n=name: n
            )
            with self.assertRaisesRegex(FirstSetupError, "USB Wi-Fi adapter"):
                first_setup.adapter()

    def test_the_page_is_told_when_the_adapter_is_missing(self):
        self.patch(first_setup.wifi_watch, "find_adapter", lambda _wanted: "wlan1")
        self.assertIsNone(self.setup.view()["missing"])
        self.patch(first_setup.wifi_watch, "find_adapter", lambda _wanted: None)
        self.assertIn("USB Wi-Fi adapter", self.setup.view()["missing"])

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
        self.setup._set_up(NEAR, "gate", "cameras", "my own one", TARGET)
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

    def test_the_router_is_offered_by_wifi_and_by_cable(self):
        def kinds():
            return [one["kind"] for one in first_setup.targets()]

        self.assertEqual(kinds(), ["cameras"])
        self.patch(camera_net, "load", lambda: None)
        self.assertEqual(kinds(), [])
        self.patch(router_wifi, "home_networks", lambda: ["192.168.1.0/24"])
        self.assertEqual(kinds(), ["other"])
        joined = {"name": "Farm", "password": "secret 12", "worked": True}
        self.patch(router_wifi, "load", lambda: joined)
        self.assertEqual(kinds(), ["router"])

    def test_the_typed_router_is_checked(self):
        for ssid, password in (("", "long enough"), ("Farm", "short"), ("Farm", "")):
            with self.assertRaises(FirstSetupError):
                first_setup.target_details(
                    "other", {"ssid": ssid, "wifi_password": password}
                )

    def test_the_camera_is_told_the_routers_transmitter(self):
        orders = []

        def tool(**order):
            orders.append(order)
            if order["action"] == "join":
                raise FirstSetupError("refused")

        self.begin(tool, lambda: [])
        farm = {"ssid": "Farm", "password": "secret 12"}
        order = (NEAR, "gate", "other", "my-0wn-pass", farm)
        self.patch(router_wifi, "find_transmitter", lambda _card, _name: None)
        self.setup._lock.acquire()
        self.setup._work(self.setup._set_up, *order)
        self.assertEqual(orders, [])
        self.assertIn("2.4 GHz", self.setup.view()["problem"])
        self.assertFalse(self.setup.view()["router_refused"])
        self.patch(router_wifi, "find_transmitter", lambda _card, _name: "02:00")
        self.setup._lock.acquire()
        self.setup._work(self.setup._set_up, *order)
        self.assertEqual(orders[0]["target"], farm | {"bssid": "02:00"})
        self.assertTrue(self.setup.view()["router_refused"])
        self.assertNotIn("secret 12", first_setup.REPORT.read_text())

    def test_one_that_turns_up_late_can_be_finished(self):
        lease = {"address": "10.42.0.60", "hardware": "02:00:00:00:12:ab", "name": ""}
        there = []
        self.begin(lambda **_: {"motion": True}, lambda: there)
        with self.assertRaisesRegex(FirstSetupError, "did not turn up"):
            self.setup._set_up(NEAR, "gate", "cameras", "my own one", TARGET)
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
            self.setup._set_up(NEAR, "gate", "cameras", "my own one", TARGET)
        self.assertIsNone(self.setup.view()["unfinished"])

    def test_the_saved_password_is_read_as_it_was_written(self):
        self.assertIsNone(cameras.saved_password())
        self.patch(camera_net, "reserve", lambda _host: None)
        self.patch(cameras, "restart_services", lambda _mode: None)
        self.patch(windows.files, "on_windows", lambda: False)
        cameras.add_camera("gate", "10.42.0.60", 'a"b\\c$d`e', "lite")
        self.assertEqual(cameras.saved_password(), 'a"b\\c$d`e')
