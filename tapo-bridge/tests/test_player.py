"""Play a clip through the real HTTP server and look at the video that comes out."""

import json
import logging
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tapo_bridge import player as player_module
from tapo_bridge.clips import Clip, ClipStore
from tapo_bridge.player import Player
from tapo_bridge.server import BridgeServer
from tapo_bridge.settings import Caretaker

WIDTH, HEIGHT, FPS = 320, 180, 10


class TestPlayer(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name, value in (("SETTLE_SECONDS", 1), ("GAP_SECONDS", 1)):
            patcher = patch.object(player_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.store = ClipStore(Path(folder.name))
        self.stopping = threading.Event()
        self.turns = threading.Semaphore(1)
        self.player = Player(
            "barn", self.store, WIDTH, HEIGHT, FPS, self.stopping, self.turns
        )
        self.server = BridgeServer(
            ("127.0.0.1", 0),
            {"barn": self.player},
            {"barn": SimpleNamespace(battery=71, failures=0)},
            {"barn": self.store},
            {"barn": Caretaker("barn", {})},
            {},
        )
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.player.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.stopping.set()
        self.player.join()
        self.server.shutdown()
        self.server.server_close()

    def add_clip(self, clip: Clip):
        path = self.store.incoming / clip.filename
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-f", "lavfi"]
            + ["-i", "color=red:size=640x360:rate=15:duration=2", str(path)],
            check=True,
        )
        self.store.add(path, clip)

    def brightness_and_red(self, seconds: int) -> list[tuple[int, int]]:
        """Watch the stream and return the average luma and red of each frame."""
        pixels = subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-i", f"{self.url}/barn.ts"]
            + ["-t", str(seconds), "-vf", "crop=iw:ih/2:0:0,scale=1:1"]
            + [
                "-fps_mode",
                "passthrough",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "pipe:1",
            ],
            capture_output=True,
            check=True,
        ).stdout
        return [(pixels[i + 1], pixels[i]) for i in range(0, len(pixels), 3)]

    def test_clip_plays_between_idle_pictures(self):
        self.add_clip(Clip(100, 102))
        frames = self.brightness_and_red(7)
        red = [i for i, (green, red) in enumerate(frames) if red > 150 and green < 60]
        # Two seconds of clip after one second of its first frame held still.
        self.assertAlmostEqual(len(red), 3 * FPS, delta=3)
        self.assertEqual(red, list(range(red[0], red[0] + len(red))))
        self.assertLess(red[-1], len(frames) - 1)
        self.assertEqual(self.store.pending_clips(), [])

    def test_clips_wait_until_someone_is_watching(self):
        self.add_clip(Clip(100, 102))
        time.sleep(3)
        self.assertEqual(self.store.pending_clips(), [Clip(100, 102)])

    def test_clip_waits_while_another_camera_plays(self):
        self.add_clip(Clip(100, 102))
        with self.turns:
            frames = self.brightness_and_red(4)
        self.assertFalse(any(red > 150 for _, red in frames))
        self.assertEqual(self.store.pending_clips(), [Clip(100, 102)])
        self.brightness_and_red(6)
        self.assertEqual(self.store.pending_clips(), [])
        self.assertTrue(self.turns.acquire(blocking=False))

    def test_unreadable_clip_does_not_block_the_queue(self):
        bad = self.store.incoming / "bad"
        bad.write_bytes(b"not a video")
        self.store.add(bad, Clip(50, 60))
        self.add_clip(Clip(100, 102))
        frames = self.brightness_and_red(9)
        self.assertTrue(any(red > 150 for _, red in frames))
        self.assertEqual(self.store.pending_clips(), [])

    def test_status_page(self):
        with urllib.request.urlopen(f"{self.url}/status") as response:
            self.assertEqual(
                json.load(response),
                {
                    "barn": {
                        "battery": 71,
                        "clips_waiting": 0,
                        "failed_checks_in_a_row": 0,
                        "warnings": [],
                        "camera": {},
                        "camera_checked_minutes_ago": None,
                        "transfers": None,
                    }
                },
            )


if __name__ == "__main__":
    unittest.main()
