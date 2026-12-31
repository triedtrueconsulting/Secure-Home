import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from secure_home import files, health
from secure_home import health_sensors as sensors

DAY = 86400


class SensorsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        for name in ("SYS", "PROC"):
            patch = mock.patch.object(sensors, name, self.base)
            patch.start()
            self.addCleanup(patch.stop)

    def write(self, path, text):
        path = self.base / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{text}\n")

    def test_nothing_is_made_up(self):
        self.assertIsNone(sensors.processor())
        self.assertIsNone(sensors.drive())
        self.assertIsNone(sensors.drive_wear())
        self.assertIsNone(sensors.memory())
        self.assertIsNone(sensors.running_since(5))
        self.assertEqual(sensors.drive_errors(), 0)

    def test_hottest_core_and_its_limit(self):
        self.write("class/hwmon/hwmon0/name", "acpitz")
        self.write("class/hwmon/hwmon0/temp1_input", 99000)
        self.write("class/hwmon/hwmon1/name", "coretemp")
        for core, value in ((2, 41000), (3, 47000), (4, -128000)):
            self.write(f"class/hwmon/hwmon1/temp{core}_input", value)
            self.write(f"class/hwmon/hwmon1/temp{core}_crit", 90000)
        self.assertEqual(sensors.processor(), {"now": 47, "limit": 90})

    def test_falls_back_to_the_thermal_zone(self):
        self.write("class/thermal/thermal_zone0/type", "acpitz")
        self.write("class/thermal/thermal_zone0/temp", 20000)
        self.write("class/thermal/thermal_zone1/type", "x86_pkg_temp")
        self.write("class/thermal/thermal_zone1/temp", 52000)
        self.assertEqual(sensors.processor(), {"now": 52, "limit": None})

    def test_wear_faults_and_memory(self):
        self.write("block/mmcblk0/device/life_time", "0x02 0x0a")
        self.write("fs/ext4/mmcblk0p2/errors_count", 3)
        self.write("meminfo", "MemTotal: 4000000 kB\nMemAvailable: 1000000 kB")
        self.assertEqual(sensors.drive_wear(), 100)
        self.assertEqual(sensors.drive_errors(), 3)
        self.assertEqual(sensors.memory(), {"total_gb": 4.1, "used_percent": 75})

    def test_broken_programs(self):
        units = (
            "Id=secure-home-bridge.service\nActiveState=activating\nSubState=auto-restart\n\n"
            "Id=secure-home-control.service\nActiveState=active\nSubState=running\n\n"
            "Id=secure-home-copies.service\nActiveState=inactive\nSubState=dead\n\n"
            "Id=secure-home-phones.service\nActiveState=failed\nSubState=failed\n"
        )
        with mock.patch.object(sensors.subprocess, "run") as run:
            run.return_value.stdout = units
            self.assertEqual(sensors.broken_programs(), ["bridge", "phones"])


def camera(battery=80, heat=10, minutes=5, failures=0, moved=None, **state):
    return {
        "battery": battery,
        "failed_checks_in_a_row": failures,
        "warnings": [],
        "camera_checked_minutes_ago": minutes,
        "camera": {"battery_temperature": heat, "wifi_signal_dbm": -60} | state,
        "transfers": moved,
    }


def rows(one, days_left=None):
    return {
        row["name"]: row for row in health.camera_rows("front_door", one, days_left)
    }


