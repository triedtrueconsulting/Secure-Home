import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_bluetooth import GATE, HOME, TAG, TV, Tracking, fixed, private

from secure_home import bluetooth_store, files, makers, nearby, wifi_watch
from secure_home.bluetooth_hci import Report
from secure_home.bluetooth_range import estimate
from secure_home.bluetooth_types import device_type
from secure_home.trail import Hours, Trail
from secure_home.wifi_frames import TYPICAL, Sighting

ROUTER = "00:11:22:33:44:55"
PHONE = "a2:b4:c6:d8:e0:f2"


class TrailTest(unittest.TestCase):
    def heard(self, *signals, every=15):
        trail = Trail()
        for number, signal in enumerate(signals):
            trail.add(1500 + number * every, signal)
        return trail, 1500 + (len(signals) - 1) * every

    def test_direction_of_movement(self):
        far, near = [-80] * 8, [-60] * 3
        for signals, expected in (
            (far + near, "closer"),
            (near * 3 + far[:3], "away"),
            (far, "steady"),
            ([-80, -76, -80, -77, -80, -78], "steady"),
            (near, None),
        ):
            with self.subTest(expected):
                trail, now = self.heard(*signals)
                self.assertEqual(trail.trend(now), expected)

    def test_one_strong_signal_does_not_move_a_device(self):
        trail, now = self.heard(-80, -80, -50)
        self.assertEqual(trail.level(now), -80)

    def test_old_signals_are_dropped(self):
        trail, now = self.heard(*[-70] * 200)
        self.assertEqual(len(trail.shown(now)), 40)
        self.assertEqual(trail.shown(now)[-1], [0, -70])

    def test_level_of_a_device_that_went_quiet(self):
        trail, now = self.heard(-70, -72)
        self.assertEqual(trail.level(now + 200), -72)
        self.assertIsNone(trail.trend(now + 200))


class HoursTest(unittest.TestCase):
    def test_keeps_the_most_at_once_for_a_day(self):
        hours = Hours()
        start = 1_800_000_000 // 3600 * 3600
        hours.add(start, 2, 1)
        hours.add(start + 60, 5, 0)
        hours.add(start + 3600, 1, 1)
        self.assertEqual(hours.shown(), [[start, 5, 1], [start + 3600, 1, 1]])
        hours.add(start + 24 * 3600, 3, 3)
        self.assertEqual([hour[0] for hour in hours.shown()][0], start + 3600)
        hours.add(start + 7200, 1, 0)  # the clock was set back
        self.assertEqual(len(hours.shown()), 2)


class EstimateTest(unittest.TestCase):
    def test_typical_distances_match_the_words(self):
        self.assertEqual(estimate(-65)["likely"], 15)
        self.assertEqual(estimate(-78)["likely"], 50)
        self.assertEqual(estimate(-55, TYPICAL)["likely"], 15)
        self.assertIn(estimate(-70, TYPICAL)["likely"], (50, 60))

    def test_range_is_wide_and_limited(self):
        far = estimate(-100)
        self.assertEqual((far["likely"], far["high"], far["limit"]), (300, 300, 300))
        close = estimate(-20)
        self.assertEqual((close["likely"], close["low"]), (3, 3))
        middle = estimate(-70)
        self.assertLess(middle["low"] * 2, middle["likely"])
        self.assertGreater(middle["high"], middle["likely"] * 2)


class MakerTest(unittest.TestCase):
    def setUp(self):
        makers._look_up.cache_clear()
        self.addCleanup(makers._look_up.cache_clear)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.list = Path(folder.name) / "list"
        self.list.write_text(
            "# text\n\nOUI:001122*\n ID_OUI_FROM_DATABASE=EXAMPLE PUMPS(THAILAND) Co., Ltd.\n"
            "\nOUI:70B3D5*\n ID_OUI_FROM_DATABASE=Many Makers\n"
            "\nOUI:70B3D5123*\n ID_OUI_FROM_DATABASE=Small Maker Inc\n"
        )
        patch = mock.patch.object(makers, "LIST", self.list)
        patch.start()
        self.addCleanup(patch.stop)

    def test_most_exact_block_wins(self):
        self.assertEqual(makers.maker("00:11:22:33:44:55"), "Example Pumps")
        self.assertEqual(makers.maker("70:b3:d5:12:34:56"), "Small Maker")
        self.assertEqual(makers.maker("70:b3:d5:99:34:56"), "Many Makers")
        self.assertIsNone(makers.maker("00:00:00:00:00:00"))

    def test_works_without_the_list(self):
        self.list.unlink()
        self.assertIsNone(makers.maker("00:11:22:33:44:55"))

    def test_made_up_addresses(self):
        self.assertTrue(makers.made_up(PHONE))
        self.assertFalse(makers.made_up(ROUTER))


