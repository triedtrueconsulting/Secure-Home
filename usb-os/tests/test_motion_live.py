"""Movement at a Tapo camera at night: screen, phone and live view."""

import tempfile
import threading
import time
import unittest
from http.client import IncompleteRead
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from secure_home import files, live, motion_live


class MotionLiveTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.night, self.is_silent, self.sent = True, False, []
        fake_alerts = SimpleNamespace(
            send=lambda *text, quiet, camera: self.sent.append((*text, quiet))
        )
        fake_silent = SimpleNamespace(get=lambda: self.is_silent)
        for target, name, value in (
            (files, "SETTINGS", base / "settings.json"),
            (files, "WAKE", base / "wake"),
            (files, "is_night", lambda settings, now: self.night),
            (files.shutil, "chown", mock.Mock()),
            (motion_live, "alerts", fake_alerts),
            (motion_live, "silent", fake_silent),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.motion = motion_live.MotionLive()

    def move(self, camera="north_gate", later=0, reason=None):
        now = time.time()
        notice = {
            "id": int(now * 1000),
            "camera": camera,
            "recording": reason is None,
            "reason": reason,
        }
        self.motion.noticed(notice, now + later)
        return notice["id"]

    def test_wakes_the_screen_tells_the_phone_and_offers_the_video(self):
        number = self.move()
        self.assertEqual(self.motion.offer(), {"id": number, "camera": "north_gate"})
        self.assertTrue(files.WAKE.exists())
        self.assertEqual(self.sent[0][0], "Movement at North gate")
        self.assertIn("Recording now", self.sent[0][1])

    def test_alerts_by_day_when_chosen(self):
        self.night = False
        files.write_json(files.SETTINGS, {"alert_hours": {"when": "always"}})
        number = self.move()
        self.assertEqual(self.motion.offer(), {"id": number, "camera": "north_gate"})
        self.assertEqual(len(self.sent), 1)
        self.is_silent = True
        self.move("yard")
        self.assertEqual(len(self.sent), 1)

    def test_nothing_by_day_or_in_silent_mode(self):
        self.night = False
        self.move()
        self.night, self.is_silent = True, True
        self.move()
        self.assertIsNone(self.motion.offer())
        self.assertEqual(self.sent, [])
        self.assertFalse(files.WAKE.exists())

    def test_one_camera_does_not_ring_all_night(self):
        self.move()
        self.move(later=60)
        self.move("yard", later=60)
        self.move(later=motion_live.QUIET_SECONDS + 1)
        quiet = [text[2] for text in self.sent]
        self.assertEqual(quiet, [False, True, False, False])

    def test_repeated_movement_is_still_shown(self):
        self.move()
        time.sleep(0.01)
        newest = self.move(later=60)
        self.assertEqual(self.motion.offer()["id"], newest)

    def test_turned_off_still_tells(self):
        files.save_settings(files.load_settings() | {"motion_live": False})
        self.move()
        self.assertIsNone(self.motion.offer())
        self.assertEqual(len(self.sent), 1)

    def test_says_why_nothing_is_recorded(self):
        self.move(reason="The battery is at 9%, live view is off")
        self.assertIsNone(self.motion.offer())
        self.assertIn("battery is at 9%", self.sent[0][1])

    def test_offer_expires(self):
        self.motion._offer = {"id": int((time.time() - 60) * 1000), "camera": "yard"}
        self.assertIsNone(self.motion.offer())
        self.assertIsNone(self.motion.next_offer(0, 0.1))

    def test_an_answer_that_breaks_off_does_not_end_the_alerts(self):
        notice = {"id": 1, "camera": "yard", "recording": True, "reason": None}
        answers = [IncompleteRead(b""), [notice], KeyboardInterrupt()]
        ask = mock.patch.object(self.motion, "_ask_bridge", side_effect=answers)
        with ask, mock.patch.object(motion_live, "RETRY_SECONDS", 0):
            with self.assertLogs(motion_live.logger, "ERROR"):
                with self.assertRaises(KeyboardInterrupt):
                    self.motion.run()
        self.assertEqual(len(self.sent), 1)

    def test_a_clock_set_back_does_not_silence_the_alerts(self):
        self.move(later=5 * 3600)
        self.move()
        self.assertEqual([text[2] for text in self.sent], [False, False])

        self.motion._newest = int((time.time() + 5 * 3600) * 1000)
        with mock.patch.object(motion_live.urllib.request, "urlopen") as ask:
            ask.return_value.__enter__.return_value.read.return_value = b"[]"
            self.motion._ask_bridge()
        asked = int(ask.call_args[0][0].split("after=")[1].split("&")[0])
        self.assertAlmostEqual(asked / 1000, time.time(), delta=5)


class NobodyAskedTest(unittest.TestCase):
    def test_never_replaces_a_view_that_somebody_opened(self):
        proxy = live.LiveProxy()
        asked, leave = threading.Event(), threading.Event()

        def ask(camera, by_itself):
            asked.set()
            leave.wait(5)
            raise live.LiveError("gone")

        def watch():
            with self.assertRaises(live.LiveError):
                proxy.watch("yard", None)

        with mock.patch.object(live.LiveProxy, "_ask_bridge", staticmethod(ask)):
            viewer = threading.Thread(target=watch)
            viewer.start()
            asked.wait(5)
            with self.assertRaisesRegex(live.LiveError, "being watched"):
                proxy.watch("barn", None, by_itself=True)
            leave.set()
            viewer.join()
            with self.assertRaisesRegex(live.LiveError, "gone"):
                proxy.watch("barn", None, by_itself=True)


if __name__ == "__main__":
    unittest.main()
