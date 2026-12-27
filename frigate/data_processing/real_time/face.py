"""Handle processing images for face detection and recognition."""

import base64
import datetime
import json
import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

import cv2
import numpy as np

from frigate.comms.embeddings_updater import EmbeddingsRequestEnum
from frigate.comms.event_metadata_updater import (
    EventMetadataPublisher,
    EventMetadataTypeEnum,
)
from frigate.comms.inter_process import InterProcessRequestor
from frigate.config import FrigateConfig
from frigate.const import FACE_DIR, MODEL_CACHE_DIR
from frigate.data_processing.common.face.model import (
    ArcFaceRecognizer,
    FaceRecognizer,
    SFaceRecognizer,
)
from frigate.types import TrackedObjectUpdateTypesEnum
from frigate.util.builtin import EventsPerSecond, InferenceSpeed
from frigate.util.image import area, yuv_box_2_bgr
from frigate.util.path import safe_join, sanitize_path_component

from ..types import DataProcessorMetrics
from .api import RealTimeProcessorApi

logger = logging.getLogger(__name__)


MAX_DETECTION_HEIGHT = 1080
# a face fills a large part of a cropped person, so less detail is needed to find it
MAX_PERSON_DETECTION_HEIGHT = 540
MAX_FACES_ATTEMPTS_AFTER_REC = 6
MAX_FACE_ATTEMPTS = 12
# Saved faces get this much of their size around them, so that the eyes and mouth can
# be found again when the image is added to the library
FACE_MARGIN = 0.25


class DetectedFace(NamedTuple):
    box: tuple[int, int, int, int]
    landmarks: np.ndarray


@dataclass
class FaceLooks:
    """All looks at the face of one person while they are in view.

    Their embeddings are added up and compared once. That cancels out the noise of
    single frames, so it finds small, dark faces that no single frame could match.
    """

    embedding: np.ndarray
    count: int = 0


def expand_box(
    box: tuple[int, int, int, int], shape: tuple[int, ...]
) -> tuple[int, int, int, int]:
    """Add the margin to a face box, and keep it inside the image."""
    margin_x = int((box[2] - box[0]) * FACE_MARGIN)
    margin_y = int((box[3] - box[1]) * FACE_MARGIN)
    return (
        max(0, box[0] - margin_x),
        max(0, box[1] - margin_y),
        min(shape[1], box[2] + margin_x),
        min(shape[0], box[3] + margin_y),
    )


