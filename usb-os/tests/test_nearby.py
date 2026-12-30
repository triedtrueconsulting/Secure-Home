import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_bluetooth import DAY, GATE, HOME, NIGHT, TAG, TV, Tracking, fixed, private

from secure_home import (
    bluetooth_hci,
    bluetooth_store,
    bluetooth_view,
    camera_net,
    files,
    insights,
    makers,
    nearby,
    wifi_watch,
)
from secure_home.bluetooth_hci import Report
from secure_home.bluetooth_range import estimate
from secure_home.bluetooth_types import company, device_type
from secure_home.incidents_score import Signal, score
from secure_home.incidents_sources import notes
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
        self.assertEqual(len(hours.shown()), 3)
        hours.add(start + 28 * 24 * 3600, 3, 3)
        self.assertEqual(hours.kept()[0][0], start + 3600)
        hours.add(start + 7200, 1, 0)  # the clock was set back
        self.assertEqual(len(hours.kept()), 2)

    def test_what_is_usual_at_an_hour(self):
        noon = time.mktime((2026, 6, 15, 12, 30, 0, 0, 0, -1))
        hours = Hours()
        for day in range(4, 0, -1):
            hours.add(noon - day * 86400, 3, 1)
        hours.add(noon - 3600, 9, 9)  # another hour says nothing about this one
        hours.add(noon, 5, 4)
        self.assertEqual(hours.normal(noon), {"now": 4, "usual": None, "days": 4})
        self.assertFalse(hours.unusual(noon))
        hours = Hours()
        for day in range(6, 0, -1):
            hours.add(noon - day * 86400, 3, 1)
        hours.add(noon, 5, 1)
        self.assertFalse(hours.unusual(noon))
        hours.add(noon, 5, 2)
        self.assertTrue(hours.unusual(noon))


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

    def test_company_numbers(self):
        self.list.write_text(
            "\nbluetooth:v004C*\n ID_VENDOR_FROM_DATABASE=Apple, Inc.\n"
        )
        with mock.patch.object(makers, "COMPANIES", self.list):
            self.assertEqual(makers.company(0x4C), "Apple")
            self.assertIsNone(makers.company(0x4D))
            self.assertIsNone(makers.company(None))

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
            ("0319400a", "Hearing aid"),
            ("03031218", "Keyboard, mouse or controller"),
            ("0516faff0d00", "Drone"),
            ("0516faff0100", None),
            ("05ff4c0010000303edfe", "Tracker tag"),
        ):
            with self.subTest(data):
                self.assertEqual(device_type(bytes.fromhex(data)), expected)

    def test_company(self):
        for data, expected in (
            ("05ff87000102", 0x87),
            ("05ff4c001000", 0x4C),
            ("05ff4c000215", None),  # a beacon that anyone may have built
            ("0319c100", None),
            ("03ff8700", None),
        ):
            with self.subTest(data):
                self.assertEqual(company(bytes.fromhex(data)), expected)

    def test_what_it_says_is_joined_from_several_broadcasts(self):
        heard = {}
        one = Report(TAG, True, -60, type="Watch")
        other = Report(TAG, True, -50, company=0x87)
        reports = [[one], [other], [Report(TAG, True, -70)]]
        with mock.patch.object(bluetooth_hci, "parse_reports", side_effect=reports):
            bluetooth_hci.Listener._collect(heard, [b"", b"", b""])
        self.assertEqual(
            heard, {TAG: Report(TAG, True, -50, type="Watch", company=0x87)}
        )


class InsightTest(unittest.TestCase):
    NOW = 1_800_000_000

    def device(self, number, kind="wifi", **more):
        return {
            "id": number,
            "kind": kind,
            "status": "unknown",
            "trend": None,
            "seconds": 60,
            "estimate": {"likely": 40},
        } | more

    def found(self, *devices, clips=(), **normal):
        clips = [{"camera": "gate", "start": self.NOW - ago} for ago in clips]
        return insights.conclusions(list(devices), normal, clips, self.NOW)

    def what(self, *arguments, **more):
        return [one["what"] for one in self.found(*arguments, **more)]

    def test_coming_closer(self):
        self.assertEqual(self.what(self.device(1, trend="closer")), ["closer"])
        known = self.device(1, trend="closer", status="known")
        self.assertEqual(self.what(known), [])

    def test_movement_on_camera_around_an_arrival(self):
        phone = self.device(1, seconds=600)
        (one,) = self.found(phone, self.device(2, seconds=9000), clips=(1800, 700))
        self.assertEqual((one["what"], one["device"]), ("camera", 1))
        self.assertEqual(one["time"], self.NOW - 700)
        self.assertEqual(self.what(phone, clips=(1000,)), [])
        self.assertEqual(self.what(self.device(1, seconds=7200), clips=(7200,)), [])

    def test_two_sensors_agree(self):
        self.assertEqual(
            self.what(self.device(1), self.device(2, "bluetooth", seconds=100)),
            ["both"],
        )
        late = self.device(2, "bluetooth", seconds=600)
        self.assertEqual(self.what(self.device(1), late), [])

    def test_unusual_and_learning(self):
        self.assertEqual(self.what(wifi={"now": 3, "usual": 1, "days": 9}), ["unusual"])
        self.assertEqual(self.what(wifi={"now": 1, "usual": 1, "days": 9}), [])
        new = {"now": 3, "usual": None, "days": 2}
        self.assertEqual(self.what(wifi=new, bluetooth=None), ["learning"])

    def test_something_that_stays(self):
        tag = self.device(1, "bluetooth", seconds=4 * 3600, trend="steady")
        self.assertEqual(self.what(tag), ["stays"])


