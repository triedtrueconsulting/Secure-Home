import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tapo_bridge import clips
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
                    "clip": "100-130+0.mp4",
                    "recorded_start": 100,
                    "recorded_end": 130,
                    "played_start": 5000.12,
                    "clock_error": 0,
                }
            ],
        )

    def test_clock_correction_survives_a_restart(self):
        for error in (-7200, 95):
            with self.subTest(error):
                self.add(Clip(100, 130, error))
                clip = ClipStore(self.folder).pending_clips()[0]
                self.store.finish(clip, 5000)
                self.assertEqual(self.history()[-1]["clock_error"], error)

    def test_files_saved_before_corrections_were_recorded(self):
        (self.store.pending / "100-130.mp4").write_bytes(b"video")
        self.store.finish(self.store.pending_clips()[0], 5000)
        self.assertNotIn("clock_error", self.history()[0])
        self.assertTrue((self.store.played / "100-130.mp4").exists())

    def test_a_clip_that_is_played_while_making_room(self):
        self.add(Clip(100, 130))
        self.add(Clip(200, 230))
        look = Path.stat
        waiting = [Clip(100, 130)]

        def stat(path, **options):
            if waiting and path.name == waiting[0].filename:
                self.store.finish(waiting.pop(), 5000)
            return look(path, **options)

        with patch.object(Path, "stat", stat):
            self.assertTrue(self.store.make_room(1000))
        self.assertEqual(self.store.pending_clips(), [Clip(200, 230)])

    def test_clips_can_be_shown_before_frigate_has_seen_them(self):
        self.store = ClipStore(self.folder, show_at_once=True)
        first, second = Clip(100, 130), Clip(200, 230)
        self.add(first)
        self.add(second)
        self.assertTrue((self.store.played / first.filename).exists())
        self.assertIsNone(self.history()[0]["played_start"])
        self.assertEqual(self.store.missing(first), [])

        # The oldest makes way, although Frigate has not seen it.
        with patch.object(
            clips.shutil, "disk_usage", lambda _: SimpleNamespace(free=10**12)
        ):
            self.assertTrue(self.store.make_room(6))
        self.assertEqual(self.store.pending_clips(), [second])
        self.store.finish(first, None)  # it was just being played

        # The normal store can take over at any time.
        ClipStore(self.folder).finish(second, 5000)
        self.assertEqual(self.store.pending_clips(), [])
        self.assertEqual(
            [p.name for p in self.store.played.iterdir()], [second.filename]
        )
        self.assertEqual(self.history()[-1]["played_start"], 5000)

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

    def test_oldest_played_clips_make_room_and_waiting_ones_stay(self):
        clips = [Clip(900, 930), Clip(1000, 1030), Clip(1100, 1130)]
        for clip in clips:
            self.add(clip)
        self.store.finish(clips[0], 1.0)
        self.store.finish(clips[1], 2.0)
        # Each clip is 5 bytes.
        self.assertTrue(self.store.make_room(11))
        self.assertEqual(
            [path.name for path in self.store.played.iterdir()], [clips[1].filename]
        )
        self.assertFalse(self.store.make_room(5))
        self.assertEqual(self.store.pending_clips(), [clips[2]])

    def test_a_power_cut_while_writing_spoils_only_one_line(self):
        self.add(Clip(100, 130))
        self.store.finish(Clip(100, 130), 5000)
        with (self.folder / "playback.jsonl").open("ab") as history:
            history.write(b'{"clip": "150-1\xff\0\0')
        self.add(Clip(200, 230))
        self.store.finish(Clip(200, 230), 5100)
        self.store.delete_older_than((time.time() - 150) / 86400)
        self.assertEqual([entry["clip"] for entry in self.history()], ["200-230+0.mp4"])

    def test_a_spoiled_cursor_starts_from_now(self):
        for content in (b"", b"\0\0\0", b"\xff"):
            self.store._cursor_file.write_bytes(content)
            self.assertAlmostEqual(self.store.cursor, time.time(), delta=2)

    def test_a_nearly_full_drive_loses_the_oldest_played_clip(self):
        for start in (100, 200):
            self.add(Clip(start, start + 30))
            self.store.finish(Clip(start, start + 30), 5000)
        room = SimpleNamespace(free=clips.MIN_FREE_BYTES - 1)
        with patch.object(clips.shutil, "disk_usage", return_value=room):
            self.assertTrue(self.store.make_room(10**9))
        left = [path.name for path in self.store.played.iterdir()]
        self.assertEqual(left, ["200-230+0.mp4"])


if __name__ == "__main__":
    unittest.main()