class FaceRealTimeProcessor(RealTimeProcessorApi):
    def __init__(
        self,
        config: FrigateConfig,
        requestor: InterProcessRequestor,
        sub_label_publisher: EventMetadataPublisher,
        metrics: DataProcessorMetrics,
    ):
        super().__init__(config, metrics)
        self.face_config = config.face_recognition
        self.requestor = requestor
        self.sub_label_publisher = sub_label_publisher
        self.face_detector: cv2.FaceDetectorYN | None = None
        self.requires_face_detection = "face" not in self.config.objects.all_objects
        self.person_looks: dict[str, FaceLooks] = {}
        self.camera_current_people: dict[str, list[str]] = {}
        self.recognizer: FaceRecognizer
        self.faces_per_second = EventsPerSecond()
        self.inference_speed = InferenceSpeed(self.metrics.face_rec_speed)

        GITHUB_ENDPOINT = os.environ.get("GITHUB_ENDPOINT", "https://github.com")

        download_path = os.path.join(MODEL_CACHE_DIR, "facedet")
        self.model_files = {
            "facedet.onnx": f"{GITHUB_ENDPOINT}/NickM-27/facenet-onnx/releases/download/v1.0/facedet.onnx",
        }

        if not all(
            os.path.exists(os.path.join(download_path, n))
            for n in self.model_files.keys()
        ):
            # conditionally import ModelDownloader
            from frigate.util.downloader import ModelDownloader

            self.downloader = ModelDownloader(
                model_name="facedet",
                download_path=download_path,
                file_names=list(self.model_files.keys()),
                download_func=self.__download_models,
                complete_func=self.__build_detector,
            )
            self.downloader.ensure_model_files()
        else:
            self.__build_detector()

        self.label_map: dict[int, str] = {}

        if self.face_config.model_size == "small":
            self.recognizer = SFaceRecognizer(self.config)
        else:
            self.recognizer = ArcFaceRecognizer(self.config)

        self.recognizer.build()

    CONFIG_UPDATE_TOPIC = "config/face_recognition"

    def update_config(self, topic: str, payload: Any) -> None:
        """Update face recognition config at runtime."""
        if topic != self.CONFIG_UPDATE_TOPIC:
            return

        previous_min_area = self.config.face_recognition.min_area
        self.config.face_recognition = payload
        self.face_config = payload

        for camera_config in self.config.cameras.values():
            if camera_config.face_recognition.min_area == previous_min_area:
                camera_config.face_recognition.min_area = payload.min_area

        logger.debug("Face recognition config updated dynamically")

    def __download_models(self, path: str) -> None:
        try:
            file_name = os.path.basename(path)
            # conditionally import ModelDownloader
            from frigate.util.downloader import ModelDownloader

            ModelDownloader.download_from_url(self.model_files[file_name], path)
        except Exception as e:
            logger.error(f"Failed to download {path}: {e}")

    def __build_detector(self) -> None:
        self.face_detector = cv2.FaceDetectorYN.create(
            os.path.join(MODEL_CACHE_DIR, "facedet/facedet.onnx"),
            config="",
            input_size=(320, 320),
            score_threshold=0.5,
            nms_threshold=0.3,
        )
        self.faces_per_second.start()

    def __detect_face(
        self,
        input: np.ndarray,
        threshold: float,
        max_height: int = MAX_DETECTION_HEIGHT,
    ) -> DetectedFace | None:
        """Find the largest face in an image."""
        if not self.face_detector:
            return None

        input_height, input_width = input.shape[:2]

        # YN face detector fails at extreme definitions
        # this rescales to a size that can properly detect faces
        # still retaining plenty of detail
        if input.shape[0] > max_height:
            scale_factor = max_height / input.shape[0]
            new_width = int(scale_factor * input.shape[1])
            input = cv2.resize(input, (new_width, max_height))
        else:
            scale_factor = 1

        self.face_detector.setInputSize((input.shape[1], input.shape[0]))
        faces = self.face_detector.detect(input)

        if faces is None or faces[1] is None:
            return None  # type: ignore[unreachable]

        face = None

        for _, potential_face in enumerate(faces[1]):
            if potential_face[-1] < threshold:
                continue

            # faces cut off by the edge of the image have negative coordinates
            left, top, width, height = (
                float(v) / scale_factor for v in potential_face[0:4]
            )
            bbox = (
                int(max(left, 0)),
                int(max(top, 0)),
                int(min(left + width, input_width)),
                int(min(top + height, input_height)),
            )

            if face is None or area(bbox) > area(face.box):  # type: ignore[unreachable]
                landmarks = potential_face[4:14].reshape(5, 2) / scale_factor
                face = DetectedFace(bbox, landmarks)

        return face

    def __update_metrics(self, duration: float) -> None:
        self.faces_per_second.update()
        self.inference_speed.update(duration)

    def process_frame(self, obj_data: dict[str, Any], frame: np.ndarray) -> None:
        """Look for faces in image."""
        self.metrics.face_rec_fps.value = self.faces_per_second.eps()
        camera = obj_data["camera"]

        if not self.config.cameras[camera].face_recognition.enabled:
            logger.debug(f"Face recognition disabled for camera {camera}, skipping")
            return

        start = datetime.datetime.now().timestamp()
        id = obj_data["id"]

        # don't run for non person objects
        if obj_data.get("label") != "person":
            logger.debug("Not processing face for a non person object.")
            return

        # don't overwrite sub label for objects that have a sub label
        # that is not a face
        if obj_data.get("sub_label") and id not in self.person_looks:
            logger.debug(
                f"Not processing face due to existing sub label: {obj_data.get('sub_label')}."
            )
            return

        # check if we have hit limits
        if (
            id in self.person_looks
            and self.person_looks[id].count >= MAX_FACES_ATTEMPTS_AFTER_REC
        ):
            # if we are at max attempts after rec and we have a rec
            if obj_data.get("sub_label"):
                logger.debug(
                    "Not processing due to hitting max attempts after true recognition."
                )
                return

            # if we don't have a rec and are at max attempts
            if self.person_looks[id].count >= MAX_FACE_ATTEMPTS:
                logger.debug("Not processing due to hitting max rec attempts.")
                return

        # finding a face is wasted work until there is someone to compare it with
        if not self.recognizer.is_ready():
            logger.debug("Not processing face because no trained faces are loaded.")
            return

        face: dict[str, Any] | None = None
        landmarks: np.ndarray | None = None

        if self.requires_face_detection:
            logger.debug("Running manual face detection.")
            person_box = obj_data.get("box")

            if not person_box:
                logger.debug(f"No person box available for {id}")
                return

            # YuNet (cv2.FaceDetectorYN) is trained on BGR
            image, _ = yuv_box_2_bgr(frame, person_box)

            if image.size == 0:
                logger.debug(f"Empty person crop for {id}")
                return

            detected = self.__detect_face(
                image,
                self.face_config.detection_threshold,
                MAX_PERSON_DETECTION_HEIGHT,
            )

            if not detected:
                logger.debug("Detected no faces for person object.")
                return

            face_box, landmarks = detected

            # check that face is correct size
            if area(face_box) < self.config.cameras[camera].face_recognition.min_area:
                logger.debug(
                    f"Detected face that is smaller than the min_area {area(face_box)} < {self.config.cameras[camera].face_recognition.min_area}"
                )
                return

        else:
            # don't run for object without attributes
            if not obj_data.get("current_attributes"):
                logger.debug("No attributes to parse.")
                return

            attributes: list[dict[str, Any]] = obj_data.get("current_attributes", [])
            for attr in attributes:
                if attr.get("label") != "face":
                    continue

                if face is None or attr.get("score", 0.0) > face.get("score", 0.0):
                    face = attr

            # no faces detected in this frame
            if not face:
                logger.debug(f"No face attributes found for {id}")
                return

            face_box = face["box"]

            # check that face is valid
            if (
                not face_box
                or area(face_box)
                < self.config.cameras[camera].face_recognition.min_area
            ):
                logger.debug(f"Invalid face box {face}")
                return

            frame_shape = (frame.shape[0] * 2 // 3, frame.shape[1])
            image, (left, top) = yuv_box_2_bgr(frame, expand_box(face_box, frame_shape))
            face_box = (
                max(0, face_box[0] - left),
                max(0, face_box[1] - top),
                face_box[2] - left,
                face_box[3] - top,
            )

        face_frame = image[face_box[1] : face_box[3], face_box[0] : face_box[2]]

        if face_frame.size == 0:
            logger.debug(f"Empty face crop for {id}")
            return

        embedding = self.recognizer.embed_face(image, landmarks)

        if embedding is None:
            logger.debug(f"The face of {id} is not clear enough to recognize")
            self.__update_metrics(datetime.datetime.now().timestamp() - start)
            return

        sub_label, score = self.recognizer.match(embedding)

        if score <= self.face_config.unknown_score:
            sub_label = "unknown"

        logger.debug(
            f"Detected best face for person as: {sub_label} with probability {score}"
        )

        left, top, right, bottom = expand_box(face_box, image.shape)
        self.write_face_attempt(
            image[top:bottom, left:right],
            id,
            datetime.datetime.now().timestamp(),
            sub_label,
            score,
        )

        if id not in self.person_looks:
            self.person_looks[id] = FaceLooks(np.zeros_like(embedding))
            self.camera_current_people.setdefault(camera, []).append(id)

        # The models give a clear face a longer embedding, so it also counts for more
        looks = self.person_looks[id]
        looks.embedding = looks.embedding + embedding * self.recognizer.blur_weight(
            face_frame
        )
        looks.count += 1
        person_name, person_score = self.recognize_person(looks)

        self.requestor.send_data(
            "tracked_object_update",
            json.dumps(
                {
                    "type": TrackedObjectUpdateTypesEnum.face,
                    "name": person_name,
                    "score": person_score,
                    "id": id,
                    "camera": camera,
                    "timestamp": start,
                }
            ),
        )

        if person_name and person_score >= self.face_config.recognition_threshold:
            self.sub_label_publisher.publish(
                (id, person_name, person_score),
                EventMetadataTypeEnum.sub_label.value,
            )

        self.__update_metrics(datetime.datetime.now().timestamp() - start)

    def handle_request(
        self, topic: str, request_data: dict[str, Any]
    ) -> dict[str, Any] | None:
        if topic == EmbeddingsRequestEnum.clear_face_classifier.value:
            self.recognizer.clear()
            return {"success": True, "message": "Face classifier cleared."}
        elif topic == EmbeddingsRequestEnum.recognize_face.value:
            img = cv2.imdecode(
                np.frombuffer(base64.b64decode(request_data["image"]), dtype=np.uint8),
                cv2.IMREAD_COLOR,
            )

            # detect faces with lower confidence since we expect the face
            # to be visible in uploaded images
            detected = self.__detect_face(img, 0.5)

            if not detected:
                return {"message": "No face was detected.", "success": False}

            if not self.recognizer.is_ready():
                return {"success": False, "message": "No face was recognized."}

            embedding = self.recognizer.embed_face(img, detected.landmarks)

            if embedding is None:
                return {"success": False, "message": "No face was recognized."}

            sub_label, score = self.recognizer.match(embedding)

            if score <= self.face_config.unknown_score:
                sub_label = "unknown"

            return {"success": True, "score": score, "face_name": sub_label}
        elif topic == EmbeddingsRequestEnum.register_face.value:
            label = request_data["face_name"]

            if request_data.get("cropped"):
                thumbnail = request_data["image"]
            else:
                img = cv2.imdecode(
                    np.frombuffer(
                        base64.b64decode(request_data["image"]), dtype=np.uint8
                    ),
                    cv2.IMREAD_COLOR,
                )

                # detect faces with lower confidence since we expect the face
                # to be visible in uploaded images
                detected = self.__detect_face(img, 0.5)

                if not detected:
                    return {
                        "message": "No face was detected.",
                        "success": False,
                    }

                left, top, right, bottom = expand_box(detected.box, img.shape)
                face = img[top:bottom, left:right]
                _, thumbnail = cv2.imencode(
                    ".webp", face, [int(cv2.IMWRITE_WEBP_QUALITY), 100]
                )

            # write face to library
            sanitized_label = sanitize_path_component(label)
            folder = safe_join(FACE_DIR, label)

            if sanitized_label is None or folder is None:
                return {
                    "message": f"Invalid face name: {label}",
                    "success": False,
                }

            file = os.path.join(
                folder, f"{sanitized_label}_{datetime.datetime.now().timestamp()}.webp"
            )
            os.makedirs(folder, exist_ok=True)

            # save face image
            with open(file, "wb") as output:
                output.write(thumbnail.tobytes())

            self.recognizer.clear()
            return {
                "message": "Successfully registered face.",
                "success": True,
            }
        elif topic == EmbeddingsRequestEnum.reprocess_face.value:
            current_file: str = request_data["image_file"]
            (id_time, id_rand, timestamp, _, _) = current_file.split("-")
            img = None
            id = f"{id_time}-{id_rand}"

            if current_file:
                img = cv2.imread(current_file)

            if img is None:
                return {  # type: ignore[unreachable]
                    "message": "Invalid image file.",
                    "success": False,
                }

            if not self.recognizer.is_ready():
                return {
                    "message": "Model is still training, please try again in a few moments.",
                    "success": False,
                }

            embedding = self.recognizer.embed_face(img)

            if embedding is None:
                return {"message": "No face was detected.", "success": False}

            sub_label, score = self.recognizer.match(embedding)

            if score <= self.face_config.unknown_score:
                sub_label = "unknown"

            if "-" in sub_label:
                sub_label = sub_label.replace("-", "_")

            if self.config.face_recognition.save_attempts:
                # write face to library
                folder = os.path.join(FACE_DIR, "train")
                os.makedirs(folder, exist_ok=True)
                new_file = os.path.join(
                    folder, f"{id}-{timestamp}-{sub_label}-{score}.webp"
                )
                shutil.move(current_file, new_file)

            return {
                "message": f"Successfully reprocessed face. Result: {sub_label} (score: {score:.2f})",
                "success": True,
                "face_name": sub_label,
                "score": score,
            }

        return None

    def expire_object(self, object_id: str, camera: str) -> None:
        if object_id in self.person_looks:
            self.person_looks.pop(object_id)

            if object_id in self.camera_current_people.get(camera, []):
                self.camera_current_people[camera].remove(object_id)

    def recognize_person(self, looks: FaceLooks) -> tuple[str | None, float]:
        """Compare all looks at a person together with the trained people.

        Args:
            looks: The looks at this person so far

        Returns:
            The name and the confidence in it, or None and 0.0 while there are fewer
            looks than min_faces or nobody is similar
        """
        if looks.count < self.face_config.min_faces:
            return None, 0.0

        name, score = self.recognizer.match(looks.embedding)

        if score <= self.face_config.unknown_score:
            return None, 0.0

        return name, score

    def write_face_attempt(
        self,
        frame: np.ndarray,
        event_id: str,
        timestamp: float,
        sub_label: str,
        score: float,
    ) -> None:
        if self.config.face_recognition.save_attempts:
            # write face to library
            folder = os.path.join(FACE_DIR, "train")

            if "-" in sub_label:
                sub_label = sub_label.replace("-", "_")

            file = os.path.join(
                folder, f"{event_id}-{timestamp}-{sub_label}-{score}.webp"
            )
            os.makedirs(folder, exist_ok=True)
            cv2.imwrite(file, frame)

            files = sorted(
                filter(lambda f: f.endswith(".webp"), os.listdir(folder)),
                key=lambda f: os.path.getctime(os.path.join(folder, f)),
                reverse=True,
            )

            # delete oldest face image if maximum is reached
            if len(files) > self.config.face_recognition.save_attempts:
                Path(os.path.join(folder, files[-1])).unlink(missing_ok=True)
