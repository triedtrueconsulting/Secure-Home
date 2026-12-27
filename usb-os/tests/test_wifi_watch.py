import json
import tempfile
import time
import unittest
from pathlib import Path

from secure_home import files
from secure_home.wifi_frames import Sighting
from secure_home.wifi_watch import NEARBY_SECONDS, VISIT_GAP_SECONDS, VisitLog, Watch

FARM = "00:11:22:33:44:55"
NEIGHBOR = "66:77:88:99:aa:bb"


class WatchTest(unittest.TestCase):
    def setUp(self):
        self.watch = Watch(-75, {FARM})

    def see(self, device, times=3, signal=-60, network=None, now=1000.0):
        return [
            self.watch.see(Sighting(device, signal, network), now) for _ in range(times)
        ]

    def test_unknown_device_starts_one_visit(self):
        self.assertEqual(self.see("phone", 5), [False, False, True, False, False])
        self.assertEqual(self.watch.visit["distance"], "medium")

    def test_changing_addresses_stay_one_visit(self):
        self.see("first")
        self.assertNotIn(True, self.see("second", signal=-50, now=1060.0))
        self.assertEqual(self.watch.visit["signals"], 2)
        self.assertEqual(self.watch.visit["end"], 1060.0)
        self.assertEqual(self.watch.visit["distance"], "near")

    def test_no_visit_for_enrolled_or_connected_devices(self):
        self.watch.enrolled = {"worker": "Sam"}
        self.see("worker")
        self.see("camera", network=FARM)
        self.assertIsNone(self.watch.visit)
        self.see("phone")
        self.assertEqual(self.watch.visit["enrolled_nearby"], ["Sam"])

    def test_own_card_is_not_a_visitor(self):
        for second in range(5):
            self.assertFalse(self.watch.see(Sighting(FARM, -30, None), second))
        self.assertEqual(self.watch.nearby, {})

    def test_neighbors_and_weak_signals_are_not_even_remembered(self):
        self.see("neighbor", network=NEIGHBOR)
        self.see("far", signal=-90)
        self.see("unmeasured", signal=None)
        self.assertEqual(self.watch.nearby, {})

    def test_visit_ends_after_a_quiet_time(self):
        self.see("phone")
        self.assertIsNone(self.watch.tidy(1000.0 + VISIT_GAP_SECONDS))
        self.assertEqual(self.watch.tidy(1001.0 + VISIT_GAP_SECONDS)["start"], 1000.0)
        self.watch.tidy(1001.0 + NEARBY_SECONDS)
        self.assertEqual(self.watch.nearby, {})

    def test_log_holds_no_address_and_expires(self):
        self.see("a2:b4:c6:d8:e0:f2")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "log.json"
            log = VisitLog(path, keep_days=14)
            log.save(self.watch.visit)
            log.save(self.watch.visit | {"end": 1100.0})
            self.assertNotIn("a2:b4", path.read_text())
            self.assertEqual([v["end"] for v in json.loads(path.read_text())], [1100.0])
            log.delete_old(1100.0 + 14 * 86400 + 1)
            self.assertEqual(json.loads(path.read_text()), [])


class NightTest(unittest.TestCase):
    def test_night_can_pass_midnight(self):
        import time

        def at(hour):
            return time.mktime((2026, 12, 24, hour, 30, 0, 0, 0, -1))

        settings = {"night": {"from": "20:00", "to": "06:00"}}
        nights = [hour for hour in range(24) if files.is_night(settings, at(hour))]
        self.assertEqual(nights, [0, 1, 2, 3, 4, 5, 20, 21, 22, 23])
        settings = {"night": {"from": "01:00", "to": "03:00"}}
        nights = [hour for hour in range(24) if files.is_night(settings, at(hour))]
        self.assertEqual(nights, [1, 2])

    def test_alert_hours_can_differ_from_the_night(self):
        def at(hour):
            return time.mktime((2026, 1, 5, hour, 30, 0, 0, 0, -1))

        def hours(**chosen):
            settings = files.DEFAULT_SETTINGS | {
                "alert_hours": files.DEFAULT_SETTINGS["alert_hours"] | chosen
            }
            return [hour for hour in range(24) if files.may_alert(settings, at(hour))]

        self.assertEqual(hours(), [0, 1, 2, 3, 4, 5, 20, 21, 22, 23])
        self.assertEqual(hours(when="always"), list(range(24)))
        chosen = {"when": "hours", "from": "09:00", "to": "12:00"}
        self.assertEqual(hours(**chosen), [9, 10, 11])
        chosen = {"when": "hours", "from": "22:00", "to": "02:00"}
        self.assertEqual(hours(**chosen), [0, 1, 22, 23])


if __name__ == "__main__":
    unittest.main()
