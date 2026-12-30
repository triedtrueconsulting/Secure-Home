"""Plates and faces read by Frigate on a TrueNAS, with a stand-in for Frigate."""

import json
import ssl
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from secure_home import cameras, control, files, phones, reader
from secure_home import incidents_sources as sources
from secure_home import incidents_store as stores


class FakeFrigate(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        login = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        good = login == {"user": "laptop", "password": "right"}
        self.send_response(200 if good else 401)
        self.send_header("Set-Cookie", "frigate_token=yes; Path=/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        signed_in = self.headers.get("Cookie") == "frigate_token=yes"
        self.send_response(200 if signed_in else 401)
        self.end_headers()
        self.wfile.write(b"picture" if signed_in else b"")

    def log_message(self, *_: object) -> None:
        pass


class ReaderTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.commands: list[list[str]] = []
        with mock.patch.object(phones, "FOLDER", base):
            self.certificate = phones.make_certificate()
        pattern = Path(__file__).parents[1] / "rootfs/usr/lib/secure-home/screen.conf"
        for target, name, value in (
            (files, "SETTINGS", base / "settings.json"),
            (files, "WINDOWS", base / "windows.json"),
            (files, "TAPO_CONFIG", base / "tapo.yml"),
            (files.shutil, "chown", mock.Mock()),
            (reader, "PROXY", base / "screen.conf"),
            (reader, "PROXY_PATTERN", pattern),
            (reader, "_frigate", sources.Frigate()),
            (sources, "LOGIN", base / "login.json"),
            (stores, "FOLDER", base),
            (
                reader.subprocess,
                "run",
                lambda command, **_: self.commands.append(command),
            ),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        files.save_settings({})
        files.TAPO_CONFIG.write_text("cameras: {barn: {host: 10.0.0.2}}\n")

    def serve(self, handler: type, encrypted: bool = False) -> int:
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        if encrypted:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(
                self.certificate, self.certificate.with_suffix(".key")
            )
            server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def connect(self, port: int, password: str = "right") -> None:
        where = f" 127.0.0.1:{port} "
        reader.connect({"host": where, "user": "laptop", "password": password})

    def test_connecting_and_stopping(self) -> None:
        port = self.serve(FakeFrigate, encrypted=True)
        self.assertEqual(cameras.collector(), "secure-home-clips")
        self.connect(port)
        self.assertEqual(files.way_to_run(files.load_settings()), "helped")
        self.assertEqual(files.load_settings()["mode"], "lite")
        self.assertEqual(cameras.collector(), "secure-home-bridge")
        self.assertIn(f"https://127.0.0.1:{port};", reader.PROXY.read_text())
        self.assertEqual(reader.view()["server"], f"127.0.0.1:{port}")
        self.assertEqual(len(self.commands), 1)
        self.assertNotIn("right", reader.PROXY.read_text())

        self.assertIn("show_at_once: true", files.TAPO_CONFIG.read_text())

        reader.disconnect({})
        self.assertNotIn("show_at_once", files.TAPO_CONFIG.read_text())
        self.assertEqual(files.way_to_run(files.load_settings()), "lite")
        self.assertFalse(sources.LOGIN.exists())
        self.assertIsNone(reader.view()["server"])

    def test_a_wrong_answer_changes_nothing(self) -> None:
        port = self.serve(FakeFrigate, encrypted=True)
        with self.assertRaisesRegex(ValueError, "did not accept"):
            self.connect(port, "wrong")
        with self.assertRaisesRegex(ValueError, "No answer"):
            self.connect(1)
        for host in ("a b", "x;y", "http://x", ""):
            with self.assertRaisesRegex(ValueError, "address"):
                reader.connect({"host": host, "user": "a", "password": "b"})
        self.assertEqual(files.way_to_run(files.load_settings()), "lite")
        self.assertEqual(self.commands, [])

    def test_only_in_lite_mode(self) -> None:
        files.save_settings({"mode": "screen", "server": "nas"})
        self.assertEqual(files.way_to_run(files.load_settings()), "screen")
        with self.assertRaisesRegex(ValueError, "Lite"):
            self.connect(1)

    def test_pictures_come_through_the_control_center(self) -> None:
        frigate = f"http://127.0.0.1:{self.serve(FakeFrigate)}"
        sources.LOGIN.write_text('{"user": "laptop", "password": "right"}')
        page = self.serve(control.Handler)
        address = f"http://127.0.0.1:{page}/frigate/api/"
        with (
            mock.patch.object(sources, "FRIGATE", frigate),
            mock.patch.object(control, "ADDRESS", ("127.0.0.1", page)),
        ):
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(f"{address}events/1.5-a/face.webp")
            files.save_settings({"mode": "lite", "server": "nas"})
            with urllib.request.urlopen(f"{address}events/1.5-a/face.webp") as answer:
                self.assertEqual(answer.read(), b"picture")
                self.assertEqual(answer.headers["Content-Type"], "image/webp")
            # Nothing else of Frigate can be reached this way.
            for path in ("config", "events/1/../../config", "events/1/snapshot.jpg"):
                with self.assertRaises(urllib.error.HTTPError) as refused:
                    urllib.request.urlopen(f"{address}{path}")
                self.assertEqual(refused.exception.code, 404)
                refused.exception.close()


if __name__ == "__main__":
    unittest.main()
