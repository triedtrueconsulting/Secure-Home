import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from secure_home import cameras, silent, sounds


class FakeBridge(BaseHTTPRequestHandler):
    asked: list[tuple[str, str, bytes]] = []
    problem: tuple[int, str] | None = None

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.asked.append((self.command, self.path, body))
        if self.problem:
            self.send_error(self.problem[0], explain=self.problem[1])
            return
        self.send_response(200)
        self.end_headers()

    do_DELETE = do_POST

    def log_message(self, *_):
        pass


class SoundsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        FakeBridge.asked, FakeBridge.problem = [], None
        bridge = ThreadingHTTPServer(("127.0.0.1", 0), FakeBridge)
        threading.Thread(target=bridge.serve_forever, daemon=True).start()
        self.addCleanup(bridge.server_close)
        self.addCleanup(bridge.shutdown)
        self.command = ["true"]
        self.started = []
        for patch in (
            mock.patch.object(silent, "PATH", Path(folder.name) / "silent.json"),
            mock.patch.object(
                sounds, "BRIDGE", f"http://127.0.0.1:{bridge.server_port}"
            ),
            mock.patch.object(
                cameras, "list_cameras", lambda: {"north_gate": "10.0.0.2"}
            ),
            mock.patch.object(sounds, "speaker", sounds.ThisSpeaker()),
            mock.patch.object(sounds.ThisSpeaker, "_start", staticmethod(self.start)),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def start(self, path):
        self.started.append(path.name)
        return subprocess.Popen(self.command, stderr=subprocess.PIPE, text=True)

    def play(self, sound="siren", place=sounds.HERE):
        sounds.play({"sound": sound, "place": place})

    def test_every_button_has_a_sound(self):
        files = {path.stem for path in sounds.FOLDER.glob("*.ogg")}
        self.assertEqual(files, sounds.NAMES)

    def test_offers_this_computer_and_the_cameras(self):
        self.assertEqual(
            sounds.view()["places"],
            [
                {"id": "Here", "name": "This computer"},
                {"id": "north_gate", "name": "North gate"},
            ],
        )

    def test_plays_here(self):
        self.play("boing")
        self.assertEqual(self.started, ["boing.ogg"])
        self.assertEqual(FakeBridge.asked, [])

    def test_says_when_the_speaker_does_not_work(self):
        self.command = ["false"]
        with (
            self.assertLogs("secure_home.sounds", "WARNING"),
            self.assertRaisesRegex(sounds.SoundError, "speaker"),
        ):
            self.play()

    def test_a_newer_sound_or_stop_ends_the_first(self):
        self.command = ["sleep", "20"]
        for end in (self.play_short, lambda: sounds.stop({})):
            thread = threading.Thread(target=self.play)
            count = len(self.started)
            thread.start()
            while len(self.started) == count or not sounds.speaker._playing:
                time.sleep(0.01)
            end()
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.command = ["sleep", "20"]

    def play_short(self):
        self.command = ["true"]
        self.play()

    def test_sends_the_file_to_a_camera(self):
        self.play("siren", "north_gate")
        sound = (sounds.FOLDER / "siren.ogg").read_bytes()
        self.assertEqual(FakeBridge.asked, [("POST", "/speak/north_gate", sound)])
        self.assertEqual(self.started, [])

    def test_passes_on_why_a_camera_cannot(self):
        FakeBridge.problem = (503, "The battery is at 12%, too low to play sounds")
        with self.assertRaisesRegex(sounds.SoundError, "^The battery is at 12%"):
            self.play("siren", "north_gate")
        FakeBridge.problem = (404, "Nothing")
        with self.assertRaisesRegex(sounds.SoundError, "can't play sounds"):
            self.play("siren", "north_gate")

    def test_stop_reaches_the_cameras(self):
        sounds.stop({})
        self.assertEqual(FakeBridge.asked, [("DELETE", "/speak/north_gate", b"")])

    def test_silent_mode_plays_nothing(self):
        silent.set(True)
        for place in (sounds.HERE, "north_gate"):
            with self.assertRaisesRegex(sounds.SoundError, "Silent mode"):
                self.play("siren", place)
        self.assertEqual((self.started, FakeBridge.asked), ([], []))

    def test_refuses_what_is_not_on_the_list(self):
        for sound, place in (
            ("../../etc/passwd", sounds.HERE),
            ("siren", "elsewhere"),
            (None, None),
            ([], "north_gate"),
        ):
            with self.assertRaises(ValueError):
                self.play(sound, place)
        self.assertEqual((self.started, FakeBridge.asked), ([], []))
