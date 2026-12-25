"""Check the settings against pytapo's own requests, with a stand-in connection."""

import logging
import time
import unittest

from pytapo import Tapo
from pytapo.asyncHandler import AsyncHandler

from tapo_bridge.camera import TapoCamera
from tapo_bridge.settings import (
    MAX_ATTEMPTS,
    Caretaker,
    build_write,
    check_settings,
)


class FakeTransport:
    """Answers like a camera and remembers every message it was sent."""

    method = "pytapo"

    def __init__(self):
        self.asyncHandler = AsyncHandler(None)
        self.sent = []
        self.ignores_writes = False
        self.answers = {
            "getDeviceInfo": {
                "device_info": {
                    "basic_info": {
                        "device_type": "SMART.IPCAMERA",
                        "battery_percent": 64,
                    }
                }
            },
            "getConnectionType": {"link_type": "wifi", "rssiValue": "-61"},
            "getSdCardStatus": {
                "harddisk_manage": {"hd_info": [{"hd_info_1": {"status": "normal"}}]}
            },
            "getLensMaskConfig": {"lens_mask": {"lens_mask_info": {"enabled": "off"}}},
            "getDetectionConfig": {
                "motion_detection": {
                    "motion_det": {"enabled": "on", "digital_sensitivity": "50"}
                }
            },
            "getPersonDetectionConfig": {
                "people_detection": {"detection": {"enabled": "off"}}
            },
            "getNightVisionModeConfig": {
                "image": {"switch": {"night_vision_mode": "md_night_vision"}}
            },
            # Answer of a C420, from github.com/JurajNyiri/pytapo/issues/105
            "getBatteryStatus": {
                "battery": {
                    "status": {
                        "power_mode": "BATTERY",
                        "battery_percent": 87,
                        "battery_charging": "NO",
                        "battery_temperature": -12,
                        "battery_overheated": False,
                    }
                }
            },
            "getClipsConfig": {
                "clips": {
                    "config": {
                        "clips_length": "20",
                        "record_buffer": "3",
                        "retrigger_time": "0",
                    }
                }
            },
            "getClockStatus": {
                "system": {"clock_status": {"seconds_from_1970": int(time.time())}}
            },
        }

    async def authenticate(self):
        pass

    async def close(self):
        pass

    async def send(self, message):
        requests = message["params"]["requests"]
        self.sent += requests
        return {
            "error_code": 0,
            "result": {"responses": [self._answer(request) for request in requests]},
        }

    def _answer(self, request):
        method = request["method"]
        if method.startswith("set"):
            if not self.ignores_writes:
                self._apply(self.answers["get" + method[3:]], request["params"])
            return {"method": method, "result": {}, "error_code": 0}
        if method in self.answers:
            return {"method": method, "result": self.answers[method], "error_code": 0}
        return {"method": method, "error_code": -40106}

    def _apply(self, current, changes):
        for key, value in changes.items():
            if isinstance(value, dict):
                self._apply(current[key], value)
            else:
                current[key] = value

    def writes(self):
        return [item for item in self.sent if item["method"].startswith("set")]


