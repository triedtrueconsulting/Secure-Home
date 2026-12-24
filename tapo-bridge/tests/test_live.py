import asyncio
import json
import logging
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tapo_bridge import live
from tapo_bridge.camera import CameraBusyError, TapoCamera
from tapo_bridge.clips import ClipStore
from tapo_bridge.collector import Collector
from tapo_bridge.live import LiveRefusedError, LiveView
from tapo_bridge.server import BridgeServer
from tapo_bridge.settings import Caretaker
from tapo_bridge.shared import SharedCamera

from .test_camera import FakeTapo, reply

VIDEO = b"\x47" + b"v" * 187


class TestLive(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.logins = 0
        self.tapo = None
        self.replies = [reply("video/mp2t", VIDEO)] * 5
        self.shared = SharedCamera(self.connect, Caretaker("barn", {}))
        self.view = LiveView(self.shared, min_battery=20)

    def connect(self):
        self.logins += 1
        with patch("tapo_bridge.camera.Tapo", FakeTapo):
            camera = TapoCamera("10.0.0.2", "secret")
        self.tapo = camera._tapo
        self.tapo.replies = self.replies
        self.tapo.close = lambda: None
        self.tapo.executeFunction = lambda method, params: []
        return camera

    def test_collector_and_live_view_share_one_login(self):
        received = []
        self.assertEqual(self.shared.battery_percent(), 71)
        self.view.watch(received.append)
        self.shared.clips_since(0)
        self.assertEqual(b"".join(received), VIDEO * 5)
        self.assertEqual(self.logins, 1)

    def test_starts_over_after_an_error(self):
        self.shared.battery_percent()
        self.shared.fresh()
        self.shared.battery_percent()
        self.assertEqual(self.logins, 2)

    def test_a_clip_check_ending_does_not_cut_off_the_viewer(self):
        closed = []
        chunks = []

        def write(chunk):
            if not chunks:
                self.tapo.close = lambda: closed.append(len(chunks))
                threading.Thread(target=self.shared.close).start()
            chunks.append(chunk)

        self.view.watch(write)
        self.assertEqual(len(chunks), 5)
        self.assertEqual(closed[0], 5)

    def test_live_view_is_not_taken_for_motion(self):
        during = []
        self.assertFalse(self.shared.viewed_within(20))
        self.view.watch(lambda chunk: during.append(self.shared.viewed_within(20)))
        self.assertTrue(all(during))
        self.assertTrue(self.shared.viewed_within(20))
        self.assertFalse(self.shared.viewed_within(0))

        collector = Collector(
            *("barn", self.shared.fresh, None, 10, 30, 20, 14, threading.Event()),
            viewed_within=self.shared.viewed_within,
        )
        now = live.time.monotonic()
        collector._last_check = now - 600
        self.assertTrue(collector._woken_by_us(now))
        self.shared._viewed_at = now - 60
        self.assertFalse(collector._woken_by_us(now))

    def test_viewer_leaving_keeps_the_login(self):
        def leave(chunk):
            raise BrokenPipeError

        self.view.watch(leave)
        self.view.watch(lambda chunk: None)
        self.assertEqual(self.logins, 1)

    def test_time_limit_ends_the_view(self):
        async def endless(payload):
            while True:
                yield reply("video/mp2t", VIDEO)
                await asyncio.sleep(0.01)

        self.shared.battery_percent()
        session = self.tapo.getMediaSession(None)
        session.transceive = endless
        self.tapo.getMediaSession = lambda stream_type: session
        with patch.object(live, "MAX_SECONDS", 1):
            self.view.watch(lambda chunk: None)
        self.assertAlmostEqual(self.view._sessions[0][1], 1, delta=0.5)

    def test_hourly_budget(self):
        self.view._sessions.append((live.time.monotonic(), live.HOURLY_SECONDS - 30))
        self.assertAlmostEqual(self.view.seconds_left(), 30)
        self.view._sessions.append((live.time.monotonic(), 30))
        with self.assertRaises(LiveRefusedError):
            self.view.watch(lambda chunk: None)
        self.assertEqual(self.logins, 0)

    def test_low_battery_does_not_wake_the_camera(self):
        self.shared.battery = 10
        with self.assertRaises(LiveRefusedError):
            self.view.watch(lambda chunk: None)
        self.assertEqual(self.logins, 0)

    def test_waits_only_briefly_for_a_download(self):
        with (
            patch("tapo_bridge.shared.LIVE_WAIT_SECONDS", 0.1),
            self.shared._lock,
            self.assertRaises(CameraBusyError),
        ):
            self.view.watch(lambda chunk: None)

    def test_a_settings_failure_does_not_stop_the_clip_check(self):
        self.shared._caretaker.check = lambda camera: 1 / 0
        self.assertEqual(self.shared.battery_percent(), 71)

    def test_over_http(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        server = BridgeServer(
            ("127.0.0.1", 0),
            {},
            {"barn": SimpleNamespace(battery=71, failures=0)},
            {"barn": ClipStore(Path(folder.name))},
            {"barn": self.shared._caretaker},
            {"barn": self.view},
        )
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"

        with urllib.request.urlopen(f"{url}/live/barn.ts") as answer:
            self.assertEqual(answer.read(), VIDEO * 5)
        self.shared.battery_percent()
        with urllib.request.urlopen(f"{url}/status") as answer:
            status = json.load(answer)["barn"]
        self.assertIn("sd_card", status["camera"])
        self.assertEqual(status["camera_checked_minutes_ago"], 0)

        for replies, code in (
            ([], 502),
            (
                [
                    reply(
                        "application/json",
                        json.dumps({"params": {"error_code": -52405}}).encode(),
                    )
                ],
                503,
            ),
        ):
            self.replies = replies
            self.shared.fresh()
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(f"{url}/live/barn.ts")
            self.assertEqual(caught.exception.code, code)
            caught.exception.close()


if __name__ == "__main__":
    unittest.main()
