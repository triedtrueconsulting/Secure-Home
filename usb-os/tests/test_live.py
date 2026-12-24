import json
import shutil
import subprocess
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from secure_home import live, overview

VIDEO = "ffmpeg -loglevel error -re -f lavfi -i testsrc=s=160x90:r=10 -t 20"
VIDEO += " -c:v libx264 -preset ultrafast -g 5 -f mpegts -"


class Bridge(BaseHTTPRequestHandler):
    left = None

    def do_GET(self):
        if self.path == "/live/busy.ts":
            self.send_error(503, explain="The battery is at 9%, live view is off")
            return
        if self.path == "/status":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"barn": {"battery": 40}}).encode())
            return
        self.send_response(200)
        self.end_headers()
        camera = subprocess.Popen(VIDEO.split(), stdout=subprocess.PIPE)
        try:
            while chunk := camera.stdout.read1(65536):
                self.wfile.write(chunk)
        except OSError:
            self.server.left.append(self.path)
        finally:
            camera.kill()
            camera.wait()
            camera.stdout.close()

    def log_message(self, *_):
        pass


class LiveTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Bridge)
        self.server.left = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        address = f"http://127.0.0.1:{self.server.server_port}"
        for module in (live, overview):
            patch = mock.patch.object(module, "BRIDGE", address)
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_bridges_reason_is_passed_on(self):
        proxy = live.LiveProxy()
        with self.assertRaises(live.LiveError):
            proxy.watch("busy", lambda chunk: None)
        self.assertEqual(proxy.problem, "The battery is at 9%, live view is off")

    def test_battery_comes_from_the_bridge(self):
        found = overview.camera_health()
        self.assertEqual(found["barn"]["battery"], 40)

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_a_second_view_ends_the_first(self):
        proxy = live.LiveProxy()
        real = subprocess.Popen
        # The tests may not run as a user who can switch to another one.
        plain = lambda command, user=None, **more: real(command, **more)
        patch = mock.patch.object(live.subprocess, "Popen", side_effect=plain)
        first, second = [], []

        def two_chunks(chunk):
            second.append(chunk)
            if len(second) == 2:
                raise BrokenPipeError

        with patch:
            thread = threading.Thread(target=proxy.watch, args=("a", first.append))
            thread.start()
            deadline = time.monotonic() + 10
            while not first and time.monotonic() < deadline:
                time.sleep(0.05)
            proxy.watch("b", two_chunks)
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertIn(b"ftyp", first[0])
        self.assertEqual(len(second), 2)
        while len(self.server.left) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(sorted(self.server.left), ["/live/a.ts", "/live/b.ts"])


if __name__ == "__main__":
    unittest.main()