class CloserTest(Tracking):
    def approach(self, levels):
        for level in levels:
            self.hear(fixed(TAG, level), windows=6)

    def test_approach_at_night_alerts_once_more(self):
        self.start()
        self.approach([-85] * 4 + [-60] * 4)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("coming closer", self.sent[1][0])
        (event,) = self.events()
        self.assertEqual((event["closer"], event["unusual"]), (1, 0))
        self.approach([-85] * 8 + [-60] * 4)
        self.assertEqual(len(self.sent), 2)

    def test_by_day_it_is_only_noted(self):
        self.start(wall=DAY)
        self.approach([-85] * 4 + [-60] * 4)
        self.assertEqual((self.sent, self.events()[0]["closer"]), ([], 1))

    def test_closer_but_still_far_is_not_noted(self):
        self.start()
        self.approach([-88] * 4 + [-81] * 4)
        self.assertEqual((len(self.sent), self.events()[0]["closer"]), (1, 0))

    def test_unusual_hour_is_noted(self):
        for day in range(6, 0, -1):
            past = Hours(bluetooth_store.get_meta(self.database, "hours", None))
            past.add(NIGHT - day * 86400, 1, 0)
            bluetooth_store.set_meta(self.database, "hours", past.kept())
        self.start()
        self.hear(fixed(TAG), windows=4)
        self.assertEqual(self.events()[0]["unusual"], 1)

    def test_older_database_gets_the_new_columns(self):
        for column in ("closer", "unusual"):
            self.database.execute(f"ALTER TABLE events DROP COLUMN {column}")
        bluetooth_store.connect().close()
        self.start()
        self.hear(fixed(TAG), windows=4)
        self.assertEqual(self.events()[0]["closer"], 0)

    def test_wifi_visit_comes_closer_once(self):
        watch = wifi_watch.Watch(-85, set())
        moments = [(age, -80 if age > 60 else -50) for age in range(150, -1, -5)]
        found = []
        for age, signal in moments:
            watch.see(Sighting(PHONE, signal, None), 10_000 - age)
            found.append(watch.comes_closer(10_000 - age))
        self.assertEqual(found.count(True), 1)
        self.assertTrue(watch.visit["closer"])


class ScoreTest(unittest.TestCase):
    def test_closer_and_unusual_add_points(self):
        def points(**data):
            signal = Signal("a", "wifi", "device", 1000.0, 1100.0, data=data)
            return score([signal], lambda _: True, set(), 1100.0).points

        self.assertEqual(points(), 35)
        self.assertEqual(points(closer=True, unusual=True), 50)


class NotesTest(unittest.TestCase):
    def test_words_for_the_timeline(self):
        for marks, near, seconds, expected in (
            ({}, "far", 20, ["Passed by, heard for under a minute"]),
            ({}, "near", 20, []),
            ({}, None, 20, []),
            ({}, "far", None, []),
            ({"closer": 1}, "medium", 1200, ["Came closer", "Stayed about 20 minutes"]),
            ({"closer": True}, "medium", 20, ["Came closer"]),
        ):
            with self.subTest(expected):
                end = None if seconds is None else 1000 + seconds
                self.assertEqual(notes(marks, near, 1000, end), expected)


class MapTest(Tracking):
    def setUp(self):
        super().setUp()
        for name in ("SETTINGS", "CLIPS", "WIFI_NOW", "PROTECTION_NOW", "WIFI_HOURS"):
            patch = mock.patch.object(files, name, self.folder / f"{name}.json")
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(camera_net, "LEASES", self.folder / "leases")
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
        self.assertEqual(view["bluetooth"]["hours"][-1][1:], [4, 3])
        text = json.dumps(view)
        for address in (TAG, TV, watch.address, private(1).address):
            self.assertNotIn(address, text)

    def test_maker_that_the_device_says(self):
        self.start()
        self.hear(Report(TAG, True, -60, False, "Watch", 0x87), windows=3)
        with mock.patch.object(makers, "company", {0x87: "Garmin"}.get):
            (device,) = self.publish()["devices"]
        self.assertEqual((device["maker"], device["maker_said"]), ("Garmin", True))

    def test_equipment_gets_a_better_name(self):
        self.start()
        self.enroll(TV, "equipment", "Stays put")
        self.hear(fixed(TV, -50), windows=3)
        (device,) = self.publish()["devices"]
        self.assertEqual(device["ends"], TV[-5:])
        before = self.tracker.devices[TV]["rssi"]
        change = {"id": device["number"], "name": "Office TV", "kind": "equipment"}
        bluetooth_view.act("enroll", change)
        self.hear(fixed(TV, -50))
        (device,) = self.publish()["devices"]
        self.assertEqual((device["name"], device["status"]), ("Office TV", "equipment"))
        self.assertEqual(self.tracker.devices[TV]["rssi"], before)

    def test_own_cameras_and_devices_on_the_own_network(self):
        camera, plug = "00:11:22:00:00:02", "00:11:22:00:00:03"
        camera_net.LEASES.write_text(f"1 {plug} 10.0.0.9 smart-plug *\n")
        watch = wifi_watch.Watch(-75, {ROUTER})
        watch.cameras = {camera: "gate"}
        now = time.time()
        for age in range(60, 0, -5):
            watch.see(Sighting(camera, -50, None), now - age)
            watch.see(Sighting(plug, -60, ROUTER), now - age)
        self.assertIsNone(watch.visit)
        watch.tidy(now)
        wifi_watch.publish("listening", watch)
        plug, camera = sorted(nearby.view()["devices"], key=lambda one: one["signal"])
        self.assertEqual((camera["status"], camera["camera"]), ("yours", "gate"))
        self.assertEqual((plug["status"], plug["host"]), ("yours", "smart-plug"))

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
