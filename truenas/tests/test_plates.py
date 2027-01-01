import base64
import contextlib
import io
import json
import lzma
import os
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from ruamel.yaml import YAML

ROOT = Path(__file__).parents[2]
sys.path[:0] = [str(ROOT / "truenas/app"), str(ROOT / "truenas/plates")]
import run
import setup

ACCOUNTS = {"laptop": "viewer", "owner": "admin"}


def make_text() -> str:
    done = subprocess.run(
        [sys.executable, "make_app.py", "/dev/stdout"],
        cwd=ROOT / "truenas/plates",
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.removesuffix("/dev/stdout\n")


class AppTextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = make_text()
        cls.app = YAML(typ="safe").load(cls.text)
        [program] = [part for part in cls.app["x-program"] if len(part) > 5000]
        program = "".join(program.split()).translate(str.maketrans(",.:", "${}"))
        packed = lzma.decompress(base64.b85decode(program))
        cls.files = zipfile.ZipFile(io.BytesIO(packed))
        cls.changes = json.loads(cls.files.read("changes.json"))

    def test_is_small_enough_to_paste(self) -> None:
        """TrueNAS refuses messages of more than 64 KB."""
        self.assertLess(len(json.dumps(self.text)), 55_000)

    def test_opens_only_the_page_with_a_password(self) -> None:
        ports = [
            one["ports"] for one in self.app["services"].values() if "ports" in one
        ]
        self.assertEqual(ports, [["8971:8971"]])

    def test_the_changes_make_this_repositorys_frigate(self) -> None:
        from_git = ["git", "archive", "a50ed47cf", "frigate"]
        archive = subprocess.run(from_git, cwd=ROOT, check=True, capture_output=True)
        with tempfile.TemporaryDirectory() as folder:
            unpack = ["tar", "x", "-C", folder]
            subprocess.run(unpack, input=archive.stdout, check=True)
            found = run.changed_files(Path(folder) / "frigate", self.changes)
        self.assertGreater(len(found), 30)
        for name, text in found.items():
            self.assertEqual(text, (ROOT / "frigate" / name).read_text(), name)

    def test_uses_the_version_it_was_made_for(self) -> None:
        version = re.search(r"^VERSION = (.+)$", (ROOT / "Makefile").read_text(), re.M)
        image = f"ghcr.io/blakeblackshear/frigate:{version[1]}"
        for service in self.app["services"].values():
            self.assertEqual(service["image"], image)
        make_app = (ROOT / "truenas/plates/make_app.py").read_text()
        self.assertIn(f'BASE_VERSION = "{version[1]}"', make_app)

    def test_both_apps_share_the_same_folder(self) -> None:
        other = YAML().load((ROOT / "truenas/command/app.yaml").read_text())
        self.assertEqual(self.app["volumes"]["shared"], other["volumes"]["shared"])


class RunTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.image, self.code = base / "image", base / "code"
        self.shared, self.config = base / "shared", base / "config.yml"
        for each in (self.image, self.code, self.shared):
            each.mkdir()
        (self.image / "app.py").write_text("one\ntwo\nthree\n")
        self.users: list[str] = ["admin"]
        self.asked: list[tuple] = []
        self.offered = ["gate"]
        for target, name, value in (
            (run, "IMAGE_CODE", self.image),
            (run, "CODE", self.code),
            (run, "SHARED", self.shared),
            (run, "ACCOUNTS", base / "accounts.json"),
            (run, "ask", self.frigate),
            (run, "changes", lambda: self.change),
            (setup, "CONFIG", self.config),
            (setup, "BASE_CONFIG", setup.BASE_CONFIG),
            (setup, "READERS", list(setup.READERS)),
            (setup, "processor_flags", lambda: {"avx", "avx2"}),
            (setup, "is_small", lambda: True),
            (setup, "picture_size", lambda _: (1280, 720)),
            (setup, "offered_cameras", lambda *_: self.offered),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.change = {
            "app.py": {
                "before": run.sha256("one\ntwo\nthree\n"),
                "after": run.sha256("one\n2\n3\nthree\nfour\n"),
                "edits": [[1, 1, ["2\n", "3\n"]], [3, 0, ["four\n"]]],
            },
            "new/part.py": {
                "before": run.sha256(""),
                "after": run.sha256("new\n"),
                "edits": [[0, 0, ["new\n"]]],
            },
        }
        self.address("192.168.1.50")
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def frigate(self, method, path, body=None):
        self.asked.append((method, path))
        if path == "users" and method == "GET":
            return [{"username": name} for name in self.users]
        if path == "users":
            self.assertEqual(body["role"], ACCOUNTS[body["username"]])
            self.assertGreaterEqual(len(body["password"]), 12)
            self.users.append(body["username"])
        if method == "DELETE":
            self.users.remove(path.rpartition("/")[2])
        return {}

    def address(self, text) -> None:
        (self.shared / "laptop.json").write_text(json.dumps({"address": text}))

    def settings(self) -> dict:
        return YAML(typ="safe").load(self.config.read_text())

    def page(self) -> dict:
        return json.loads((self.shared / "plates.json").read_text())

    def test_lays_the_changes_over_the_image(self) -> None:
        (self.code / "old.py").write_text("from an earlier version")
        run.prepare()
        self.assertEqual((self.code / "app.py").read_text(), "one\n2\n3\nthree\nfour\n")
        self.assertEqual((self.code / "new/part.py").read_text(), "new\n")
        self.assertFalse((self.code / "old.py").exists())
        self.assertTrue(self.settings()["vehicle_recognition"]["enabled"])

    def test_another_frigate_runs_as_it_is(self) -> None:
        (self.image / "app.py").write_text("another version\n")
        run.prepare()
        self.assertEqual((self.code / "app.py").read_text(), "another version\n")
        self.assertFalse((self.code / "new").exists())
        # That one would not start with a setting it doesn't know.
        self.assertNotIn("vehicle_recognition", self.settings())
        self.assertTrue(self.settings()["face_recognition"]["enabled"])
        run.step()
        self.assertNotIn(("POST", "restart"), self.asked)

    def test_settings_are_for_plates_and_faces(self) -> None:
        run.prepare()
        config = self.settings()
        self.assertTrue(config["lpr"]["enabled"])
        self.assertEqual(config["cameras"]["gate"]["detect"]["width"], 1280)
        self.assertEqual(config["record"]["motion"]["days"], 1)
        self.assertEqual(config["record"]["alerts"]["retain"]["days"], 14)
        self.assertEqual(config["record"]["detections"]["retain"]["days"], 14)

    def test_says_on_the_page_why_it_cannot_run(self) -> None:
        with mock.patch.object(setup, "processor_flags", set):
            with self.assertRaises(SystemExit):
                run.prepare()
        self.assertIn("AVX2", self.page()["problem"])

    def test_makes_the_accounts_once(self) -> None:
        run.prepare()
        run.step()
        first = self.page()
        self.assertEqual(first["cameras"], ["gate"])
        run.step()
        self.assertEqual(self.page(), first)
        self.assertEqual(self.users, ["admin", "laptop", "owner"])
        mode = os.stat(self.shared / "plates.json").st_mode
        self.assertEqual(mode & 0o077, 0)

    def test_an_account_without_a_known_password_is_made_again(self) -> None:
        self.users.append("laptop")
        run.prepare()
        run.step()
        self.assertIn(("DELETE", "users/laptop"), self.asked)
        self.assertEqual(sorted(self.users), ["admin", "laptop", "owner"])

    def test_new_camera_and_new_address_restart_frigate(self) -> None:
        run.prepare()
        run.step()
        self.assertNotIn(("POST", "restart"), self.asked)
        self.offered = ["gate", "barn"]
        run.step()
        self.assertEqual(self.asked.count(("POST", "restart")), 1)
        self.assertEqual(self.page()["cameras"], ["barn", "gate"])
        self.address("192.168.1.77")
        run.step()
        self.assertEqual(self.asked.count(("POST", "restart")), 2)
        self.assertEqual(
            self.settings()["go2rtc"]["streams"]["gate"],
            "http://192.168.1.77:8710/gate.ts",
        )
        run.step()
        self.assertEqual(self.asked.count(("POST", "restart")), 2)

    def test_starts_without_a_laptop(self) -> None:
        for wrong in (None, "x; rm", 5):
            self.address(wrong)
            self.assertIsNone(run.laptop_address())
        (self.shared / "laptop.json").unlink()
        self.offered = []
        run.prepare()
        run.step()
        self.assertEqual(self.page()["cameras"], [])


if __name__ == "__main__":
    unittest.main()
