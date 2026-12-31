"""Run pytapo's real downloader against a stand-in for the camera connection."""

import asyncio
import contextlib
import json
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pytapo.media_stream.session import HttpMediaSession
from pytapo.transport.pytapo.pytapo import pyTapo

from tapo_bridge import camera
from tapo_bridge.camera import (
    CameraBusyError,
    OldLoginError,
    TapoCamera,
    find_value,
)
from tapo_bridge.clips import Clip


def reply(mimetype, body):
    return SimpleNamespace(
        mimetype=mimetype, plaintext=body, audioPayload=b"", audioPayloadType=None
    )


class FakeSession:
    def __init__(self, replies):
        self.replies = replies

    def set_window_size(self, size):
        pass

    async def __aenter__(self):
        self._sessions, self._sequence_numbers = {}, {}
        self._response_handler_task = asyncio.create_task(asyncio.sleep(60))
        return self

    async def __aexit__(self, *_):
        self._response_handler_task.cancel()
        pass

    async def transceive(self, payload):
        for item in self.replies:
            yield item


class FakeTapo:
    playerID = "player"

    def __init__(self, host, user, password, cloudPassword):
        self.login = (host, user, password, cloudPassword)
        self.logger = SimpleNamespace(debugLog=lambda message: None)
        self.host = host
        self.recordings = {}
        self.clock_error = 0
        self.replies = []

    def getUserID(self):
        return 1

    def getTimeCorrection(self):
        return self.clock_error

    def getAudioConfig(self):
        return {}

    def getBasicInfo(self):
        return {"device_info": {"basic_info": {"battery_percent": 71}}}

    def getRecordings(self, date):
        return self.recordings.get(date, [])

    def getMediaSession(self, stream_type):
        return FakeSession(self.replies)


def make_video(codec: str) -> bytes:
    return subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi"]
        + ["-i", "testsrc=size=640x360:rate=10:duration=4", "-c:v", codec]
        + ["-f", "mpegts", "pipe:1"],
        capture_output=True,
        check=True,
    ).stdout


class TestKnock(unittest.TestCase):
    def listen(self, answer):
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def serve():
            with contextlib.suppress(OSError):
                while True:
                    answer(server.accept()[0])

        threading.Thread(target=serve, daemon=True).start()
        port = patch.object(camera, "CONTROL_PORT", server.getsockname()[1])
        wait = patch.object(camera, "KNOCK_SECONDS", 0.2)
        for one in (port, wait):
            one.start()
            self.addCleanup(one.stop)

    def test_any_answer_will_do(self):
        def refuse(connection):
            connection.recv(1000)
            connection.sendall(b"\x15\x03\x01\x00\x02\x02\x28")  # handshake failure
            connection.close()

        self.listen(refuse)
        camera.knock("127.0.0.1", tries=1)

    def test_a_connection_without_an_answer_is_not_a_camera(self):
        held = []
        self.listen(held.append)
        with self.assertRaises(OSError):
            camera.knock("127.0.0.1", tries=2)
        self.assertEqual(len(held), 2)
        for one in held:
            one.close()

    def test_taken_and_dropped_is_not_a_camera(self):
        """What it looks like when the Windows app can't reach the address."""

        def drop(connection):
            connection.recv(1000)
            connection.close()

        self.listen(drop)
        with patch("time.sleep"), self.assertRaises(OSError):
            camera.knock("127.0.0.1", tries=2)


