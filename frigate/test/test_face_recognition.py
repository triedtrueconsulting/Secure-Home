"""Tests for face detection cropping, library building and voting."""

import os
import shutil
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

import frigate.embeddings  # noqa: F401  (must load before the face modules)
from frigate.data_processing.common.face import model as face_model
from frigate.data_processing.real_time.face import (
    MAX_PERSON_DETECTION_HEIGHT,
    FaceLooks,
    FaceRealTimeProcessor,
)
from frigate.util.image import yuv_box_2_bgr


class StubRecognizer(face_model.FaceRecognizer):
    """Recognizer that uses the mean color of an image as its embedding."""

    median_similarity = 0.3

    def __init__(self) -> None:
        self.embedded = 0
        super().__init__(MagicMock())
        self.landmark_detector = MagicMock()

    def init_landmark_detector(self) -> None:
        pass

    def embed_face(self, face_image, landmarks=None) -> np.ndarray | None:
        self.embedded += 1
        color = face_image.reshape(-1, 3).mean(axis=0)
        return color if color.any() else None

    def run_model(self, aligned_face: np.ndarray) -> np.ndarray:
        return aligned_face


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

    def test_images_without_a_clear_face_are_left_out(self):
        self.add_face("alex", "one.png", 50)
        self.add_face("alex", "black.png", 0)
        self.add_face("blair", "black.png", 0)

        with self.assertLogs(face_model.logger, "WARNING") as logs:
            self.assertTrue(self.wait_until_ready())

        self.assertEqual(len(logs.output), 2)
        self.assertEqual(set(self.recognizer.mean_embs), {"alex"})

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


class TestAlignment(unittest.TestCase):
    def test_a_turned_and_larger_face_is_put_in_place(self):
        angle = np.radians(25)
        turn = 2.5 * np.array(
            [[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]]
        )
        landmarks = face_model.ALIGNED_LANDMARKS @ turn.T + [150, 40]
        image = np.zeros((450, 450, 3), np.uint8)
        for x, y in landmarks:
            cv2.circle(image, (round(x), round(y)), 8, (255, 255, 255), -1)

        aligned = face_model.align_face(image, landmarks.astype(np.float32))

        self.assertEqual(aligned.shape, (112, 112, 3))
        for x, y in face_model.ALIGNED_LANDMARKS:
            self.assertGreater(aligned[round(y), round(x)].min(), 200)
        self.assertLess(aligned.mean(), 30)

    def test_landmarks_are_returned_in_the_original_image(self):
        recognizer = StubRecognizer()
        found = np.zeros((1, 15), np.float32)
        # the 80 pixel image gets a border of 40 and is scaled to 160 as a whole
        found[0, 4:14] = np.array([[60, 70]] * 5).reshape(-1)
        recognizer.landmark_detector.detect.return_value = (1, found)
        landmarks = recognizer.find_landmarks(np.zeros((80, 80, 3), np.uint8))
        np.testing.assert_allclose(landmarks, [[20, 30]] * 5)
        recognizer.landmark_detector.detect.return_value = (0, None)
        self.assertIsNone(
            recognizer.find_landmarks(np.zeros((80, 80, 3), np.uint8)),
        )


class TestPartOfFrame(unittest.TestCase):
    def test_part_equals_the_same_part_of_the_whole_picture(self):
        frame = np.random.default_rng(1).integers(16, 235, (180, 160), np.uint8)
        whole = cv2.cvtColor(frame, cv2.COLOR_YUV2BGR_I420)
        for box in [(10, 20, 90, 100), (13, 7, 78, 65), (-5, -9, 500, 500)]:
            with self.subTest(box=box):
                part, (left, top) = yuv_box_2_bgr(frame, box)
                height, width = part.shape[:2]
                np.testing.assert_array_equal(
                    part, whole[top : top + height, left : left + width]
                )
                self.assertLessEqual(left, max(0, box[0]))
                self.assertGreaterEqual(left + width, min(160, box[2]))
        self.assertEqual(yuv_box_2_bgr(frame, (200, 10, 220, 20))[0].size, 0)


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
            self.detect(image, [-5.5, -8.2, 45.5, 58.2, 0.9]).box, (0, 0, 40, 50)
        )

    def test_face_box_stays_inside_the_image(self):
        image = np.zeros((200, 100, 3), np.uint8)
        self.assertEqual(
            self.detect(image, [70, 160, 50, 60, 0.9]).box, (70, 160, 100, 200)
        )

    def test_box_is_returned_at_the_original_scale(self):
        image = np.zeros((1080, 400, 3), np.uint8)
        self.assertEqual(
            self.detect(
                image,
                [50, 20, 60, 70, 0.9],
                max_height=MAX_PERSON_DETECTION_HEIGHT,
            ).box,
            (100, 40, 220, 180),
        )

    def test_low_confidence_faces_are_ignored(self):
        image = np.zeros((200, 100, 3), np.uint8)
        self.assertIsNone(self.detect(image, [10, 10, 40, 40, 0.5]))
        self.assertIsNone(self.detect(image))

    def test_no_detection_runs_without_trained_faces(self):
        self.processor.metrics = MagicMock()
        self.processor.faces_per_second = MagicMock()
        self.processor.person_looks = {}
        self.processor.requires_face_detection = True
        self.processor.recognizer = MagicMock()
        self.processor.recognizer.is_ready.return_value = False
        self.processor.config = MagicMock()
        self.processor.process_frame(
            {"camera": "yard", "id": "1", "label": "person", "box": (0, 0, 50, 90)},
            np.zeros((150, 100), np.uint8),
        )
        self.processor.face_detector.detect.assert_not_called()

    def recognize(self, *embeddings: list[float], min_faces: int = 1):
        self.processor.face_config.min_faces = min_faces
        recognizer = StubRecognizer()
        recognizer.mean_embs = {
            "alex": np.array([1.0, 0, 0, 0]),
            "blair": np.array([0, 1.0, 0, 0]),
        }
        self.processor.recognizer = recognizer
        return self.processor.recognize_person(
            FaceLooks(np.sum(embeddings, axis=0), len(embeddings))
        )

    def test_noisy_looks_are_clear_together(self):
        """No look is similar enough, but their noise is not the same."""
        looks = [[0.4, 0, 1.0, 0], [0.4, 0, -1.0, 1.0], [0.4, 0, 0, -1.0]]
        for look in looks:
            self.assertLess(self.recognize(look)[1], 0.9)
        name, score = self.recognize(*looks)
        self.assertEqual(name, "alex")
        self.assertGreater(score, 0.9)

    def test_a_stranger_stays_unnamed(self):
        looks = [[0.4, 0, 1.0, 0], [0, 0.4, 1.0, 0.1], [0.1, 0, 1.0, 0.1]]
        self.assertEqual(self.recognize(*looks), (None, 0.0))

    def test_too_few_looks_name_nobody(self):
        self.assertEqual(self.recognize([1, 0, 0, 0], min_faces=2), (None, 0.0))
        name, _ = self.recognize([1, 0, 0, 0], [1, 0, 0, 0], min_faces=2)
        self.assertEqual(name, "alex")


if __name__ == "__main__":
    unittest.main()