class TestCaretaker(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.transport = FakeTransport()
        self.camera = TapoCamera.__new__(TapoCamera)
        self.camera._tapo = Tapo(
            "10.0.0.2", "admin", "secret", transport=self.transport
        )
        self.addCleanup(lambda: self.transport.asyncHandler._loop.close())
        self.transport.sent.clear()

    def check(self, wanted, times=1):
        caretaker = Caretaker("barn", wanted)
        for _ in range(times):
            caretaker.check(self.camera)
        return caretaker

    def test_reads_everything_in_one_message(self):
        messages = []
        send = self.transport.send
        self.transport.send = lambda message: messages.append(1) or send(message)
        caretaker = self.check({})
        self.assertEqual(len(messages), 1)
        self.assertEqual(self.transport.writes(), [])
        self.assertEqual(caretaker.warnings, [])
        clock_error = caretaker.state.pop("clock_error_seconds")
        self.assertLess(abs(clock_error), 5)
        self.assertEqual(
            caretaker.state,
            {
                "motion_detection": True,
                "motion_sensitivity": "normal",
                "person_detection": False,
                "vehicle_detection": None,
                "night_vision": "smart",
                "privacy_mode": False,
                "clip_seconds": 20,
                "sd_card": "normal",
                "wifi_signal_dbm": -61,
                "battery_temperature": -12,
                "battery_charging": False,
                "battery_overheated": False,
            },
        )

    def test_writes_match_what_pytapo_sends(self):
        tapo = self.camera._tapo
        replies = {
            "getNightVisionModeConfig": self.transport.answers[
                "getNightVisionModeConfig"
            ],
            "getClipsConfig": self.transport.answers["getClipsConfig"],
        }
        cases = [
            ("motion_detection", False, lambda: tapo.setMotionDetection(False)),
            (
                "motion_sensitivity",
                "normal",
                lambda: tapo.setMotionDetection(None, "normal"),
            ),
            (
                "motion_sensitivity",
                "high",
                lambda: tapo.setMotionDetection(None, "high"),
            ),
            ("person_detection", True, lambda: tapo.setPersonDetection(True)),
            ("vehicle_detection", True, lambda: tapo.setVehicleDetection(True)),
            ("privacy_mode", False, lambda: tapo.setPrivacyMode(False)),
            (
                "night_vision",
                "infrared",
                lambda: tapo.setNightVisionModeConfig("inf_night_vision"),
            ),
            ("clip_seconds", 60, lambda: tapo.setClipsConfig(60, 3, 0)),
        ]
        self.transport.ignores_writes = True
        for name, value, send in cases:
            with self.subTest(name, value=value):
                ours = [
                    {"method": method, "params": params}
                    for method, params in build_write(name, value, replies).items()
                ]
                self.transport.sent.clear()
                send()
                self.assertEqual(ours, self.transport.writes())
        self.transport.sent.clear()
        tapo.setDayNightModeConfig("on")
        ((method, params),) = build_write("night_vision", "infrared", {}).items()
        self.assertEqual(
            self.transport.writes(), [{"method": method, "params": params}]
        )

    def test_changes_only_what_differs_and_only_once(self):
        wanted = {
            "motion_detection": True,
            "motion_sensitivity": "high",
            "person_detection": True,
            "night_vision": "infrared",
            "clip_seconds": 60,
        }
        caretaker = self.check(wanted, times=3)
        self.assertEqual(len(self.transport.writes()), 4)
        self.assertEqual(caretaker.warnings, [])
        self.assertEqual({key: caretaker.state[key] for key in wanted}, wanted)

    def test_gives_up_on_a_setting_that_does_not_stick(self):
        self.transport.ignores_writes = True
        caretaker = self.check({"person_detection": True}, times=MAX_ATTEMPTS + 3)
        self.assertEqual(len(self.transport.writes()), MAX_ATTEMPTS)
        self.assertEqual(
            caretaker.warnings, ["The camera does not accept 'person_detection'"]
        )

    def test_leaves_unknown_settings_alone(self):
        caretaker = self.check({"vehicle_detection": True})
        self.assertEqual(self.transport.writes(), [])
        self.assertIn("does not report 'vehicle_detection'", caretaker.warnings[0])

    def test_warns_about_a_blind_camera(self):
        answers = self.transport.answers
        answers["getLensMaskConfig"]["lens_mask"]["lens_mask_info"]["enabled"] = "on"
        motion = answers["getDetectionConfig"]["motion_detection"]["motion_det"]
        motion["enabled"] = "off"
        answers["getSdCardStatus"]["harddisk_manage"]["hd_info"] = [
            {"hd_info_1": {"status": "abnormal"}}
        ]
        clock = answers["getClockStatus"]["system"]["clock_status"]
        clock["seconds_from_1970"] -= 3600
        warnings = self.check({}).warnings
        self.assertEqual(len(warnings), 4)

    def test_a_camera_that_answers_nothing(self):
        self.transport.answers.clear()
        caretaker = self.check({})
        self.assertEqual(set(caretaker.state.values()), {None})
        self.assertEqual(caretaker.warnings, [])


class TestCheckSettings(unittest.TestCase):
    def test_rejects_mistakes(self):
        for raw in (
            [],
            {"zoom": 2},
            {"motion_detection": "on"},
            {"motion_sensitivity": "extreme"},
            {"night_vision": True},
            {"clip_seconds": 5},
            {"clip_seconds": True},
        ):
            with self.subTest(raw), self.assertRaises(ValueError):
                check_settings(raw)


if __name__ == "__main__":
    unittest.main()
