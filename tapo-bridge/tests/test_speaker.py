import json
import logging
import math
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pytapo.media_stream import talk

from tapo_bridge import camera as camera_module
from tapo_bridge.camera import CameraBusyError, TapoCamera
from tapo_bridge.clips import ClipStore
from tapo_bridge.live import LiveView
from tapo_bridge.server import BridgeServer
from tapo_bridge.settings import Caretaker
from tapo_bridge.shared import SharedCamera
from tapo_bridge.speaker import Speaker, SpeakerRefusedError

from .test_camera import FakeTapo, reply


class SpeakerSession:
    """The camera's side of pytapo's real speaker code."""

    def __init__(self, error=0):
        self.error = error
        self.sent = bytearray()
        self.closed = False

    async def start(self):
        pass

    async def close(self):
        self.closed = True

    async def transceive(self, question, no_data_timeout=None):
        assert json.loads(question)["params"]["talk"]
        yield SimpleNamespace(
            mimetype="application/json",
            json_data={"type": "response", "params": {"error_code": self.error}},
            session=5,
        )

    async def send_audio(self, data, session):
        self.sent += data


def beep(seconds):
    """An Ogg file, as the control center sends."""
    samples = (
        int(20000 * math.sin(2 * math.pi * 880 * n / 8000))
        for n in range(int(8000 * seconds))
    )
    return subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "s16le", "-ar", "8000", "-ac", "1"]
        + ["-i", "-", "-c:a", "libvorbis", "-f", "ogg", "-"],
        input=b"".join(struct.pack("<h", sample) for sample in samples),
        capture_output=True,
        check=True,
    ).stdout


