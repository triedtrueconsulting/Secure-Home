import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from tapo_bridge import transfers
from tapo_bridge.camera import CameraBusyError
from tapo_bridge.settings import Caretaker
from tapo_bridge.shared import SharedCamera
from tapo_bridge.transfers import Transfers


class TestTransfers(unittest.TestCase):
    def setUp(self):
        self.clock = 1000.0
        self.transfers = Transfers()
        for name in ("monotonic", "time"):
            patch = mock.patch.object(transfers.time, name, lambda: self.clock)
            patch.start()
            self.addCleanup(patch.stop)

    def send(self, kind, *pieces, error=None):
        """Each piece is how long it took to come, and its size."""
        try:
            with self.transfers.measure(kind) as one:
                for seconds, size in pieces:
                    self.clock += seconds
                    one.add(size)
                if error:
                    raise error
        except type(error) if error else ():
            pass

    def test_nothing_was_sent(self):
        found = self.transfers.summary()
        self.assertEqual((found["good"], found["failed"], found["bytes"]), (0, 0, 0))
        self.assertIsNone(found["wait_seconds"])
        self.assertIsNone(found["longest_pause"])
        self.assertIsNone(found["clip_mbps"])

    def test_measures_the_wait_and_the_gaps(self):
        self.send("live", (3, 100), (1, 100), (6, 100))
        found = self.transfers.summary()
        self.assertEqual(found["wait_seconds"], 3)
        self.assertEqual(found["longest_pause"], 6)
        self.assertEqual((found["good"], found["bytes"]), (1, 300))

    def test_tells_failing_from_breaking_off(self):
        self.send("live", error=TimeoutError())
        self.send("live", (1, 100), error=ConnectionError())
        self.send("live")
        found = self.transfers.summary()
        self.assertEqual((found["good"], found["failed"]), (0, 2))
        self.assertEqual(found["broke_off"], 1)
        self.assertEqual(found["last_problem"], "failed")

    def test_another_viewer_is_not_a_fault(self):
        self.send("live", error=CameraBusyError())
        self.assertEqual(self.transfers.summary()["failed"], 0)

    def test_only_clips_show_how_fast_the_wifi_is(self):
        self.send("live", (10, 10_000_000))
        self.send("clip", (1, 1000))
        self.assertIsNone(self.transfers.summary()["clip_mbps"])
        self.send("clip", (4, 10_000_000))
        self.assertEqual(self.transfers.summary()["clip_mbps"], 20)

    def test_forgets_after_a_day(self):
        self.send("live", (1, 100))
        self.clock += transfers.DAY_SECONDS + 1
        self.send("clip", (1, 50))
        self.assertEqual(self.transfers.summary()["bytes"], 50)


class TestSharedCamera(unittest.TestCase):
    def setUp(self):
        self.camera = mock.Mock()
        self.shared = SharedCamera(lambda: self.camera, Caretaker("barn", {}))

    def test_live_video_and_clips_are_measured(self):
        def live(write, seconds, small=False):
            write(b"12345")
            raise ConnectionError

        self.camera.live = live
        with self.assertRaises(ConnectionError):
            self.shared.live(lambda chunk: None, 5)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "clip.mp4"
            path.write_bytes(b"123")
            self.camera.download.return_value = path
            self.assertEqual(self.shared.download(None, Path(folder)), path)
        found = self.shared.transfers.summary()
        self.assertEqual((found["good"], found["broke_off"]), (1, 1))
        self.assertEqual(found["bytes"], 8)


if __name__ == "__main__":
    unittest.main()
