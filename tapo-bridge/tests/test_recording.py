"""Record from live video: one connection, many readers, no clip saved twice."""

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
from unittest.mock import Mock, patch

from tapo_bridge import live, traffic
from tapo_bridge import player as player_module
from tapo_bridge.camera import CameraBusyError, DownloadError
from tapo_bridge.clips import Clip, ClipStore
from tapo_bridge.collector import NO_CARD_POLL_MINUTES, Collector
from tapo_bridge.discovery import Status
from tapo_bridge.live import LiveRefusedError, LiveView
from tapo_bridge.motion import MotionBoard, motion_handler
from tapo_bridge.player import Player
from tapo_bridge.server import BridgeServer
from tapo_bridge.settings import Caretaker
from tapo_bridge.shared import SharedCamera
from tapo_bridge.stream import LiveStream
from tapo_bridge.video import describe
from tapo_bridge.watcher import Watcher

ASLEEP, AWAKE = Status(True, 80), Status(False, 80)
SECONDS = 4


def make_video(codec: str, seconds: int, kind: str = "mpegts") -> bytes:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / f"video.{'ts' if kind == 'mpegts' else kind}"
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-f", "lavfi"]
            + ["-i", f"testsrc=size=320x180:rate=10:duration={seconds}"]
            + ["-c:v", codec, "-g", "10", "-f", kind, str(path)],
            check=True,
            stderr=subprocess.DEVNULL,
        )
        return path.read_bytes()


def length(path: Path) -> float:
    return float(
        subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration"]
            + ["-of", "csv=p=0", str(path)],
            capture_output=True,
            check=True,
        ).stdout
    )


class FakeCamera:
    """Sends a video at the speed it was recorded, like a real one."""

    def __init__(self, video: bytes, seconds: int) -> None:
        self.battery = 80
        self.calls = 0
        self._parts = [video[i : i + 1880] for i in range(0, len(video), 1880)]
        self._pause = seconds / len(self._parts)
        self.error = None
        self.asked_small = []
        self.refuses_small = None

    def live(self, write, seconds, small=False) -> None:
        self.calls += 1
        self.asked_small.append(small)
        if small and self.refuses_small:
            raise self.refuses_small
        if self.error:
            raise self.error
        for part in self._parts:
            try:
                write(part)
            except OSError:
                return
            time.sleep(self._pause)


class RecordingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.video = make_video("libx264", SECONDS)

    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = ClipStore(Path(folder.name))
        self.camera = FakeCamera(self.video, SECONDS)
        self.failed = []
        # Little longer than the video, or it would seem to have broken off.
        self.view = LiveView(
            self.camera, 20, self.store, SECONDS + 1, on_failed=self.failed.append
        )
        patcher = patch.object(live, "RETRY_SECONDS", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def wait_until(self, done, seconds=10):
        deadline = time.monotonic() + seconds
        while not done() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(done())

    def test_recording_and_viewer_share_one_connection(self):
        self.assertIsNone(self.view.record())
        time.sleep(SECONDS / 2)
        seen = []
        self.view.watch(seen.append)
        self.wait_until(self.store.pending_clips)
        self.assertEqual(self.camera.calls, 1)
        saved = next(self.store.pending.iterdir())
        self.assertAlmostEqual(length(saved), SECONDS, delta=0.3)
        self.assertEqual(list(self.store.incoming.iterdir()), [])
        # The viewer starts at the newest full picture, not at the beginning.
        self.assertLess(len(b"".join(seen)), len(self.video) * 0.85)
        joined = self.store.incoming / "joined.ts"
        joined.write_bytes(b"".join(seen))
        picture = subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-i", str(joined)]
            + ["-frames:v", "1", "-f", "null", "-"],
            capture_output=True,
            check=True,
        )
        self.assertEqual(picture.stderr, b"")

    def record_with(self, quality, battery):
        self.camera.battery = battery
        self.view._quality = quality
        done = len(self.store.pending_clips())
        self.assertIsNone(self.view.record())
        self.wait_until(lambda: len(self.store.pending_clips()) > done)
        self.wait_until(lambda: self.view._stream is None)
        asked, self.camera.asked_small = self.camera.asked_small, []
        return asked

    def test_quality_follows_the_choice_and_the_battery(self):
        for quality, battery, small in (
            ("full", 25, False),
            ("auto", 51, False),
            ("auto", None, False),
            ("auto", 50, True),
            ("low", 90, True),
        ):
            with self.subTest(quality=quality, battery=battery):
                self.camera.battery = battery
                self.view._quality = quality
                self.assertEqual(self.view._wants_small(), small)
        self.assertEqual(self.record_with("low", 90), [True])
        last = self.view.last_recording
        self.assertEqual(
            (last["width"], last["height"], last["small"]), (320, 180, True)
        )
        self.assertGreater(last["mb_per_minute"], 0)

    def test_an_unreadable_video_has_no_description(self):
        broken = self.store.incoming / "broken.mp4"
        broken.write_bytes(b"not a video")
        self.assertIsNone(describe(broken))
        with patch("tapo_bridge.video.subprocess.run", side_effect=FileNotFoundError):
            self.assertIsNone(describe(broken))

    def test_a_refused_smaller_picture_is_recorded_in_full(self):
        self.camera.refuses_small = DownloadError("The camera sent no live video")
        self.assertEqual(self.record_with("low", 90), [True, False])
        self.assertFalse(self.view.last_recording["small"])
        self.assertIn("full quality", self.view.warnings()[0])
        self.assertEqual(self.failed, [])
        # The next one doesn't lose time by asking again, until a day later.
        self.assertFalse(self.view._wants_small())
        self.view._refused_at -= live.REFUSED_SECONDS
        self.assertTrue(self.view._wants_small())
        self.assertEqual(self.view.warnings(), [])

    def test_a_bad_connection_is_not_taken_for_a_refusal(self):
        self.camera.refuses_small = ConnectionError("broke off")
        self.assertEqual(self.record_with("low", 90), [True, False])
        self.assertEqual(self.view.warnings(), [])
        self.assertTrue(self.view._wants_small())

    def test_a_viewer_also_gets_full_quality_after_a_refusal(self):
        self.camera.refuses_small = DownloadError("refused")
        self.view._quality = "low"
        seen = []
        self.view.watch(seen.append)
        self.assertGreater(len(b"".join(seen)), len(self.video) * 0.9)

    def test_the_dashboard_can_join_without_waking_the_camera(self):
        with self.assertRaises(LiveRefusedError):
            self.view.watch_recording(lambda chunk: None)
        self.assertEqual(self.camera.calls, 0)
        self.view.record()
        seen = []
        self.view.watch_recording(seen.append)
        self.assertGreater(len(b"".join(seen)), len(self.video) * 0.9)
        self.assertEqual(self.view.seconds_left(), live.MAX_SECONDS)

    def test_recording_ends_after_its_time(self):
        self.view._record_seconds = 1
        self.view.record()
        self.wait_until(self.store.pending_clips)
        self.assertLess(length(next(self.store.pending.iterdir())), 2)

    def fail_with(self, *errors):
        """The first connections end like this, and later ones work."""
        left, send = list(errors), self.camera.live

        def answer(write, seconds, small=False):
            if left:
                error, parts = left.pop(0)
                self.camera.calls += 1
                for part in self.camera._parts[:parts]:
                    write(part)
                raise error
            send(write, seconds, small)

        self.camera.live = answer

    def test_tries_again_when_the_camera_does_not_answer_at_first(self):
        self.fail_with((OSError("no route"), 0))
        self.view.record()
        self.wait_until(self.store.pending_clips)
        self.assertEqual(self.camera.calls, 2)
        self.assertEqual(self.failed, [])

    def test_a_broken_connection_goes_on_in_a_second_clip(self):
        self.view._record_seconds = live.MIN_RESUME_SECONDS + 1
        half = len(self.camera._parts) // 2
        self.fail_with((ConnectionResetError("reset"), half))
        self.view.record()
        self.wait_until(lambda: self.view._stream is None)
        self.wait_until(lambda: len(list(self.store.pending.iterdir())))
        self.assertEqual(self.camera.calls, 2)
        self.assertEqual(self.failed, [])

    def test_says_when_a_recording_did_not_work_after_all(self):
        self.fail_with(*[(OSError("gone"), 0)] * live.MAX_TRIES)
        self.view.record()
        self.wait_until(lambda: self.failed)
        self.assertEqual(self.failed, ["The camera sent no live video"])
        self.assertEqual((self.view.problem, self.view.failures), ("gone", 1))
        self.assertEqual(self.store.pending_clips(), [])

    def test_a_wrong_password_is_not_tried_twice(self):
        self.camera.error = Exception("Invalid authentication data")
        self.view.record()
        self.wait_until(lambda: self.failed)
        self.assertEqual(self.camera.calls, 1)

    def test_a_busy_camera_is_named_as_the_reason(self):
        self.camera.error = CameraBusyError("The camera is in use")
        self.view.record()
        self.wait_until(lambda: self.failed)
        self.assertEqual(self.failed, ["The camera is in use"])

    def test_a_full_drive_is_the_reason_and_the_next_recording_works(self):
        with patch.object(live, "LiveStream", side_effect=OSError(28, "full")):
            self.assertIn("no room", self.view.record())
        self.assertIsNone(self.view.record())
        self.wait_until(self.store.pending_clips)

    def test_says_when_a_recording_could_not_be_saved(self):
        full = patch.object(
            live.shutil, "disk_usage", return_value=SimpleNamespace(free=0)
        )
        with full, patch.object(live, "save", return_value=False):
            self.view.record()
            self.wait_until(lambda: self.failed)
        self.assertEqual(self.failed, ["This computer's storage is full"])

    def test_the_board_forgets_numbers_from_before_the_clock_was_set_back(self):
        board = MotionBoard()
        with patch("tapo_bridge.motion.time.time", lambda: 2_000_000_000):
            board.post("barn", None)
        self.assertEqual(board.after(0, 0), [])
        board.post("barn", None)
        self.assertEqual(len(board.after(0, 0)), 1)

    def test_watching_alone_saves_nothing(self):
        def leave(chunk):
            raise BrokenPipeError

        self.view.watch(leave)
        self.wait_until(lambda: not list(self.store.incoming.iterdir()))
        self.assertEqual(self.store.pending_clips(), [])
        self.assertIsNone(self.view._stream)

    def test_animals_cannot_drain_the_battery(self):
        self.camera.error = OSError("asleep")
        self.view._record_seconds = 30
        lengths = []

        def record():
            problem = self.view.record()
            if problem is None:
                lengths.append(self.view._wanted)
                self.wait_until(lambda: self.view._stream is None)
            return problem

        # Shorter ones, but still one for every time it wakes up.
        for _ in range(10):
            self.assertIsNone(record())
        self.assertEqual(lengths, [30] * live.LONG_RECORDINGS + [15] * 7)
        self.camera.battery = live.LOW_BATTERY
        self.assertIn("battery is low", record())
        self.view._recordings[-1] -= live.LOW_BATTERY_GAP_SECONDS
        self.assertIsNone(record())
        self.camera.battery = 10
        self.assertIn("10%", self.view.record())

    def test_a_power_cut_does_not_lose_the_recording(self):
        leftover = self.store.incoming / "live-1700000000123456789.ts"
        leftover.write_bytes(self.video)
        half = self.store.incoming / "whole.mp4"
        half.write_bytes(b"cut short")
        LiveView(self.camera, 20, self.store)
        self.assertEqual(self.store.pending_clips()[0].start, 1700000000)
        self.assertFalse(leftover.exists())
        self.assertFalse(half.exists())

    def test_finds_full_pictures_in_both_video_types(self):
        for codec in ("libx264", "libx265"):
            with self.subTest(codec):
                video = make_video(codec, 2)
                stream = LiveStream(self.store.incoming / "test.ts")
                for i in range(0, len(video), 1000):  # not whole packets
                    stream.write(video[i : i + 1000])
                stream.close()
                self.assertGreater(stream._key_picture, len(video) // 4)
                self.assertEqual(b"".join(stream.read(from_start=True)), video)

    def test_frigate_sees_the_recording_while_it_is_made(self):
        for name, value in (("SETTLE_SECONDS", 1), ("GAP_SECONDS", 1)):
            patcher = patch.object(player_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        stopping = threading.Event()
        player = Player(
            *("barn", self.store, 320, 180, 10, stopping),
            threading.Semaphore(1),
            self.view,
        )
        player.start()
        self.addCleanup(player.join)
        self.addCleanup(stopping.set)
        viewer = player.watch()
        next(viewer)
        threading.Thread(target=lambda: list(viewer), daemon=True).start()
        started = time.time()
        self.view.record()
        history = self.store._history_file
        self.wait_until(history.exists, 15)
        entry = json.loads(history.read_text())
        self.assertLess(entry["played_start"] - started, 3.5)
        self.assertEqual(self.store.pending_clips(), [])
        self.assertEqual(len(list(self.store.played.iterdir())), 1)

    def test_motion_is_passed_on_at_once(self):
        board = MotionBoard()
        server = BridgeServer(("127.0.0.1", 0), {}, {}, {}, {}, {}, board)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/motion"
        handler = motion_handler("barn", lambda: "The battery is low", board)
        threading.Timer(0.3, handler).start()
        started = time.monotonic()
        with urllib.request.urlopen(f"{url}?after=0&wait=10") as answer:
            (notice,) = json.load(answer)
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(notice["reason"], "The battery is low")
        self.assertFalse(notice["recording"])
        with urllib.request.urlopen(f"{url}?after={notice['id']}&wait=0") as answer:
            self.assertEqual(json.load(answer), [])

    def test_movement_is_told_even_if_the_storage_fails(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        board, alert = MotionBoard(), Mock()
        motion_handler("barn", Mock(side_effect=OSError(5)), board, alert)()
        (notice,) = board.after(0, 0)
        self.assertFalse(notice["recording"])
        self.assertIn("storage", notice["reason"])
        alert.assert_called_once()


class CardTest(unittest.TestCase):
    """The card only fills in what live video missed."""

    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = ClipStore(Path(folder.name))
        self.asked = []

    def collect(self, clip: Clip) -> list[Clip]:
        video = make_video("libx264", clip.end - clip.start, "mp4")

        def download(wanted, folder):
            self.asked.append(wanted)
            path = folder / wanted.filename
            path.write_bytes(video)
            return path

        camera = SimpleNamespace(
            battery_percent=lambda: 80, clips_since=lambda cursor: [clip]
        )
        camera.download = download
        before = set(self.store.pending_clips())
        self.store.cursor = 0
        collector = Collector(
            *("barn", None, self.store, 10, 30, 20, 14, threading.Event())
        )
        collector._collect(camera)
        self.assertEqual(self.store.cursor, clip.start)
        return sorted(set(self.store.pending_clips()) - before)

    def have(self, *clips: Clip) -> None:
        for clip in clips:
            (self.store.pending / clip.filename).touch()

    def test_nothing_recorded_live(self):
        self.assertEqual(self.collect(Clip(100, 110)), [Clip(100, 110)])

    def test_only_the_first_seconds_are_missing(self):
        self.have(Clip(105, 135))
        self.assertEqual(self.collect(Clip(100, 130)), [Clip(100, 105)])
        self.assertEqual(self.asked, [Clip(100, 105)])

    def test_gaps_are_cut_out(self):
        self.have(Clip(105, 110), Clip(115, 120))
        found = self.collect(Clip(100, 126))
        self.assertEqual(found, [Clip(100, 105), Clip(110, 115), Clip(120, 126)])
        for piece in found:
            seconds = length(self.store.pending / piece.filename)
            self.assertAlmostEqual(seconds, piece.end - piece.start, delta=0.3)
        self.assertEqual(
            len(list(self.store.incoming.iterdir())), 0, "leftovers of the cutting"
        )

    def test_already_recorded(self):
        self.have(Clip(101, 131))
        self.assertEqual(self.collect(Clip(100, 130)), [])
        self.assertEqual(self.asked, [])

    def test_without_a_card_the_camera_is_left_alone(self):
        caretaker = Caretaker("barn", {})
        shared = SharedCamera(lambda: self.fail("woke the camera"), caretaker)
        self.assertTrue(shared.has_card())
        for state in ("missing", "offline"):
            caretaker.state = {"sd_card": state}
            self.assertEqual(shared.clips_since(0), [])
        collector = Collector(
            *("barn", None, self.store, 10, 30, 20, 14, threading.Event()),
            has_card=shared.has_card,
        )
        collector._last_check = 0
        self.assertEqual(collector.next_check(1), NO_CARD_POLL_MINUTES * 60)
        caretaker.state = {"sd_card": "normal"}
        self.assertEqual(collector.next_check(1), 600)


class TrafficTest(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.status, self.count = ASLEEP, 100
        self.asked, self.motions = 0, 0
        self.watcher = Watcher("barn", self.ask, self.motion, lambda: self.count)

    def ask(self):
        self.asked += 1
        self.count += 2  # its answer is traffic too
        return self.status

    def motion(self):
        self.motions += 1

    def test_a_quiet_camera_is_hardly_ever_asked(self):
        for now in range(120):
            self.watcher.look(now)
        self.assertLessEqual(self.asked, 5)
        self.count += 1
        self.status = AWAKE
        self.watcher.look(120)
        self.assertEqual(self.motions, 1)

    def test_new_motion_right_after_our_recording(self):
        self.watcher.look(0)
        self.status, self.count = AWAKE, 200
        self.watcher.look(1)
        self.assertEqual(self.motions, 1)
        # Still awake because of the recording, which ends at 40.
        self.watcher.look(41, last_used=40)
        self.status = ASLEEP
        self.watcher.look(43, last_used=40)
        self.status, self.count = AWAKE, 400
        self.watcher.look(45, last_used=40)
        self.assertEqual(self.motions, 2)

    def test_motion_that_goes_on_is_recorded_again(self):
        self.watcher.look(0)
        self.status, self.count = AWAKE, 200
        self.watcher.look(1)
        for now in range(41, 80):
            self.count += 50
            self.watcher.look(now, last_used=40)
        self.assertEqual(self.motions, 2)

    def test_a_camera_that_cannot_be_asked(self):
        self.status = None
        for now in range(10):
            self.watcher.look(now)
        self.assertEqual(self.motions, 0)
        for now in range(10, 30):
            self.count += 40
            self.watcher.look(now)
        self.assertEqual(self.motions, 1)

    def test_reads_the_wifi_card(self):
        listing = "".join(
            f"Station {address} (on wlan0)\n\tinactive time:\t10 ms\n"
            f"\trx packets:\t{count}\n\ttx packets:\t9\n"
            for address, count in (("aa:bb:cc:00:00:01", 41), ("aa:bb:cc:00:00:02", 7))
        )
        neighbors = Path(tempfile.mkstemp()[1])
        self.addCleanup(neighbors.unlink)
        neighbors.write_text(
            "IP address HW type Flags HW address Mask Device\n"
            "10.42.0.50 0x1 0x2 AA:BB:CC:00:00:02 * wlan0\n"
        )
        listener = traffic.WifiTraffic()
        listener._stations = lambda card: listing
        with patch.object(traffic, "NEIGHBORS", neighbors):
            self.assertEqual(listener.packets("10.42.0.50"), 7)
            self.assertIsNone(listener.packets("10.42.0.51"))


if __name__ == "__main__":
    unittest.main()
