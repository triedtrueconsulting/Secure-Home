"""Tests for face detection cropping, library building and voting."""

import os
import shutil
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

# Mock TFLite before importing the face modules
_MOCK_MODULES = [
    "tflite_runtime",
    "tflite_runtime.interpreter",
    "ai_edge_litert",
    "ai_edge_litert.interpreter",
]
for mod in _MOCK_MODULES:
    if mod not in sys.modules:
        sys.modules[mod] = MagicMock()

import frigate.embeddings  # noqa: E402, F401
from frigate.data_processing.common.face import model as face_model  # noqa: E402
from frigate.data_processing.real_time.face import (  # noqa: E402
    MAX_PERSON_DETECTION_HEIGHT,
    FaceRealTimeProcessor,
)


class StubRecognizer(face_model.FaceRecognizer):
    """Recognizer that uses the mean color of an image as its embedding."""

    def __init__(self) -> None:
        self.embedded = 0
        super().__init__(MagicMock())
        self.landmark_detector = MagicMock()

    def init_landmark_detector(self) -> None:
        pass

    def embed_face(self, face_image: np.ndarray) -> np.ndarray:
        self.embedded += 1
        return face_image.reshape(-1, 3).mean(axis=0)

    def classify(self, face_image: np.ndarray) -> tuple[str, float] | None:
        return None


class TestFaceLibraryBuild(unittest.TestCase):
    def setUp(self):
        self.face_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.face_dir)
        patcher = patch.object(face_model, "FACE_DIR", self.face_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.recognizer = StubRecognizer()

    def add_face(self, name: str, file: str, value: int) -> str:
        folder = os.path.join(self.face_dir, name)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, file)
        cv2.imwrite(path, np.full((8, 8, 3), value, np.uint8))
        return path

    def wait_until_ready(self) -> bool:
        deadline = time.monotonic() + 5

        while time.monotonic() < deadline:
            if self.recognizer.is_ready():
                return True

        return False

    def test_empty_library_is_not_ready(self):
        self.assertFalse(self.recognizer.is_ready())
        self.assertFalse(self.recognizer.is_ready())
        self.assertFalse(self.recognizer.mean_embs)

    def test_recent_attempts_are_not_trained(self):
        self.add_face("train", "attempt.png", 10)
        self.add_face("alex", "one.png", 50)
        self.assertTrue(self.wait_until_ready())
        self.assertEqual(set(self.recognizer.mean_embs), {"alex"})

    def test_unchanged_images_are_embedded_once(self):
        self.add_face("alex", "one.png", 50)
        self.add_face("alex", "two.png", 60)
        self.assertTrue(self.wait_until_ready())
        self.add_face("blair", "one.png", 200)
        self.recognizer.clear()
        self.assertTrue(self.wait_until_ready())
        self.assertEqual(set(self.recognizer.mean_embs), {"alex", "blair"})
        self.assertEqual(self.recognizer.embedded, 3)

    def test_deleted_images_leave_the_model_and_the_cache(self):
        self.add_face("alex", "one.png", 50)
        path = self.add_face("blair", "one.png", 200)
        self.assertTrue(self.wait_until_ready())
        os.unlink(path)
        self.recognizer.clear()
        self.assertTrue(self.wait_until_ready())
        self.assertEqual(set(self.recognizer.mean_embs), {"alex"})
        self.assertNotIn(path, self.recognizer.embedding_cache)

    def test_face_added_during_a_build_is_included(self):
        self.add_face("alex", "one.png", 50)
        self.recognizer.build()

        # let the running build finish reading before the library changes
        deadline = time.monotonic() + 5
        while self.recognizer.model_builder_queue.empty():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

        self.add_face("blair", "one.png", 200)
        self.recognizer.clear()
        self.assertTrue(self.wait_until_ready())
        self.assertEqual(set(self.recognizer.mean_embs), {"alex", "blair"})

    def test_failed_build_can_be_retried(self):
        self.add_face("alex", "one.png", 50)

        with (
            patch.object(self.recognizer, "embed_face", side_effect=ValueError),
            self.assertLogs(face_model.logger, "ERROR"),
        ):
            self.recognizer.build()
            self.recognizer.model_builder_queue.put(
                self.recognizer.model_builder_queue.get(timeout=5)
            )

        self.assertTrue(self.wait_until_ready())


class TestFaceProcessor(unittest.TestCase):
    def setUp(self):
        self.processor = FaceRealTimeProcessor.__new__(FaceRealTimeProcessor)
        self.processor.face_detector = MagicMock()
        self.processor.face_config = SimpleNamespace(
            detection_threshold=0.7,
            unknown_score=0.8,
            recognition_threshold=0.9,
            min_faces=1,
        )

    def detect(self, image: np.ndarray, *faces: list[float], **kwargs):
        rows = [[*box, *[0.0] * 10, score] for *box, score in faces]
        self.processor.face_detector.detect.return_value = (
            1,
            np.array(rows, dtype=np.float32) if rows else None,
        )
        return self.processor._FaceRealTimeProcessor__detect_face(image, 0.7, **kwargs)

    def test_face_cut_off_at_the_top_left_is_kept(self):
        image = np.zeros((200, 100, 3), np.uint8)
        self.assertEqual(
            self.detect(image, [-5.5, -8.2, 45.5, 58.2, 0.9]), (0, 0, 40, 50)
        )

    def test_face_box_stays_inside_the_image(self):
        image = np.zeros((200, 100, 3), np.uint8)
        self.assertEqual(
            self.detect(image, [70, 160, 50, 60, 0.9]), (70, 160, 100, 200)
        )

    def test_box_is_returned_at_the_original_scale(self):
        image = np.zeros((1080, 400, 3), np.uint8)
        self.assertEqual(
            self.detect(
                image,
                [50, 20, 60, 70, 0.9],
                max_height=MAX_PERSON_DETECTION_HEIGHT,
            ),
            (100, 40, 220, 180),
        )

    def test_low_confidence_faces_are_ignored(self):
        image = np.zeros((200, 100, 3), np.uint8)
        self.assertIsNone(self.detect(image, [10, 10, 40, 40, 0.5]))
        self.assertIsNone(self.detect(image))

    def test_no_detection_runs_without_trained_faces(self):
        self.processor.metrics = MagicMock()
        self.processor.faces_per_second = MagicMock()
        self.processor.person_face_history = {}
        self.processor.requires_face_detection = True
        self.processor.recognizer = MagicMock()
        self.processor.recognizer.is_ready.return_value = False
        self.processor.config = MagicMock()
        self.processor.process_frame(
            {"camera": "yard", "id": "1", "label": "person", "box": (0, 0, 50, 90)},
            np.zeros((150, 100), np.uint8),
        )
        self.processor.face_detector.detect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
