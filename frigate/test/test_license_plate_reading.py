"""Tests for reading license plates from several looks at a vehicle."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

import frigate.embeddings  # noqa: F401  (must load before the plate reader)
from frigate.camera.state import MAX_FACE_LOOKS, MAX_PLATE_LOOKS, CameraState
from frigate.config import FrigateConfig
from frigate.data_processing.common.license_plate import mixin
from frigate.data_processing.common.license_plate.mixin import (
    CTCDecoder,
    _vote_plate,
)
from frigate.data_processing.real_time.license_plate import (
    LicensePlateRealTimeProcessor,
)
from frigate.embeddings.onnx.lpr_embedding import (
    PLATE_READER_CHARACTERS,
    LicensePlateReader,
)
from frigate.util.vehicle import match_known_plate

CAR = {
    "id": "car",
    "camera": "gate",
    "label": "car",
    "box": (100, 100, 500, 400),
    "position_changes": 1,
    "stationary": False,
}


def config(**lpr) -> FrigateConfig:
    return FrigateConfig(
        mqtt={"enabled": False},
        lpr={"enabled": True} | lpr,
        objects={"track": ["person", "car"]},
        cameras={
            "gate": {
                "ffmpeg": {
                    "inputs": [{"path": "rtsp://10.0.0.1/x", "roles": ["detect"]}]
                },
                "detect": {"width": 640, "height": 480, "fps": 5},
            }
        },
    )


def reading(plate: str, conf: float, chars: list[float] | None = None) -> dict:
    chars = chars or [conf] * len(plate)
    return {"plate": plate, "conf": conf, "char_confidences": chars, "area": 900}


class TestVotePlate(unittest.TestCase):
    def test_one_look_keeps_its_confidence(self):
        plate, conf, _ = _vote_plate([reading("KRT4182", 0.93)])
        self.assertEqual(plate, "KRT4182")
        self.assertAlmostEqual(conf, 0.93)

    def test_each_character_is_voted_on(self):
        """Two different misreads still give the right plate."""
        looks = [
            reading("KRT4I82", 0.9),
            reading("KRT4182", 0.8),
            reading("KR74182", 0.85),
        ]
        plate, conf, _ = _vote_plate(looks)
        self.assertEqual(plate, "KRT4182")
        self.assertLess(conf, 0.9)

    def test_an_extra_character_is_outvoted(self):
        looks = [reading("10DTM9", 0.8), reading("10DTM", 0.9), reading("10DTM", 0.9)]
        self.assertEqual(_vote_plate(looks)[0], "10DTM")

    def test_confidences_of_another_length_are_not_used(self):
        plate, conf, _ = _vote_plate([reading("AB 123", 0.9, [0.9] * 5)])
        self.assertEqual(plate, "AB 123")
        self.assertAlmostEqual(conf, 0.9)


class TestKnownPlates(unittest.TestCase):
    def test_spaces_and_dashes_are_no_difference(self):
        known = {"Feed delivery": ["KRT-4182"], "Hands": ["WK[0-9]{4}"]}
        self.assertEqual(match_known_plate("KRT4I82", known, 1), "Feed delivery")
        self.assertEqual(match_known_plate("WK1234", known, 1), "Hands")
        self.assertIsNone(match_known_plate("KRT4I83", known, 1))


class TestReaders(unittest.TestCase):
    def test_plate_reader_skips_empty_places(self):
        places = np.zeros((1, 10, len(PLATE_READER_CHARACTERS)), np.float32)
        for place, char in enumerate("7AB_______"):
            places[0, place, PLATE_READER_CHARACTERS.index(char)] = 0.9
        reader = LicensePlateReader.__new__(LicensePlateReader)
        reader.downloader = None
        reader.runner = MagicMock()
        reader.runner.get_input_names.return_value = ["input"]
        reader.runner.run.return_value = [places, np.zeros((1, 66))]
        plate, confidences = reader.read(np.zeros((30, 90, 3), np.uint8))
        self.assertEqual(plate, "7AB")
        np.testing.assert_allclose(confidences, [0.9] * 3, rtol=1e-5)
        sent = reader.runner.run.call_args.args[0]["input"]
        self.assertEqual((sent.shape, sent.dtype), ((1, 64, 128, 3), np.uint8))

    def test_text_reader_only_finds_allowed_characters(self):
        decoder = CTCDecoder()
        output = np.zeros((2, len(decoder.characters)))
        output[0, decoder.characters.index("?")] = 0.6
        output[0, decoder.characters.index("7")] = 0.3
        output[1, decoder.characters.index("B")] = 0.9
        self.assertEqual(decoder([output])[0], ["?B"])
        plates, confidences = decoder([output], "7B")
        self.assertEqual(plates, ["7B"])
        self.assertAlmostEqual(confidences[0][0], 0.3, places=5)


class TestLooks(unittest.TestCase):
    """Run the processor with the models replaced by prepared answers."""

    def setUp(self):
        publisher = patch.object(mixin, "EventMetadataPublisher")
        publisher.start()
        self.addCleanup(publisher.stop)
        value = lambda: SimpleNamespace(value=0.0)  # noqa: E731
        metrics = SimpleNamespace(
            alpr_speed=value(),
            alpr_pps=value(),
            yolov9_lpr_speed=value(),
            yolov9_lpr_pps=value(),
        )
        # the thorough reader comes first, and is only asked when the quick one doubts
        self.first, self.second = MagicMock(), MagicMock()
        runner = SimpleNamespace(plate_readers=[self.first, self.second])
        self.requestor = MagicMock()
        self.reader = LicensePlateRealTimeProcessor(
            config(), self.requestor, MagicMock(), metrics, runner, {}
        )
        self.reader._detect_license_plate = MagicMock(return_value=(20, 20, 220, 120))
        self.frame = np.full((720, 640), 128, np.uint8)

    def look(self, first: tuple[str, float], second: tuple[str, float]) -> None:
        for reader, (plate, conf) in ((self.first, first), (self.second, second)):
            reader.read.return_value = (plate, [conf] * len(plate))
        self.reader.process_frame(CAR, self.frame)

    def published(self) -> list[str]:
        return [
            json.loads(call.args[1])["plate"]
            for call in self.requestor.send_data.call_args_list
        ]

    def test_one_clear_look_is_enough(self):
        self.look(("KRT4182", 0.98), ("KRT4182", 0.97))
        self.assertEqual(self.published(), ["KRT4182"])

    def test_a_doubtful_look_waits_for_another(self):
        self.look(("KRT4182", 0.9), ("KRT4182", 0.88))
        self.assertEqual(self.published(), [])
        self.look(("KRT4182", 0.89), ("KRT4182", 0.9))
        self.assertEqual(self.published(), ["KRT4182"])
        self.assertEqual(self.reader.camera_current_cars, {"gate": ["car"]})

    def test_looks_that_disagree_are_not_published(self):
        self.look(("KRT4182", 0.9), ("KRI4182", 0.9))
        self.look(("KBT4I82", 0.88), ("XRT41B2", 0.9))
        self.assertEqual(self.published(), [])

    def test_a_certain_plate_is_not_read_again(self):
        for _ in range(5):
            self.look(("KRT4182", 0.99), ("KRT4182", 0.99))
        self.assertEqual(self.second.read.call_count, 3)

    def test_a_clear_plate_needs_only_the_quick_reader(self):
        self.look(("KRT4I82", 0.99), ("KRT4182", 0.99))
        self.first.read.assert_not_called()
        self.assertEqual(self.published(), ["KRT4182"])

    def test_one_doubtful_character_asks_the_thorough_reader(self):
        self.first.read.return_value = ("KRT4182", [0.99] * 7)
        self.second.read.return_value = ("KRT4I82", [0.99] * 4 + [0.6] + [0.99] * 2)
        self.reader.process_frame(CAR, self.frame)
        self.first.read.assert_called_once()
        readings = self.reader.detected_license_plates["car"]["plates"]
        self.assertEqual(
            sorted(reading["plate"] for reading in readings), ["KRT4182", "KRT4I82"]
        )

    def test_the_clearest_look_is_kept_as_photo(self):
        self.look(("KRT4182", 0.85), ("KRT4182", 0.85))
        self.frame = np.full((720, 640), 200, np.uint8)
        self.look(("KRT4182", 0.99), ("KRT4182", 0.99))
        photo = self.reader.detected_license_plates["car"]["photo"]
        self.frame = np.full((720, 640), 50, np.uint8)
        self.look(("KRT4182", 0.9), ("KRT4182", 0.9))
        self.assertIs(self.reader.detected_license_plates["car"]["photo"], photo)

    def test_a_reader_that_fails_does_not_stop_the_other(self):
        self.first.read.side_effect = RuntimeError("broken")
        self.second.read.return_value = ("KRT4182", [0.99] * 7)
        for _ in range(2):
            self.reader.process_frame(CAR, self.frame)
        self.assertEqual(self.published()[-1:], ["KRT4182"])


class TestLookTiming(unittest.TestCase):
    """A vehicle in view is offered often at first, and then left alone."""

    def offered(
        self, seconds: float, label="car", size=300, faces=False
    ) -> list[float]:
        settings = config()
        settings.cameras["gate"].face_recognition.enabled = faces
        manager = MagicMock()
        manager.get.return_value = np.zeros((720, 640), np.uint8)
        state = CameraState("gate", settings, manager, MagicMock())
        times: list[float] = []
        state.on(
            "update",
            lambda _camera, obj, _frame: times.append(obj.obj_data["frame_time"]),
        )
        for number in range(int(seconds * 5)):
            now = 1000 + number / 5
            box = (100, 100, 100 + size, 100 + size)
            detection = {
                "id": "1",
                "label": label,
                "score": 0.9,
                "box": box,
                "area": size * size,
                "ratio": 1.0,
                "region": (0, 0, 640, 480),
                "frame_time": now,
                "centroid": (100 + size // 2, 100 + size // 2),
                "attributes": [],
                "motionless_count": 0,
                "position_changes": 1,
                "start_time": 1000,
                "score_history": [0.9],
            }
            state.update(f"gate{number}", now, {"1": detection}, [], [])
        return times

    def test_large_vehicle(self):
        times = self.offered(20)
        early = [t for t in times if t < 1003]
        late = [t for t in times if t > 1010]
        self.assertGreaterEqual(len(early), 4)
        self.assertLessEqual(len(late), 2)
        self.assertLessEqual(len(times), MAX_PLATE_LOOKS + 4)

    def test_small_vehicles_and_people_are_not_offered_more_often(self):
        self.assertLessEqual(len(self.offered(4, size=60)), 2)
        self.assertLessEqual(len(self.offered(4, label="person")), 2)

    def test_people_are_offered_more_often_when_faces_are_read(self):
        times = self.offered(20, label="person", faces=True)
        self.assertGreaterEqual(len([t for t in times if t < 1003]), 4)
        self.assertLessEqual(len(times), MAX_FACE_LOOKS + 4)
        self.assertLessEqual(
            len(self.offered(4, label="person", size=40, faces=True)), 2
        )


if __name__ == "__main__":
    unittest.main()
