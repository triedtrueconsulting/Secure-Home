"""Joining the owner's router, with made-up answers from iw and nmcli."""

import configparser
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from secure_home import camera_net, camera_watch, router_wifi

ATH9K = """Supported interface modes:
\t\t * managed
\t\t * AP
\tvalid interface combinations:
\t\t * #{ managed } <= 2048, #{ AP, mesh point } <= 8, #{ P2P-client, P2P-GO } <= 1,
\t\t   total <= 2048, #channels <= 1, STA/AP BI must match

\tHT Capability overrides:
\t\t * MCS: ff ff
"""
REALTEK = """Supported interface modes:
\t\t * managed
\t\t * AP
\tinterface combinations are not supported
"""
SCAN = """BSS 02:00:00:00:01:00(on router0)
\tfreq: 2462.0
\tsignal: -70.00 dBm
\tSSID: Farm \\xc3\\xa6
BSS 02:00:00:00:02:00(on router0)
\tfreq: 2437
\tsignal: -48.00 dBm
\tSSID: Farm \\xc3\\xa6
BSS 02:00:00:00:03:00(on router0)
\tfreq: 5180
\tsignal: -30.00 dBm
\tSSID: Farm \\xc3\\xa6
BSS 02:00:00:00:04:00(on router0)
\tfreq: 2412
\tsignal: -20.00 dBm
\tSSID: \\x00\\x00\\x00
"""


def settings(**more):
    return {
        "name": "Farm",
        "password": "longenough",
        "how": "shared",
        "card": "wlan0",
        "interface": "router0",
        "worked": True,
    } | more


class TestReading(unittest.TestCase):
    def test_a_card_that_can_do_both(self):
        self.assertTrue(router_wifi.can_share(ATH9K))
        both = "valid interface combinations:\n\t\t * #{ managed, AP } <= 2, total <= 2, #channels <= 1\n"
        self.assertTrue(router_wifi.can_share(both))

    def test_a_card_that_can_not(self):
        self.assertFalse(router_wifi.can_share(REALTEK))
        self.assertFalse(router_wifi.can_share(""))
        for one in (
            "#{ managed, AP } <= 1, total <= 1",
            "#{ managed } <= 2, total <= 2",
            "#{ managed } <= 1, #{ AP } <= 1, total <= 1",
        ):
            text = f"valid interface combinations:\n\t\t * {one}, #channels <= 1\n"
            self.assertFalse(router_wifi.can_share(text), one)

    def test_the_strongest_transmitter_on_2_4_ghz(self):
        found = router_wifi.read_scan(SCAN, "Farm æ")
        self.assertEqual(found[0], (-48.0, "02:00:00:00:02:00", 6))
        self.assertEqual([channel for _, _, channel in found], [6, 11])
        self.assertEqual(router_wifi.read_scan(SCAN, "farm æ"), [])

    def test_second_address(self):
        for first, second in (("a4", "a2"), ("02", "06"), ("06", "02"), ("00", "06")):
            self.assertEqual(
                router_wifi.second_address(f"{first}:11:22:33:44:55"),
                f"{second}:11:22:33:44:55",
            )

    def test_home_networks(self):
        routes = '[{"dev": "eth0", "metric": 600}, {"dev": "router0", "metric": 100}]'

        def networks(router, size, cable="8.8.8.8"):
            shown = [
                {"ifname": name, "addr_info": [{"local": address, "prefixlen": size}]}
                for name, address in (("eth0", cable), ("router0", router))
            ]
            return router_wifi.home_networks(routes, json.dumps(shown))

        self.assertEqual(networks("192.168.1.7", 24), ["192.168.1.0/24"])
        self.assertEqual(networks("10.1.2.3", 8), ["10.1.2.0/24"])
        self.assertEqual(networks("10.42.0.2", 24), [])
        self.assertEqual(router_wifi.home_networks("[]", "[]"), [])
        # A cable to another network, and one to the same
        both = networks("192.168.1.7", 24, "192.168.7.2")
        self.assertEqual(both, ["192.168.1.0/24", "192.168.7.0/24"])
        same = networks("192.168.1.7", 24, "192.168.1.8")
        self.assertEqual(same, ["192.168.1.0/24"])

    def test_reasons(self):
        wrong = "Error: Connection activation failed: Secrets were required, but not provided."
        self.assertEqual(router_wifi.explain(wrong), router_wifi.REFUSED)
        self.assertEqual(router_wifi.explain("something else"), router_wifi.FAILED)

    def test_connection_file(self):
        parser = configparser.ConfigParser(delimiters="=", interpolation=None)
        text = router_wifi.connection_file(
            settings(password=" a\\b;c#d%e "), "02:00:00:00:02:00"
        )
        parser.read_string(text)
        self.assertEqual(parser["wifi"]["ssid"], "70;97;114;109;")
        self.assertEqual(parser["wifi"]["hidden"], "true")
        self.assertEqual(parser["wifi-security"]["psk"], "\\sa\\\\b;c#d%e\\s")
        self.assertEqual(parser["wifi"]["bssid"], "02:00:00:00:02:00")
        self.assertNotIn("bssid", router_wifi.connection_file(settings()))

    def test_cameras_on_the_router(self):
        listing = (
            "192.168.1.30 dev router0 lladdr AA:BB:CC:00:00:01 REACHABLE\n"
            "10.42.0.50 dev wlan0 lladdr aa:bb:cc:00:00:02 REACHABLE\n"
            "192.168.1.31 dev router0 FAILED\n"
        )
        self.assertEqual(camera_watch.outside(listing), {"aa:bb:cc:00:00:01"})


