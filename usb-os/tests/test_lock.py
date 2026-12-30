import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from secure_home import control, files, lock


class LockTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pin = Path(folder.name) / "lock.json"
        self.sent = []
        self.clock, self.wall = 1000.0, time.time()
        for target, name, value in (
            (lock, "PIN", self.pin),
            (lock, "ROUNDS", 10),
            (files, "WINDOWS", self.pin.with_name("none")),
            (lock.alerts, "send", lambda title, *_, **__: self.sent.append(title)),
            (lock.time, "monotonic", lambda: self.clock),
            (lock.time, "time", lambda: self.wall),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.lock = lock.Lock()

    def close_later(self):
        self.clock += lock.OPEN_SECONDS + 1

    def test_without_a_pin_everything_works(self):
        self.lock.check("/api/power")
        self.assertEqual(self.lock.view()["set"], False)

    def test_a_pin_guards_changes_and_not_warnings(self):
        self.lock.set({"pin": "4711"})
        self.lock.check("/api/power")  # whoever chose it is still there
        self.close_later()
        for path in ("/api/power", "/api/bluetooth/silent", "/api/lock/set"):
            with self.assertRaises(lock.Locked):
                self.lock.check(path)
        # Only the exact address, and nothing that begins or ends like it
        for path in ("/api/cases/1/seen/x", "/api/sounds/play/../../power", "/x/seen"):
            with self.assertRaises(lock.Locked):
                self.lock.check(path)
        for path in ("/api/watch/seen", "/api/sounds/play", "/api/lock/open"):
            self.lock.check(path)
        self.assertTrue(self.lock.closed())
        self.lock.open({"pin": "4711"})
        self.lock.check("/api/power")
        self.assertNotIn("4711", self.pin.read_text())

    def test_guessing_is_slow_and_reported(self):
        self.lock.set({"pin": "4711"})
        self.close_later()
        for _ in range(lock.MAX_ATTEMPTS):
            with self.assertRaisesRegex(ValueError, "not right"):
                self.lock.open({"pin": "0000"})
        self.assertEqual(self.sent, ["Wrong PIN at the laptop"])
        with self.assertRaisesRegex(ValueError, "Wait"):
            self.lock.open({"pin": "4711"})
        self.clock += lock.WAIT_SECONDS + 1
        self.lock.open({"pin": "4711"})
        self.assertFalse(self.lock.closed())

    def test_wrong_values(self):
        for pin in ("123", "abcd", "1" * 13, None, 4711, "12 34"):
            with self.assertRaises(ValueError):
                self.lock.set({"pin": pin})
        self.lock.set({"pin": "4711"})
        self.close_later()
        for pin in (None, 4711.0, "", {}):
            with self.assertRaises(ValueError):
                self.lock.open({"pin": pin})

    def test_a_forgotten_pin_goes_a_day_later_unless_somebody_knows_it(self):
        self.lock.set({"pin": "4711"})
        self.close_later()
        self.lock.forgot({})
        self.lock.forgot({})
        self.assertEqual(self.sent, ["The PIN will be removed in 24 hours"])
        self.wall += lock.FORGOTTEN_SECONDS - 60
        self.assertTrue(self.lock.closed())
        self.lock.open({"pin": "4711"})
        self.close_later()
        self.wall += lock.FORGOTTEN_SECONDS
        self.assertTrue(self.lock.closed())
        self.lock.forgot({})
        self.wall += lock.FORGOTTEN_SECONDS + 1
        self.assertFalse(self.lock.closed())
        self.assertFalse(self.pin.exists())

    def test_setting_the_clock_back_starts_the_day_again(self):
        self.lock.set({"pin": "4711"})
        self.close_later()
        self.lock.forgot({})
        self.wall -= 40 * 86400
        self.assertTrue(self.lock.closed())
        self.wall += lock.FORGOTTEN_SECONDS - 60
        self.assertTrue(self.lock.closed())

    def test_every_change_is_guarded_except_the_named_ones(self):
        free = {path for path in control.CHANGE if lock.ALWAYS.fullmatch(path)}
        self.assertEqual(
            free,
            {
                *("/api/nearby/seen", "/api/power/seen", "/api/protection/seen"),
                *("/api/watch/seen", "/api/sounds/play", "/api/sounds/stop"),
                *("/api/speaker/done", "/api/lock/open", "/api/lock/close"),
                "/api/lock/forgot",
            },
        )


if __name__ == "__main__":
    unittest.main()