class CameraTest(unittest.TestCase):
    def test_a_healthy_camera(self):
        found = rows(camera())
        self.assertEqual({row["good"] for row in found.values()}, {True})
        self.assertEqual(found["Temperature"]["text"], "10 °C (50 °F), 5 minutes ago")

    def test_temperatures_from_cold_to_hot(self):
        for heat, good, words in (
            (-21, False, "may switch off"),
            (-20, None, "Too cold to charge"),
            (-1, None, "Too cold to charge"),
            (0, True, ""),
            (45, True, ""),
            (46, False, "Give it shade"),
        ):
            with self.subTest(heat):
                found = rows(camera(heat=heat))["Temperature"]
                self.assertIs(found["good"], good)
                self.assertIn(words, found["text"])
                self.assertEqual("alert" in found, good is False)

    def test_an_old_or_missing_temperature_is_not_shown(self):
        self.assertNotIn("Temperature", rows(camera(heat=None)))
        self.assertNotIn("Temperature", rows(camera(minutes=None)))
        self.assertNotIn("Temperature", rows(camera(heat=-30, minutes=25 * 60)))

    def test_the_cameras_own_heat_alarm_counts_without_a_number(self):
        found = rows(camera(heat=None, battery_overheated=True))["Temperature"]
        self.assertIs(found["good"], False)

    def test_low_battery_in_the_cold_says_to_bring_it_in(self):
        self.assertIn("indoors", rows(camera(battery=22, heat=-8))["Battery"]["text"])
        self.assertIn("panel", rows(camera(battery=22, heat=8))["Battery"]["text"])

    def test_not_answering(self):
        found = rows(camera(failures=3))["Connection"]
        self.assertIs(found["good"], False)
        self.assertIn("front door", found["alert"]["title"])

    def test_offline(self):
        """Said by the bridge, before any sign-in has failed three times."""
        gone = camera() | {"online": False, "silent_minutes": 12}
        found = rows(gone)["Connection"]
        self.assertIs(found["good"], False)
        self.assertIn("12 minutes ago", found["text"])
        self.assertIn("offline", found["alert"]["title"])
        self.assertTrue(found["alert"]["urgent"])

    def test_online(self):
        there = {"online": True, "silent_minutes": 0}
        found = rows(camera() | there)["Connection"]
        self.assertIs(found["good"], True)
        self.assertEqual(found["text"], "Online, answered just now")
        found = rows(camera(failures=3) | there)["Connection"]
        self.assertIs(found["good"], False)
        self.assertIn("password", found["text"])

    def test_there_but_no_video(self):
        for online, failures, said in (
            (True, 2, False),
            (True, 3, True),
            (False, 3, False),  # then being offline is the news
        ):
            with self.subTest(online=online, failures=failures):
                one = camera() | {
                    "online": online,
                    "video_failures": failures,
                    "video_problem": "timed out",
                }
                self.assertEqual("alert" in rows(one).get("Video", {}), said)

    def test_video_in_words(self):
        moved = {
            "good": 8,
            "failed": 1,
            "broke_off": 1,
            "bytes": 120_000_000,
            "wait_seconds": 3.2,
            "longest_pause": 5.0,
            "clip_mbps": 12.5,
        }
        found = rows(camera(moved=moved))["Video"]
        self.assertIsNone(found["good"])
        self.assertEqual(
            found["text"],
            "8 of 10 arrived whole, 120 MB, 1 broke off, 1 never came, "
            "first picture after 3.2 s, longest gap 5 s, clips at 12.5 Mbit/s",
        )

    def test_cameras_that_send_all_day(self):
        stats = {
            "cameras": {
                "gate": {"camera_fps": 0, "expected_fps": 5},
                "yard": {
                    "camera_fps": 5.1,
                    "expected_fps": 5,
                    "connection_quality": "poor",
                    "reconnects_last_hour": 4,
                },
                "barn": {"camera_fps": 0},
            }
        }
        found = health.frigate_rows(stats, {"barn"})
        self.assertEqual(set(found), {"gate", "yard"})
        self.assertIs(found["gate"][0]["good"], False)
        self.assertIsNone(found["yard"][0]["good"])
        self.assertEqual(health.frigate_rows(None, set()), {})


class ComputerTest(unittest.TestCase):
    def test_processor(self):
        for now, limit, good, urgent in (
            (5, 90, False, False),
            (6, 90, True, None),
            (84, 90, True, None),
            (85, 90, False, True),
            (85, None, False, True),
            (85, 100, True, None),
        ):
            with self.subTest(now=now, limit=limit):
                found = {"now": now, "limit": limit}
                with mock.patch.object(sensors, "processor", return_value=found):
                    row = health._processor()
                self.assertIs(row["good"], good)
                self.assertIs(row.get("alert", {}).get("urgent"), urgent)

    def test_copies(self):
        state = dict.fromkeys(("problem", "waiting", "missed", "mbps"))
        self.assertEqual(health.copies_rows({"host": None}), [])
        self.assertIsNone(health.copies_rows(state | {"host": "nas"})[0]["good"])
        done = state | {"host": "nas", "waiting": 0, "missed": 2, "mbps": 88.0}
        texts = [row["text"] for row in health.copies_rows(done)]
        self.assertIn("88 Mbit/s", texts[0])
        self.assertIn("2 were deleted", texts[1])


class HealthWatchTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.now = 1_800_000_000.0
        self.bridge = {"barn": camera()}
        self.silent = self.night = False
        self.heat = {"now": 50, "limit": 90}
        self.sent = []
        self.wake = mock.Mock()
        self.storage = {"free_gb": 50, "used_percent": 20, "missing": False}
        for target, name, value in (
            (health, "HISTORY", self.base / "health.jsonl"),
            (health, "TOLD", self.base / "told.json"),
            (files, "SETTINGS", self.base / "settings.json"),
            (health.copies, "CONNECTION", self.base / "copies.json"),
            (sensors, "processor", lambda: self.heat),
            (sensors, "drive_errors", lambda: 0),
            (sensors, "broken_programs", list),
            (sensors, "busy_percent", lambda: 10),
            (health.silent, "get", lambda: self.silent),
            (health.alerts, "night", lambda _: self.night),
            (health.alerts, "wake", self.wake),
            (health.alerts, "send", lambda title, *_, **how: self.sent.append(title)),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.start()

    def start(self):
        self.watch = health.HealthWatch(
            lambda: self.bridge, lambda: ["barn"], lambda: self.storage
        )

    def pass_minutes(self, minutes):
        for _ in range(minutes):
            self.now += 60
            self.watch.look(self.now)

    def test_nothing_to_say_when_all_is_well(self):
        self.pass_minutes(10)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.watch.problems(), {"barn": [], "": []})

    def test_says_a_low_battery_once(self):
        self.bridge["barn"] = camera(battery=22)
        self.pass_minutes(3)
        self.assertEqual(self.sent, [])
        self.pass_minutes(60)
        self.assertEqual(self.sent, ["The barn camera's battery is low: 22%"])
        self.start()  # the control center restarted
        self.pass_minutes(10)
        # The sun helped for an hour, which is not worth starting over
        self.bridge["barn"] = camera(battery=27)
        self.pass_minutes(60)
        self.bridge["barn"] = camera(battery=22)
        self.pass_minutes(10)
        self.assertEqual(len(self.sent), 1)
        self.bridge["barn"] = camera(battery=60)
        self.pass_minutes(7 * 60)
        self.bridge["barn"] = camera(battery=22)
        self.pass_minutes(10)
        self.assertEqual(len(self.sent), 2)

    def test_waits_for_the_morning_and_for_silent_mode(self):
        self.night = True
        self.bridge["barn"] = camera(heat=-25)
        self.pass_minutes(10)
        self.night, self.silent = False, True
        self.pass_minutes(10)
        self.assertEqual(self.sent, [])
        self.silent = False
        self.pass_minutes(1)
        self.assertEqual(self.sent, ["The barn camera is too cold"])

    def test_a_computer_about_to_switch_off_is_said_at_night_too(self):
        self.night = True
        self.heat = {"now": 88, "limit": 90}
        self.pass_minutes(5)
        self.assertEqual(self.sent, ["The laptop is too hot"])
        self.wake.assert_called_once()

    def test_a_short_peak_is_not_said(self):
        self.heat = {"now": 88, "limit": 90}
        self.pass_minutes(2)
        self.heat = {"now": 60, "limit": 90}
        self.pass_minutes(5)
        self.heat = {"now": 88, "limit": 90}
        self.pass_minutes(2)
        self.assertEqual(self.sent, [])

    def test_the_bridge_does_not_answer(self):
        self.bridge = None
        self.pass_minutes(5)
        self.assertEqual(self.sent, ["The cameras can't be reached"])
        self.assertEqual(len(self.watch.problems()["barn"]), 1)

    def test_history_survives_a_restart_and_half_a_line(self):
        self.pass_minutes(25)
        self.heat = {"now": 71, "limit": 90}
        self.pass_minutes(1)
        self.heat = {"now": 50, "limit": 90}
        self.pass_minutes(10)
        with health.HISTORY.open("a") as file:
            file.write('{"t": 5, "came')
        self.start()
        kept = self.watch.history.lines()
        self.assertEqual(len(kept), 4)
        self.assertEqual(kept[-1]["cpu"], 71)  # the hottest since the line before
        self.assertEqual(self.watch.history.camera("barn")[0][1:], (80, 10))
        json.dumps(self.watch.view())

    def test_history_keeps_a_week(self):
        for _ in range(200):
            self.now += 3600
            self.watch.look(self.now)
        self.assertLessEqual(len(self.watch.history.lines()), 168)
        self.start()
        self.assertLess(len(self.watch.history.lines()), 200)

    def test_a_reading_from_long_ago_is_not_kept_again(self):
        self.bridge["barn"] = camera(minutes=30)
        self.pass_minutes(1)
        self.assertEqual(self.watch.history.camera("barn")[0][1:], (80, None))

    def fall(self, days, per_day):
        for step in range(days * 24 + 1):
            self.bridge["barn"] = camera(battery=round(80 - per_day * step / 24))
            self.watch.look(self.now + step * 3600)
        self.now += days * DAY
        return self.watch.history.days_left("barn", self.now)

    def test_forecast_from_a_falling_battery(self):
        self.assertAlmostEqual(self.fall(2, 10), 5.5, delta=0.3)
        self.watch.look(self.now + 60)
        battery = self.watch.view()["cameras"]["barn"][1]
        self.assertIn("About 6 days", battery["text"])

    def test_no_forecast_from_a_few_hours_or_a_steady_battery(self):
        self.bridge["barn"] = camera(battery=80)
        self.watch.look(self.now)
        self.bridge["barn"] = camera(battery=60)
        self.watch.look(self.now + 7200)
        self.assertIsNone(self.watch.history.days_left("barn", self.now + 7200))
        self.now += 10 * DAY
        self.assertIsNone(self.fall(3, 0.5))


if __name__ == "__main__":
    unittest.main()