class TestTapoCamera(unittest.TestCase):
    def setUp(self):
        with patch("tapo_bridge.camera.Tapo", FakeTapo):
            self.camera = TapoCamera("10.0.0.2", "secret")
        self.tapo = self.camera._tapo

    def test_logs_in_the_way_battery_models_need(self):
        self.assertEqual(self.tapo.login, ("10.0.0.2", "admin", "secret", "secret"))

    def test_battery_level(self):
        self.assertEqual(self.camera.battery_percent(), 71)
        self.assertIsNone(find_value({"a": [{"b": 1}]}, "battery_percent"))

    def test_lists_only_new_and_finished_recordings(self):
        now = int(time.time())
        today = datetime.now().strftime("%Y%m%d")
        spans = [(now - 200, now - 170), (now - 400, now - 370), (now - 40, now - 10)]
        self.tapo.recordings[today] = [
            {f"search_video_results_{i}": {"startTime": start, "endTime": end}}
            for i, (start, end) in enumerate(spans)
        ]
        self.assertEqual(self.camera.clips_since(now - 300), [Clip(*spans[0])])

    def test_wrong_camera_clock_is_corrected(self):
        now = int(time.time())
        self.tapo.clock_error = 400 * 86400
        start = now - 200 - self.tapo.clock_error
        day = datetime.fromtimestamp(start).strftime("%Y%m%d")
        self.tapo.recordings[day] = [{"x": {"startTime": start, "endTime": start + 30}}]
        with self.assertLogs("tapo_bridge.camera", "WARNING"):
            clips = self.camera.clips_since(now - 3600)
        self.assertEqual(clips, [Clip(now - 200, now - 170)])
        self.assertEqual(clips[0].clock_error, self.tapo.clock_error)

        with patch("tapo_bridge.camera.Downloader") as downloader:
            downloader.side_effect = StopIteration
            with self.assertRaises(RuntimeError):
                self.camera.download(clips[0], Path("/tmp"))
        self.assertEqual(downloader.call_args.args[1:3], (start, start + 30))

    def test_a_clock_that_wobbles_does_not_repeat_a_clip(self):
        now = int(time.time())
        today = datetime.now().strftime("%Y%m%d")
        self.tapo.recordings[today] = [
            {"x": {"startTime": now - 200, "endTime": now - 170}}
        ]
        clip = self.camera.clips_since(now - 1000)[0]
        self.tapo.clock_error = 2
        self.assertEqual(self.camera.clips_since(clip.start), [])

    def test_quiet_days_are_searched_only_once(self):
        searched = []
        self.tapo.getRecordings = lambda date: searched.append(date) or []
        cursor = int(time.time()) - 10 * 86400
        self.camera.clips_since(cursor)
        self.assertGreaterEqual(len(searched), 10)
        searched.clear()
        self.camera.clips_since(cursor)
        self.assertEqual(len(searched), 2)

    def test_downloads_both_video_formats(self):
        finished = {
            "type": "notification",
            "params": {"event_type": "stream_status", "status": "finished"},
        }
        for codec, expected in (("libx264", "h264"), ("libx265", "hevc")):
            with self.subTest(codec), tempfile.TemporaryDirectory() as folder:
                video = make_video(codec)
                self.tapo.replies = [
                    reply("video/mp2t", video[i : i + 1880])
                    for i in range(0, len(video), 1880)
                ] + [reply("application/json", json.dumps(finished).encode())]
                path = self.camera.download(Clip(1000, 1004), Path(folder))
                probe = subprocess.run(
                    ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name"]
                    + ["-of", "csv=p=0", str(path)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(probe.stdout.strip().strip(","), expected)

    def test_asks_for_the_large_or_the_small_picture(self):
        asked = []

        class Session(FakeSession):
            async def transceive(self, payload):
                asked.append(json.loads(payload)["params"]["preview"]["resolutions"])
                yield reply("video/mp2t", b"video")

        self.camera._tapo.getMediaSession = lambda stream_type: Session([])
        self.camera.live(lambda chunk: None, 5)
        self.camera.live(lambda chunk: None, 5, small=True)
        self.assertEqual(asked, [["HD"], ["VGA"]])

    def test_live_video_does_not_use_the_sound_reader_of_pytapo(self):
        # It raises "TODO IMPLEMENT" on some streams, which ended the recording.
        session = FakeSession([reply("video/mp2t", b"video")])
        self.camera._tapo.getMediaSession = lambda stream_type: session
        self.camera.live(lambda chunk: None, 5)
        self.assertIsNone(session._find_audio(None, b""))
        self.assertTrue(hasattr(HttpMediaSession, "_find_audio"))

    def test_never_sends_the_password_with_the_old_login(self):
        """Another device at the camera's address could ask for that login."""
        sent = []

        def answer(_transport, _method, _url, **options):
            sent.append(options["data"])
            return SimpleNamespace(status_code=200, json=lambda: {"error_code": -40401})

        transport = pyTapo("127.0.0.1", 443, "admin", "secret", asyncHandler=None)
        transport.debugLog = lambda _message: None
        with patch.object(pyTapo, "_request", answer):
            for _ in range(2):
                with self.assertRaises(OldLoginError):
                    transport._refreshStok()
        self.assertEqual(len(sent), 2)
        self.assertNotIn(transport.hashedPassword, "".join(sent))

    def test_busy_camera(self):
        busy = {"type": "response", "params": {"error_code": -52405}}
        self.tapo.replies = [reply("application/json", json.dumps(busy).encode())]
        with (
            tempfile.TemporaryDirectory() as folder,
            self.assertRaises(CameraBusyError),
        ):
            self.camera.download(Clip(1000, 1004), Path(folder))


if __name__ == "__main__":
    unittest.main()
