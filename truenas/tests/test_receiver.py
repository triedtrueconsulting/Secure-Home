import hashlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from collections import namedtuple
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ruamel.yaml import YAML

sys.path.insert(0, str(Path(__file__).parents[1] / "copies"))
import make_app
import receiver

START = 1_700_000_000
Disk = namedtuple("Disk", "total used free")


def clip(content: bytes, start: int = START, camera: str = "gate") -> receiver.Clip:
    found = hashlib.sha256(content).hexdigest()
    return receiver.Clip(camera, start, start + 30, -21600, len(content), found)


class ShelfTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.shelf = receiver.Shelf(self.folder, keep_days=90, max_bytes=100)
        roomy = patch.object(
            receiver.shutil, "disk_usage", return_value=Disk(0, 0, 10**12)
        )
        self.disk = roomy.start()
        self.addCleanup(roomy.stop)

    def add(self, content: bytes, **details) -> None:
        self.shelf.add(clip(content, **details), io.BytesIO(content))

    def saved(self) -> list[str]:
        return sorted(p.name for p in self.folder.glob("*/*/*.mp4"))

    def age(self, days: float) -> None:
        moment = time.time() - days * 86400
        for path in self.folder.glob("*/*/*.mp4"):
            os.utime(path, (moment, moment))
        self.shelf.clean_up()

    def test_names_a_clip_by_the_time_on_the_sending_computer(self) -> None:
        self.add(b"video")
        path = self.folder / "gate/2023-11-14/2023-11-14 16-13-20 to 16-13-50 gate.mp4"
        self.assertEqual(path.read_bytes(), b"video")
        self.assertTrue(self.shelf.has(clip(b"video")))
        self.assertEqual(list((self.folder / ".incoming").iterdir()), [])

    def test_never_replaces_a_clip(self) -> None:
        self.add(b"real")
        self.assertFalse(self.shelf.has(clip(b"fake")))
        self.add(b"fake")
        contents = {p.read_bytes() for p in self.folder.glob("*/*/*.mp4")}
        self.assertEqual(contents, {b"real", b"fake"})
        self.assertTrue(self.shelf.has(clip(b"fake")))

    def test_a_damaged_or_short_clip_is_not_kept(self) -> None:
        for sent in (b"vidEo", b"vid"):
            with self.assertRaises(receiver.Refused):
                self.shelf.add(clip(b"video"), io.BytesIO(sent))
        self.assertEqual(self.saved(), [])
        self.assertEqual(list((self.folder / ".incoming").iterdir()), [])

    def test_recent_clips_never_make_room(self) -> None:
        self.add(b"x" * 60)
        self.age(29)
        with self.assertRaises(receiver.Refused) as refused:
            self.add(b"y" * 60, start=START + 100)
        self.assertEqual(refused.exception.status, 507)
        self.assertEqual(len(self.saved()), 1)
        self.age(31)
        self.add(b"y" * 60, start=START + 100)
        self.assertEqual(self.shelf.summary()["bytes"], 60)
        self.assertEqual(len(self.saved()), 1)

    def test_nothing_is_deleted_when_that_would_not_make_enough_room(self) -> None:
        self.add(b"x" * 50)
        self.age(31)
        self.add(b"y" * 40, start=START + 100)
        with self.assertRaises(receiver.Refused):
            self.add(b"z" * 90, start=START + 200)
        self.assertEqual(len(self.saved()), 2)

    def test_a_full_disk_refuses_clips(self) -> None:
        self.disk.return_value = Disk(0, 0, receiver.GB)
        with self.assertRaises(receiver.Refused):
            self.add(b"video")

    def test_old_clips_and_nothing_else_are_deleted(self) -> None:
        self.add(b"video")
        own = self.folder / "my notes" / "holiday"
        own.mkdir(parents=True)
        (own / "film.mp4").write_bytes(b"film")
        self.age(89)
        self.assertEqual(len(self.saved()), 2)
        self.age(91)
        self.assertEqual(self.saved(), ["film.mp4"])
        self.assertFalse((self.folder / "gate/2023-11-14").exists())

    def test_only_real_clips_are_accepted(self) -> None:
        good = {
            "camera": "gate",
            "start": "5",
            "end": "9",
            "offset": "0",
            "size": "5",
            "sha256": "a" * 64,
        }
        text = "&".join(f"{name}={value}" for name, value in good.items())
        self.assertEqual(receiver.Clip.from_query(text).camera, "gate")
        wrong = {
            "camera": ("../etc", "", ".incoming", "a/b"),
            "start": ("0", "-5", "x", "10"),
            "end": ("99999999999",),
            "offset": ("999999",),
            "size": ("0", "-1", str(10**12)),
            "sha256": ("a", "../" + "a" * 61),
        }
        for name, values in wrong.items():
            for value in values:
                changed = good | {name: value}
                text = "&".join(f"{n}={v}" for n, v in changed.items())
                with self.subTest(name=name, value=value):
                    with self.assertRaises(receiver.Refused):
                        receiver.Clip.from_query(text)


class DoorTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = io.StringIO()
        quiet = redirect_stdout(self.log)
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        self.folder = Path(folder.name)
        self.door = receiver.Door(self.folder, "f" * 64)

    def pair(self, code: str, fingerprint: str = "f" * 64) -> dict[str, str]:
        nonce = "0" * 32
        key = hashlib.pbkdf2_hmac(
            "sha256", code.encode(), nonce.encode(), receiver.ROUNDS
        )
        given = receiver.proof(key, "sender", nonce, fingerprint)
        return self.door.pair({"nonce": nonce, "proof": given})

    def test_a_code_works_once_and_a_new_computer_replaces_the_old(self) -> None:
        self.assertFalse(self.door.knows(""))
        code = self.door.code
        first = self.pair(code)["token"]
        self.assertTrue(self.door.knows(first))
        self.assertNotIn(first, (self.folder / "sender.json").read_text())
        with self.assertRaises(receiver.Refused):
            self.pair(code)
        second = self.pair(self.door.code)["token"]
        self.assertFalse(self.door.knows(first))
        self.assertTrue(receiver.Door(self.folder, "f" * 64).knows(second))

    def test_tells_the_page_the_code_and_what_is_here(self) -> None:
        shelf = receiver.Shelf(self.folder / "clips", keep_days=90, max_bytes=100)
        both = SimpleNamespace(shelf=shelf, door=self.door)
        path = self.folder / "copies.json"
        with patch.object(receiver.time, "sleep", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                receiver.show(both, path)
        told = json.loads(path.read_text())
        self.assertEqual(told["code"].replace("-", ""), self.door.code)
        self.assertEqual((told["connected"], told["clips"]), (False, 0))
        self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_someone_in_between_is_refused(self) -> None:
        with self.assertRaises(receiver.Refused):
            self.pair(self.door.code, fingerprint="e" * 64)

    def test_guessing_changes_the_code(self) -> None:
        code = self.door.code
        for _ in range(receiver.MAX_ATTEMPTS):
            with self.assertRaises(receiver.Refused):
                self.pair("A" * 12)
        self.assertNotEqual(self.door.code, code)
        self.assertIn(
            "-".join((self.door.code[:4], self.door.code[4:8])), self.log.getvalue()
        )


class AppTest(unittest.TestCase):
    def test_the_app_contains_the_whole_receiver(self) -> None:
        app = YAML(typ="safe").load(make_app.app_text())
        *command, code = app["services"]["receiver"]["command"]
        self.assertEqual(command, ["python3", "-u", "-c"])
        source = Path(receiver.__file__).read_text()
        self.assertEqual(code.replace("$$", "$").rstrip(), source.rstrip())
        # Linux allows 128 KiB in one part of a command.
        self.assertLess(len(code), 100_000)


if __name__ == "__main__":
    unittest.main()
