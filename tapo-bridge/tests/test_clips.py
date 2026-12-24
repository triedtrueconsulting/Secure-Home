import json
import tempfile
import time
import unittest
from pathlib import Path

from tapo_bridge.clips import Clip, ClipStore


class TestClipStore(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = ClipStore(self.folder)

    def add(self, clip: Clip):
        path = self.store.incoming / clip.filename
        path.write_bytes(b"video")
        self.store.add(path, clip)

    def history(self) -> list[dict]:
        lines = (self.folder / "playback.jsonl").read_text().splitlines()
        return [json.loads(line) for line in lines]

    def test_queue_is_in_recording_order_and_survives_a_restart(self):
        self.add(Clip(200, 230))
        self.add(Clip(100, 130))
        self.store.cursor = 200
        reopened = ClipStore(self.folder)
        self.assertEqual(reopened.pending_clips(), [Clip(100, 130), Clip(200, 230)])
        self.assertEqual(reopened.cursor, 200)

    def test_first_run_starts_from_now(self):
        self.assertAlmostEqual(self.store.cursor, time.time(), delta=2)

    def test_history_maps_playback_time_to_recording_time(self):
        self.add(Clip(100, 130))
        self.store.finish(Clip(100, 130), 5000.123)
        self.assertEqual(self.store.pending_clips(), [])
        self.assertEqual(
            self.history(),
            [
                {
                    "clip": "100-130.mp4",
                    "recorded_start": 100,
                    "recorded_end": 130,
                    "played_start": 5000.12,
                }
            ],
        )

    def test_only_old_played_clips_are_deleted(self):
        now = int(time.time())
        old, recent = Clip(100, 130), Clip(now - 60, now - 30)
        waiting = Clip(200, 230)
        for clip in (old, recent, waiting):
            self.add(clip)
        self.store.finish(old, now)
        self.store.finish(recent, now)
        self.store.delete_older_than(14)
        self.assertEqual(
            [path.name for path in self.store.played.iterdir()], [recent.filename]
        )
        self.assertEqual([e["clip"] for e in self.history()], [recent.filename])
        self.assertEqual(self.store.pending_clips(), [waiting])


if __name__ == "__main__":
    unittest.main()