class TestSpeaker(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        for target, value in (
            (camera_module, {"SPEAKER_WARM_UP_SECONDS": 0.2}),
            (talk, {"_PLAYBACK_DRAIN_SECONDS": 0}),
        ):
            patcher = patch.multiple(target, **value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sessions = []
        self.refusal = 0
        self.logins = 0
        self.shared = SharedCamera(self.connect, Caretaker("barn", {}))
        self.speaker = Speaker(self.shared, 20)

    def connect(self):
        self.logins += 1
        with patch("tapo_bridge.camera.Tapo", FakeTapo):
            camera = TapoCamera("10.0.0.2", "secret")
        camera._tapo.replies = []
        camera._tapo.close = lambda: None
        camera._tapo.getMediaSession = self.session
        return camera

    def session(self, _kind):
        self.sessions.append(SpeakerSession(self.refusal))
        return self.sessions[-1]

    def in_background(self, action, *arguments):
        thread = threading.Thread(target=action, args=arguments)
        thread.start()
        self.addCleanup(thread.join, 10)
        return thread

    def until(self, done):
        end = time.monotonic() + 10
        while not done():
            self.assertLess(time.monotonic(), end, "waited too long")
            time.sleep(0.01)

    def test_sends_the_whole_sound(self):
        self.speaker.play(beep(0.5))
        session = self.sessions[0]
        # 0.2 s of silence and 0.5 s of sound at 8000 bytes a second, plus wrapping
        self.assertGreater(len(session.sent), 5600)
        self.assertLess(len(session.sent), 8000)
        self.assertTrue(session.closed)
        self.assertAlmostEqual(self.shared.last_viewed(), time.monotonic(), delta=1)

    def test_a_long_sound_does_not_keep_the_camera_from_recording(self):
        playing = self.in_background(self.speaker.play, beep(3))
        self.until(lambda: self.sessions and self.sessions[0].sent)
        started = time.monotonic()
        self.assertTrue(self.shared._lock.acquire(timeout=1))
        self.shared._lock.release()
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertTrue(playing.is_alive())
        self.speaker.stop()

    def test_plays_while_the_camera_records(self):
        self.shared.battery_percent = lambda: 71
        with tempfile.TemporaryDirectory() as folder:
            view = LiveView(self.shared, 20, ClipStore(Path(folder)))
            self.shared._awake()._tapo.getMediaSession = self.session

            async def film(write):
                write(reply("video/mp2t", b"v").plaintext)
                while not (self.sessions and self.sessions[0].closed):
                    await camera_module.asyncio.sleep(0.01)
                write(b"after")

            seen = []
            self.shared._camera.live = lambda write, *_: camera_module.asyncio.run(
                film(write)
            )
            watching = self.in_background(view.watch, seen.append)
            self.until(lambda: seen)
            self.speaker.play(beep(0.3))
            watching.join(5)
        self.assertEqual(b"".join(seen), b"vafter")
        self.assertEqual(self.logins, 1)

    def test_stop_and_a_newer_sound_cut_it_short(self):
        for cut in (self.speaker.stop, lambda: self.speaker.play(beep(0.1))):
            started = time.monotonic()
            before = len(self.sessions)
            playing = self.in_background(self.speaker.play, beep(8))
            self.until(lambda: len(self.sessions) > before and self.sessions[-1].sent)
            cut()
            playing.join(5)
            self.assertFalse(playing.is_alive())
            self.assertLess(time.monotonic() - started, 5)
            self.assertTrue(all(session.closed for session in self.sessions))

    def test_saves_a_low_battery(self):
        self.shared.battery = 12
        with self.assertRaisesRegex(SpeakerRefusedError, "12%"):
            self.speaker.play(beep(0.1))
        self.assertEqual(self.logins, 0)

    def test_logs_in_again_after_the_camera_refused(self):
        self.refusal = -1
        with self.assertRaises(RuntimeError):
            self.speaker.play(beep(0.1))
        self.refusal = 0
        self.speaker.play(beep(0.1))
        self.assertEqual(self.logins, 2)

    def test_gives_up_when_the_camera_stays_busy(self):
        self.shared._lock.acquire()
        self.addCleanup(self.shared._lock.release)
        with (
            patch("tapo_bridge.shared.SPEAK_WAIT_SECONDS", 0.2),
            self.assertRaises(CameraBusyError),
        ):
            self.speaker.play(beep(0.1))


class TestServer(unittest.TestCase):
    def setUp(self):
        self.played = []
        self.problem = None
        self.stopped = 0
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.server = BridgeServer(
            ("127.0.0.1", 0), {}, {}, {}, {}, {}, speakers={"gate": self}
        )
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def play(self, sound):
        if self.problem:
            raise self.problem
        self.played.append(sound)

    def stop(self):
        self.stopped += 1

    def ask(self, path, body=None, kind="audio/ogg", method="POST"):
        address = f"http://127.0.0.1:{self.server.server_port}{path}"
        headers = {"Content-Type": kind}
        request = urllib.request.Request(address, body, headers, method=method)
        try:
            with urllib.request.urlopen(request) as answer:
                return answer.status, answer.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()

    def test_plays_and_stops(self):
        self.assertEqual(self.ask("/speak/gate", b"sound")[0], 200)
        self.assertEqual(self.played, [b"sound"])
        self.assertEqual(self.ask("/speak/gate", method="DELETE")[0], 200)
        self.assertEqual(self.stopped, 1)

    def test_says_why_not(self):
        self.problem = SpeakerRefusedError("The battery is at 12%")
        status, page = self.ask("/speak/gate", b"sound")
        self.assertEqual(status, 503)
        self.assertIn("The battery is at 12%", page)
        self.problem = RuntimeError("secret")
        status, page = self.ask("/speak/gate", b"sound")
        self.assertEqual(status, 502)
        self.assertNotIn("secret", page)

    def test_refuses_anything_else(self):
        self.assertEqual(self.ask("/speak/barn", b"sound")[0], 404)
        self.assertEqual(self.ask("/gate", b"sound")[0], 404)
        self.assertEqual(self.ask("/speak/gate", b"sound", "text/plain")[0], 415)
        self.assertEqual(self.ask("/speak/gate", b"")[0], 413)
        self.assertEqual(self.played, [])

    def test_only_this_computer_makes_noise(self):
        handler = self.server.RequestHandlerClass
        with (
            patch.object(handler, "client_address", ("192.168.1.9", 5), create=True),
            patch.object(handler, "setup", lambda self: _setup_as_other(self, handler)),
        ):
            self.assertEqual(self.ask("/speak/gate", b"sound")[0], 403)
        self.assertEqual(self.played, [])


def _setup_as_other(self, handler):
    self.client_address = ("192.168.1.9", 5)
    super(handler, self).setup()


if __name__ == "__main__":
    unittest.main()
