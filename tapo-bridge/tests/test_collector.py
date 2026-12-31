import logging
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from tapo_bridge.camera import CameraBusyError, DownloadError
from tapo_bridge.clips import Clip, ClipStore
from tapo_bridge.collector import Collector

FIRST, SECOND = Clip(100, 130), Clip(200, 230)


class FakeCamera:
    def __init__(self):
        self.battery = 80
        self.errors = {}
        self.closed = False

    def battery_percent(self):
        return self.battery

    def clips_since(self, cursor):
        return [clip for clip in (FIRST, SECOND) if clip.start > cursor]

    def download(self, clip, folder):
        if clip in self.errors:
            raise self.errors[clip]
        path = folder / clip.filename
        path.write_bytes(b"video")
        return path

    def close(self):
        self.closed = True


class TestCollector(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = ClipStore(Path(folder.name))
        self.store.cursor = 0
        self.camera = FakeCamera()
        self.collector = self.make_collector(lambda: self.camera)

    def make_collector(self, connect):
        return Collector("barn", connect, self.store, 10, 30, 20, 14, threading.Event())

    def test_collects_each_clip_once(self):
        self.collector.poll()
        self.assertEqual(self.store.pending_clips(), [FIRST, SECOND])
        self.assertTrue(self.camera.closed)
        self.store.finish(FIRST, 1.0)
        self.collector.poll()
        self.assertEqual(self.store.pending_clips(), [SECOND])

    def test_low_battery_leaves_clips_for_later(self):
        self.camera.battery = 10
        self.collector.poll()
        self.assertEqual(self.store.pending_clips(), [])
        self.camera.battery = 60
        self.collector.poll()
        self.assertEqual(self.store.pending_clips(), [FIRST, SECOND])

    def test_full_storage_leaves_clips_on_the_camera(self):
        self.collector._max_bytes = 5  # the size of one clip
        self.collector.poll()
        self.assertEqual(self.store.pending_clips(), [FIRST])
        self.store.finish(FIRST, 1.0)
        self.collector.poll()
        self.assertEqual(self.store.pending_clips(), [SECOND])

    def test_unknown_battery_level_does_not_block(self):
        self.camera.battery = None
        self.collector.poll()
        self.assertEqual(len(self.store.pending_clips()), 2)

    def test_busy_camera_is_never_given_up_on(self):
        self.camera.errors[FIRST] = CameraBusyError("busy")
        for _ in range(5):
            self.collector.poll()
        self.assertTrue(self.collector._unfinished)
        self.assertEqual(self.store.pending_clips(), [])
        del self.camera.errors[FIRST]
        self.collector.poll()
        self.assertFalse(self.collector._unfinished)
        self.assertEqual(self.store.pending_clips(), [FIRST, SECOND])

    def test_broken_clip_is_skipped_after_three_tries(self):
        self.camera.errors[FIRST] = DownloadError("broken")
        self.collector.poll()
        self.collector.poll()
        self.assertEqual(self.store.pending_clips(), [])
        self.collector.poll()
        self.assertEqual(self.store.pending_clips(), [SECOND])

    def test_tries_are_counted_when_the_clock_error_wobbles(self):
        self.camera.errors[FIRST] = DownloadError("broken")
        for error in (0, 1, 2):
            shifted = Clip(FIRST.start + error, FIRST.end + error, error)
            self.camera.errors[shifted] = DownloadError("broken")
            self.camera.clips_since = lambda cursor, clip=shifted: [clip]
            self.collector.poll()
        self.assertEqual(self.store.cursor, FIRST.start + 2)

    def test_failed_logins_back_off(self):
        def refuse():
            raise Exception("Invalid authentication data")

        collector = self.make_collector(refuse)
        waits = []
        for _ in range(4):
            collector.poll()
            waits.append(collector.wait_minutes())
        self.assertEqual(waits, [20, 40, 60, 60])

    def test_checks_slow_down_when_quiet_and_speed_up_again(self):
        self.store.cursor = SECOND.start
        waits = []
        for _ in range(4):
            self.collector.poll()
            waits.append(self.collector.wait_minutes())
        self.assertEqual(waits, [20, 30, 30, 30])
        self.store.cursor = FIRST.start
        self.collector.poll()
        self.assertEqual(self.collector.wait_minutes(), 10)

    def test_reconnects_after_an_error(self):
        self.camera.errors[SECOND] = OSError("connection lost")
        self.collector.poll()
        self.assertTrue(self.camera.closed)
        self.assertEqual(self.store.pending_clips(), [FIRST])
        self.camera.errors.clear()
        self.collector.poll()
        self.assertEqual(self.store.pending_clips(), [FIRST, SECOND])
        self.assertEqual(self.collector.wait_minutes(), 10)

    def test_goes_on_watching_after_an_error(self):
        looks = []

        def look(now, last_used):
            looks.append(now)
            if len(looks) == 3:
                self.collector._stopping.set()
            raise OSError("No space left on device")

        self.collector._watcher = SimpleNamespace(
            look=look,
            battery=None,
            hears_traffic=lambda: False,
            missed_answer=lambda: False,
            last_answer=lambda: None,
            works=lambda now: False,
            checked=lambda *_: None,
        )
        self.collector._watch_seconds = 0.01
        self.store._cursor_file.write_text("")
        self.collector.run()
        self.assertEqual(len(looks), 3)

    def test_a_cursor_from_the_future_does_not_hide_new_clips(self):
        self.store.cursor = int(time.time()) + 10 * 86400
        self.assertAlmostEqual(self.collector._cursor(), time.time(), delta=2)
        self.assertAlmostEqual(self.store.cursor, time.time(), delta=2)


if __name__ == "__main__":
    unittest.main()
