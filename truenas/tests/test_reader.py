"""The program that reads plates and faces on a TrueNAS, without its models."""

import importlib.util
import json
import sys
import tarfile
import tempfile
import time
import types
import unittest
from io import BytesIO
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).parents[2]
READER = ROOT / "truenas/reader"
sys.path[:0] = [str(READER), str(ROOT / "truenas/command")]
import make_reader
import read
import station


def load_find():
    """find.py, with the small stand-in for running models that it ships with."""
    runners = types.ModuleType("frigate.detectors.detection_runners")
    runners.BaseModelRunner = object
    names = {"frigate": types.ModuleType("frigate")}
    names["frigate.detectors"] = types.ModuleType("frigate.detectors")
    names[runners.__name__] = runners
    spec = importlib.util.spec_from_file_location("find", READER / "find.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, names | {"find": module}):
        spec.loader.exec_module(module)
    return module


find = load_find()


class PackageTest(unittest.TestCase):
    def test_holds_everything_the_reading_code_asks_for(self) -> None:
        data = make_reader.package()
        self.assertEqual(data, make_reader.package())
        with tarfile.open(fileobj=BytesIO(data)) as package:
            names = package.getnames()
            package_read = package.extractfile("read.py").read()
        self.assertEqual(package_read, (READER / "read.py").read_bytes())
        for name in ("find.py", "models.json", "requirements.txt"):
            self.assertIn(name, names)
        # Everything that the real code imports from Frigate is real or has a stand-in.
        for name in make_reader.REAL:
            source = (ROOT / "frigate" / name).read_text()
            for line in source.splitlines():
                if not line.startswith("from frigate."):
                    continue
                module = line.split()[1].replace(".", "/")
                found = {f"{module}.py", f"{module}/__init__.py"} & set(names)
                self.assertTrue(found, f"{name}: {line}")

    def test_every_model_and_package_is_pinned(self) -> None:
        for name, model in json.loads((READER / "models.json").read_text()).items():
            self.assertRegex(model["sha256"], r"^[0-9a-f]{64}$", name)
            self.assertTrue(model["url"].startswith("https://"))
        for line in (READER / "requirements.txt").read_text().splitlines():
            if line and line[0] != "#":
                self.assertRegex(line, r"^[\w.-]+==[\w.]+ --hash=sha256:[0-9a-f]{64}$")

    def test_a_changed_model_is_not_used(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            models = Path(folder)
            answer = mock.MagicMock()
            answer.__enter__.return_value.read.return_value = b"something else"
            with (
                mock.patch.object(read, "MODELS", models),
                mock.patch.object(read.urllib.request, "urlopen", return_value=answer),
                self.assertRaises(ValueError),
            ):
                read.get_models()
            self.assertEqual([p for p in models.rglob("*") if p.is_file()], [])


class WaitingTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name in ("CLIPS", "READS"):
            path = Path(folder.name) / name
            path.mkdir()
            patch = mock.patch.object(read, name, path)
            patch.start()
            self.addCleanup(patch.stop)
        self.now = int(time.time())

    def clip(self, ago: int, camera: str = "gate") -> Path:
        start = self.now - ago
        path = read.CLIPS / camera / "played" / f"{start}-{start + 30}+0.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"video")
        return path

    def test_the_newest_clip_comes_first_and_each_one_once(self) -> None:
        old, new = self.clip(600), self.clip(60, "pen")
        self.clip(5 * 86400)  # too old to matter
        (old.parent / "half.mp4.part").write_bytes(b"x")
        self.assertEqual([one[2] for one in read.waiting(self.now)], [new, old])
        reader = mock.Mock(**{"read.return_value": [{"id": "1"}]})
        speed = read.read_one(reader, "pen", new)
        self.assertLess(speed, 1)
        self.assertEqual([one[2] for one in read.waiting(self.now)], [old])
        kept = json.loads(read.result_of("pen", new).read_text())
        self.assertEqual(kept["events"], [{"id": "1"}])

    def test_a_clip_that_ends_the_program_is_left_out(self) -> None:
        bad = self.clip(60)
        reader = mock.Mock(**{"read.side_effect": MemoryError})
        for _ in range(read.MOST_TRIES):
            with self.assertRaises(MemoryError):
                read.read_one(reader, "gate", bad)
        self.assertEqual(len(read.waiting(self.now)), 1)
        self.assertIsNone(read.read_one(reader, "gate", bad))
        self.assertEqual(read.waiting(self.now), [])
        self.assertEqual(reader.read.call_count, read.MOST_TRIES)

    def test_old_results_are_deleted(self) -> None:
        (read.READS / "pictures").mkdir()
        for name in ("old.jpg", "new.jpg"):
            (read.READS / "pictures" / name).write_bytes(b"x")
        read.clean_up(time.time())
        self.assertEqual(len(list((read.READS / "pictures").iterdir())), 2)
        read.clean_up(time.time() + read.KEEP_SECONDS + 60)
        self.assertEqual(list((read.READS / "pictures").iterdir()), [])


class FollowTest(unittest.TestCase):
    def follow(self, *pictures: list) -> list:
        follower = find.Follower()
        for number, boxes in enumerate(pictures):
            found = [find.Found(label, 0.8, box) for label, box in boxes]
            follower.follow(found, number / 3)
        return follower.tracks

    def test_a_fast_car_is_one_car(self) -> None:
        # It moves by nine tenths of its length from one picture to the next.
        boxes = [(100 + 270 * n, 400, 400 + 270 * n, 600) for n in range(5)]
        tracks = self.follow(*[[("car", box)] for box in boxes])
        self.assertEqual([(t.looks, t.moved) for t in tracks], [(5, True)])

    def test_two_people_stay_two_people(self) -> None:
        tracks = self.follow(
            *[
                [
                    ("person", (100 + 20 * n, 100, 200 + 20 * n, 400)),
                    ("person", (900 - 20 * n, 100, 1000 - 20 * n, 400)),
                ]
                for n in range(6)
            ]
        )
        self.assertEqual([t.looks for t in tracks], [6, 6])

    def test_a_parked_car_is_remembered(self) -> None:
        box = (100, 100, 400, 300)
        track = self.follow(*[[("car", box)]] * 4)[0]
        self.assertFalse(track.moved)
        reader = object.__new__(read.Reader)
        with mock.patch.dict(sys.modules, {"find": find}):
            self.assertTrue(reader._is_parked(track, [(102, 101, 401, 302)]))
            self.assertFalse(reader._is_parked(track, [(300, 100, 700, 300)]))
            track.moved = True
            self.assertFalse(reader._is_parked(track, [box]))

    def test_a_truck_that_is_also_called_a_car_counts_once(self) -> None:
        finder = object.__new__(find.Finder)
        places = np.zeros((3, 2))
        finder._places, finder._strides = places, np.full((3, 1), 8)
        finder._input = "images"
        raw = np.zeros((3, 85), np.float32)
        raw[:, :2], raw[:, 2:4] = 20, 2.0
        raw[:, 4] = 1.0
        raw[0, 5 + 2], raw[1, 5 + 7], raw[2, 5 + 0] = 0.9, 0.8, 0.7
        finder._runner = mock.Mock(**{"run.return_value": [raw[np.newaxis]]})
        found = finder.find(np.zeros((1296, 2304, 3), np.uint8))
        self.assertEqual([one.label for one in found], ["car", "person"])


class StartTest(unittest.TestCase):
    def test_models_outlive_an_update_of_the_program(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            code = Path(folder)
            for name in ("old", "new", "models"):
                (code / name).mkdir()
            with mock.patch.object(station, "CODE", code):
                station.clean_up(code / "new", "models")
            self.assertEqual({path.name for path in code.iterdir()}, {"new", "models"})


if __name__ == "__main__":
    unittest.main()