class TestConnecting(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        for module, names in (
            (router_wifi, ("SETTINGS", "NOW", "CONNECTION_FILE")),
            (camera_net, ("SETTINGS", "ASIDE", "CONNECTION_FILE")),
        ):
            for name in names:
                self.patch(module, name, base / f"{module.__name__}-{name}")
        self.commands = []

        def run(command, **_options):
            self.commands.append(" ".join(command))
            return subprocess.CompletedProcess(command, 0, "", "")

        self.patch(subprocess, "run", run)
        self.patch(router_wifi.time, "sleep", lambda _seconds: None)
        self.way = ("shared", "wlan0")
        self.patch(router_wifi, "find_card", lambda: self.way)
        self.cameras = {"kind": "wifi", "interface": "wlan0", "name": "Cams"}
        self.cameras |= {"password": "camera-password", "internet": True}
        camera_net._write(self.cameras)

    def patch(self, *arguments):
        patcher = mock.patch.object(*arguments)
        patcher.start()
        self.addCleanup(patcher.stop)

    def connect(self, **more):
        router_wifi.connect({"name": "Farm", "password": "longenough"} | more)

    def test_both_at_once(self):
        self.connect()
        self.assertEqual(router_wifi.interface(), "router0")
        self.assertEqual(camera_net.load(), self.cameras)
        self.assertEqual(router_wifi.view()["state"], "connecting")
        self.assertNotIn("password", router_wifi.view())

    def test_a_camera_network_turned_off_stays_off(self):
        camera_net.put_aside(by_owner=True)
        self.assertIn("nft flush set inet secure_home cameras", self.commands)
        self.way = ("alone", "wlan0")
        self.connect()
        router_wifi.disconnect()
        self.assertIsNone(camera_net.load())
        router_wifi.turn_cameras_on()
        self.assertEqual(camera_net.load(), self.cameras)
        self.assertIsNone(camera_net.aside())

    def test_one_card_gets_both_only_if_it_can(self):
        camera_net.put_aside(by_owner=True)
        self.way = ("alone", "wlan0")
        self.connect()
        self.patch(router_wifi, "_phy_info", lambda _card: REALTEK)
        with self.assertRaisesRegex(ValueError, "can't do both"):
            router_wifi.turn_cameras_on()
        self.assertIsNone(camera_net.load())
        self.assertEqual(router_wifi.interface(), "wlan0")
        self.patch(router_wifi, "_phy_info", lambda _card: ATH9K)
        router_wifi.turn_cameras_on()
        self.assertEqual(camera_net.load(), self.cameras)
        self.assertEqual(router_wifi.load()["how"], "shared")
        self.assertEqual(router_wifi.interface(), "router0")

    def test_a_new_camera_network_forgets_the_one_turned_off(self):
        camera_net.put_aside(by_owner=True)
        camera_net.save("none")
        self.assertIsNone(camera_net.aside())

    def test_the_camera_network_only_goes_when_agreed(self):
        self.way = ("alone", "wlan0")
        self.assertEqual(router_wifi.view()["replaces"], "Cams")
        with self.assertRaises(ValueError):
            self.connect()
        self.assertEqual(camera_net.load(), self.cameras)
        self.connect(replace=True)
        self.assertIsNone(camera_net.load())
        router_wifi.disconnect()
        self.assertEqual(camera_net.load(), self.cameras)
        self.assertIsNone(router_wifi.load())

    def test_a_card_of_its_own_changes_nothing(self):
        self.way = ("alone", "wlan5")
        self.assertIsNone(router_wifi.view()["replaces"])
        self.connect()
        self.assertEqual(camera_net.load(), self.cameras)

    def test_refuses_bad_details(self):
        for bad in ({"name": ""}, {"name": "x" * 33}, {"password": "short"}):
            with self.assertRaises(ValueError):
                self.connect(**bad)
        self.way = None
        with self.assertRaises(ValueError):
            self.connect()

    def test_a_wrong_password_undoes_everything(self):
        self.way = ("alone", "wlan0")
        self.connect(replace=True)
        self.patch(router_wifi, "state", lambda _settings: {})
        refuse = mock.Mock(side_effect=router_wifi.RouterError(router_wifi.REFUSED))
        self.patch(router_wifi, "join", refuse)
        router_wifi.run()
        self.assertEqual(refuse.call_count, router_wifi.REFUSALS)
        self.assertIsNone(router_wifi.load())
        self.assertEqual(camera_net.load(), self.cameras)
        self.assertEqual(router_wifi.view()["problem"], router_wifi.REFUSED)

    def test_a_router_that_worked_before_is_never_given_up(self):
        router_wifi.files.write_json(router_wifi.SETTINGS, settings())
        self.patch(router_wifi, "state", lambda _settings: {})
        tries = []

        def missing(_settings):
            tries.append(1)
            if len(tries) == 20:  # somebody turned it off meanwhile
                router_wifi.SETTINGS.unlink()
            raise router_wifi.RouterError(router_wifi.NOT_FOUND)

        self.patch(router_wifi, "join", missing)
        router_wifi.run()
        self.assertEqual(len(tries), 20)
        now = router_wifi.files.read_json(router_wifi.NOW, {})
        self.assertEqual(now["problem"], router_wifi.LOST)
        self.assertEqual(camera_net.load(), self.cameras)

    def test_a_router_with_the_cameras_addresses(self):
        self.connect()
        self.patch(router_wifi, "state", lambda _settings: {"address": "10.42.0.77"})
        router_wifi.run()
        self.assertIsNone(router_wifi.load())
        self.assertEqual(router_wifi.view()["problem"], router_wifi.SAME_ADDRESSES)

    def test_the_camera_network_moves_only_when_needed(self):
        self.assertFalse(camera_net.set_channel(camera_net.CHANNEL))
        moving = []
        self.patch(
            subprocess, "run", lambda *_a, **_k: moving.append(camera_net.changed())
        )
        self.assertTrue(camera_net.set_channel(11))
        self.assertNotIn(camera_net.changed(), moving)
        self.assertIn("channel=11", camera_net.CONNECTION_FILE.read_text())
        self.assertFalse(camera_net.set_channel(11))

    def test_setup_changed_the_camera_network(self):
        self.connect()
        self.way = ("alone", "wlan0")  # another camera network on a card like this
        router_wifi.settle()
        self.assertIsNone(router_wifi.load())
        camera_net.SETTINGS.unlink()
        router_wifi.files.write_json(router_wifi.SETTINGS, settings())
        router_wifi.settle()
        self.assertEqual(router_wifi.load()["interface"], "wlan0")


if __name__ == "__main__":
    unittest.main()
