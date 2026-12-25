import tempfile
import unittest
from pathlib import Path
from unittest import mock

from secure_home import files, mains

PLUGGED = {"percent": 90, "charging": True}
UNPLUGGED = {"percent": 90, "charging": False}


class BatteryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        patch = mock.patch.object(mains, "SUPPLIES", self.base)
        patch.start()
        self.addCleanup(patch.stop)

    def supply(self, name, **values):
        (self.base / name).mkdir(exist_ok=True)
        for key, value in values.items():
            (self.base / name / key).write_text(f"{value}\n")

    def test_reads_battery_and_plug(self):
        self.assertIsNone(mains.battery())
        # A wireless mouse is not this computer's battery.
        self.supply("A", type="Battery", scope="Device", capacity=5, status="Unknown")
        self.supply("AC0", type="Mains", online=1)
        self.assertIsNone(mains.battery())
        self.supply("BAT0", type="Battery", capacity=88, status="Not charging")
        self.assertEqual(mains.battery(), {"percent": 88, "charging": True})
        self.supply("AC0", online=0)
        self.assertEqual(mains.battery(), {"percent": 88, "charging": False})

    def test_works_without_a_plug_sensor(self):
        self.supply("BAT1", type="Battery", capacity=50, status="Discharging")
        self.assertEqual(mains.battery(), {"percent": 50, "charging": False})
        self.supply("BAT1", status="Charging")
        self.assertEqual(mains.battery(), {"percent": 50, "charging": True})


class PowerWatchTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = 1_000_000.0
        self.silent = False
        self.sent = []
        self.wake = mock.Mock()
        for target, name, value in (
            (files, "POWER", Path(folder.name) / "power.json"),
            (mains.alerts, "wake", self.wake),
            (mains.alerts, "send", lambda *text, **how: self.sent.append((text, how))),
            (mains.silent, "get", lambda: self.silent),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.watch = mains.PowerWatch()

    def seconds(self, count, battery):
        for _ in range(0, count, mains.LOOK_SECONDS):
            self.now += mains.LOOK_SECONDS
            self.watch.look(battery, self.now)

    def titles(self):
        return [text[0] for text, _ in self.sent]

    def test_losing_power_alerts_once_and_says_when_it_is_back(self):
        self.seconds(60, PLUGGED)
        self.assertIsNone(self.watch.alert())
        self.seconds(20, UNPLUGGED)
        self.assertEqual(self.titles(), ["The laptop lost power"])
        self.assertTrue(self.sent[0][1]["urgent"])
        self.wake.assert_called_once()
        self.assertEqual(self.watch.alert()["title"], "This laptop lost power")
        self.seconds(3600, UNPLUGGED)
        self.assertEqual(len(self.sent), 1)
        self.seconds(130, PLUGGED)
        self.assertEqual(self.titles()[1:], ["The laptop has power again"])
        self.assertIsNone(self.watch.alert())

    def test_a_loose_plug_does_not_repeat_the_alert(self):
        self.seconds(5, UNPLUGGED)
        self.seconds(60, PLUGGED)
        self.assertEqual(self.sent, [])
        for _ in range(20):
            self.seconds(30, UNPLUGGED)
            self.seconds(60, PLUGGED)
        self.assertEqual(len(self.sent), 1)

    def test_a_low_battery_alerts_again(self):
        self.seconds(20, UNPLUGGED)
        self.watch.dismiss({})
        self.assertIsNone(self.watch.alert())
        self.seconds(60, UNPLUGGED | {"percent": 20})
        self.assertEqual(self.titles()[1:], ["Laptop battery is low"])
        self.assertEqual(self.watch.alert()["title"], "Laptop battery is low")
        # A reading that goes up and down is not news.
        self.seconds(60, UNPLUGGED | {"percent": 21})
        self.seconds(60, UNPLUGGED | {"percent": 19})
        self.assertEqual(len(self.sent), 2)

    def test_silent_mode_holds_the_alert_back_until_it_ends(self):
        self.silent = True
        self.seconds(300, UNPLUGGED)
        self.assertEqual(self.sent, [])
        self.assertIsNone(self.watch.alert())
        self.silent = False
        self.seconds(5, UNPLUGGED)
        self.assertEqual(self.titles(), ["The laptop lost power"])

    def test_a_restart_of_the_control_center_does_not_repeat_it(self):
        self.seconds(20, UNPLUGGED)
        self.watch = mains.PowerWatch()
        self.seconds(60, UNPLUGGED)
        self.assertEqual(len(self.sent), 1)
        self.assertIsNotNone(self.watch.alert())

    def test_a_computer_without_a_battery_is_left_alone(self):
        self.seconds(60, None)
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