class TypeTest(unittest.TestCase):
    def test_types(self):
        for data, expected in (
            ("0201060319c100", "Watch"),
            ("0201060302edfe", "Tracker tag"),
            ("0416" + "5afd" + "00", "Tracker tag"),
            ("05ff4c001200", "Tracker tag or Apple device"),
            ("05ff4c001000", "Apple device"),
            ("0319c10005ff4c001000", "Watch"),
            ("0509" + "53616d73", None),  # a name, which is not read
            ("", None),
            ("00", None),
            ("ff", None),
            ("05ff4c", None),
            ("0319", None),
        ):
            with self.subTest(data):
                self.assertEqual(device_type(bytes.fromhex(data)), expected)


class MapTest(Tracking):
    def setUp(self):
        super().setUp()
        for name in ("SETTINGS", "WIFI_NOW", "PROTECTION_NOW", "WIFI_HOURS"):
            patch = mock.patch.object(files, name, self.folder / f"{name}.json")
            patch.start()
            self.addCleanup(patch.stop)

    def publish(self):
        bluetooth_store.write_state(
            self.tracker.state(self.now) | {"updated": time.time(), "problem": None}
        )
        return nearby.view()

    def test_without_any_sensor(self):
        view = nearby.view()
        self.assertEqual((view["devices"], view["changing"]), ([], []))
        self.assertEqual(view["bluetooth"]["state"], "stopped")

    def test_bluetooth_devices(self):
        self.start(zones=(HOME, GATE))
        self.enroll(TV, "equipment", "Pump")
        watch = Report("70:B3:D5:12:34:56", True, -60, True, "Watch")
        self.hear(watch, fixed(TV), private(1), windows=3, zones={GATE: [fixed(TAG)]})
        view = self.publish()
        found = {device["status"]: device for device in view["devices"]}
        self.assertEqual(set(found), {"unknown", "equipment"})
        places = {d["type"]: d["place"] for d in view["devices"] if not d["name"]}
        self.assertEqual(places, {"Watch": None, None: GATE})
        self.assertEqual(view["places"], [None, GATE])
        self.assertEqual(len(view["changing"]), 1)
        self.assertEqual(view["bluetooth"]["hours"][-1][1:], [4, 2])
        text = json.dumps(view)
        for address in (TAG, TV, watch.address, private(1).address):
            self.assertNotIn(address, text)

    def test_new_devices_are_not_called_unknown_while_learning(self):
        self.start(learn_hours=24)
        self.hear(fixed(TAG), windows=3)
        self.assertEqual([d["status"] for d in self.publish()["devices"]], ["learning"])

    def test_changing_addresses_have_nothing_that_links_them(self):
        self.start()
        self.hear(private(1), windows=3)
        (signal,) = self.publish()["changing"]
        self.assertEqual(
            set(signal), {"signal", "distance", "estimate", "type", "place"}
        )

    def test_hours_survive_a_restart(self):
        self.start()
        self.hear(fixed(TAG), windows=3)
        self.tracker.stop(self.now, self.wall)
        self.start()
        self.assertEqual(self.tracker.state(self.now)["hours"][-1][1:], [1, 1])

    def test_wifi_devices(self):
        watch = wifi_watch.Watch(-75, {ROUTER})
        now = time.time()
        for age in range(60, 0, -5):
            watch.see(Sighting(PHONE, -60, None), now - age)
            watch.see(Sighting("00:11:22:00:00:01", -50, ROUTER), now - age)
        watch.enrolled = {"00:11:22:00:00:01": "Sam"}
        watch.hear_network("66:77:88:99:aa:bb", 6, now)
        watch.hear_network(ROUTER, 6, now)
        watch.tidy(now)
        wifi_watch.publish("listening", watch)
        view = nearby.view()
        phone, sam = sorted(view["devices"], key=lambda device: device["signal"])
        self.assertEqual((phone["status"], phone["hides"]), ("unknown", True))
        self.assertEqual((sam["status"], sam["name"]), ("known", "Sam"))
        self.assertEqual(phone["seconds"], 60)
        self.assertEqual(view["wifi"]["networks"], {"6": 1})
        self.assertEqual(view["wifi"]["hours"][-1][1:], [2, 1])
        for address in (PHONE, ROUTER, "00:11:22:00:00:01", "66:77:88:99:aa:bb"):
            self.assertNotIn(address, json.dumps(view))
        watch.tidy(now + 1000)
        self.assertEqual((watch.trails, watch.networks()), ({}, {}))


if __name__ == "__main__":
    unittest.main()
