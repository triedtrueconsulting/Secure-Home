import logging
import os
import queue
import threading
from abc import ABC, abstractmethod

import cv2
import numpy as np
from scipy import stats

from frigate.config import FrigateConfig
from frigate.const import FACE_DIR, MODEL_CACHE_DIR
from frigate.embeddings.onnx.face_embedding import (
    FACE_INPUT_SIZE,
    ArcfaceEmbedding,
    SFaceEmbedding,
)

logger = logging.getLogger(__name__)

# Where the models expect the eyes, nose and mouth corners in their input, in the
# order in which the face detector reports them
ALIGNED_LANDMARKS = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float64,
)
# A library image is known to show a face, so a doubtful one is good enough
LIBRARY_DETECTION_THRESHOLD = 0.2
LIBRARY_DETECTION_SIZE = 160


def align_face(image: np.ndarray, landmarks: np.ndarray) -> np.ndarray:
    """Turn, scale and move a face to where the models expect it.

    Args:
        image: Image that contains the face
        landmarks: The five landmarks (x, y) of the face in this image

    Returns:
        The aligned face, FACE_INPUT_SIZE pixels wide and high
    """
    # least squares fit of a rotation, one scale and a shift
    x, y = landmarks.astype(np.float64).T
    ones, zeros = np.ones(5), np.zeros(5)
    equations = np.vstack(
        [np.stack([x, -y, ones, zeros], 1), np.stack([y, x, zeros, ones], 1)]
    )
    a, b, shift_x, shift_y = np.linalg.lstsq(
        equations, ALIGNED_LANDMARKS.T.reshape(-1), rcond=None
    )[0]
    matrix = np.array([[a, -b, shift_x], [b, a, shift_y]])
    return cv2.warpAffine(image, matrix, (FACE_INPUT_SIZE, FACE_INPUT_SIZE))


class FaceRecognizer(ABC):
    """Face recognition runner."""

    # Cosine similarity that gives a confidence of 0.5. It makes the default
    # recognition_threshold of 0.9 name a stranger on about 1 in 500 visits.
    median_similarity: float

    def __init__(self, config: FrigateConfig) -> None:
        self.config = config
        self.landmark_detector: cv2.FaceDetectorYN | None = None
        # the library is read in another thread than the one that sees new faces
        self.landmark_lock = threading.Lock()
        self.mean_embs: dict[str, np.ndarray] = {}
        self.embedding_cache: dict[str, tuple[int, np.ndarray | None]] = {}
        self.model_builder_queue: queue.Queue | None = None
        self.rebuild_required = False
        self.init_landmark_detector()

    @abstractmethod
    def run_model(self, aligned_face: np.ndarray) -> np.ndarray:
        """Return the embedding of an aligned face."""

    def embed_face(
        self, face_image: np.ndarray, landmarks: np.ndarray | None = None
    ) -> np.ndarray | None:
        """Align a face and return its embedding.

        Args:
            face_image: Image that contains the face
            landmarks: The five landmarks of the face in this image. Without them,
                the image has to be a close-up, in which they are looked for.

        Returns:
            The embedding, or None if the landmarks could not be found
        """
        if landmarks is None:
            landmarks = self.find_landmarks(face_image)

        if landmarks is None:
            return None

        return self.run_model(align_face(face_image, landmarks))

    def clear(self) -> None:
        """Clear the built model so the next build reads the current library."""
        self.mean_embs = {}

        # a build that is still running has already read the old library
        if self.model_builder_queue is not None:
            self.rebuild_required = True

    def is_ready(self) -> bool:
        """Return if there are trained faces, starting a build when there are none."""
        if not self.landmark_detector or not self.mean_embs:
            self.build()

        return bool(self.mean_embs)

    def load_library_embeddings(self) -> dict[str, list[np.ndarray]]:
        """Embed every image in the face library, reusing unchanged images."""
        embeddings: dict[str, list[np.ndarray]] = {}
        cache: dict[str, tuple[int, np.ndarray | None]] = {}

        for name in os.listdir(FACE_DIR):
            face_folder = os.path.join(FACE_DIR, name)

            if name == "train" or not os.path.isdir(face_folder):
                continue

            embeddings[name] = []

            for image in os.listdir(face_folder):
                path = os.path.join(face_folder, image)

                try:
                    modified = os.stat(path).st_mtime_ns
                except FileNotFoundError:
                    # removed from the library while it was being read
                    continue

                cached = self.embedding_cache.get(path)

                if cached is None or cached[0] != modified:
                    img = cv2.imread(path)

                    if img is None:
                        continue  # type: ignore[unreachable]

                    cached = (modified, self.embed_face(img))

                    if cached[1] is None:
                        logger.warning(
                            "No clear face in %s, so it is not used to recognize %s",
                            image,
                            name,
                        )

                cache[path] = cached

                if cached[1] is not None:
                    embeddings[name].append(cached[1])

        # replacing the cache drops images that are no longer in the library
        self.embedding_cache = cache
        return embeddings

    def run_build_task(self) -> None:
        """Read the face library in a background thread."""
        builder_queue: queue.Queue = queue.Queue()
        self.model_builder_queue = builder_queue
        self.rebuild_required = False

        def build_model() -> None:
            face_embeddings_map: dict[str, list[np.ndarray]] = {}

            try:
                face_embeddings_map = self.load_library_embeddings()
            except Exception:
                logger.exception("Failed to build face recognition model")

            # always report back, otherwise no later build could ever start
            builder_queue.put(face_embeddings_map)

        threading.Thread(target=build_model, daemon=True).start()

    def build(self) -> None:
        """Build face recognition model."""
        if not self.landmark_detector:
            self.init_landmark_detector()
            return

        if self.model_builder_queue is None:
            self.run_build_task()
            return

        try:
            face_embeddings_map = self.model_builder_queue.get(timeout=0.1)
        except queue.Empty:
            return

        self.model_builder_queue = None

        if self.rebuild_required:
            self.run_build_task()
            return

        self.mean_embs = {
            name: build_class_mean(embs)
            for name, embs in face_embeddings_map.items()
            if embs
        }
        logger.debug("Finished building face recognition model")

    def match(self, embedding: np.ndarray) -> tuple[str, float]:
        """Return the most similar trained person, and the confidence in it."""
        label = ""
        best_similarity = -1.0

        for name, mean_emb in self.mean_embs.items():
            magnitudes = np.linalg.norm(embedding) * np.linalg.norm(mean_emb)
            similarity = float(np.dot(embedding, mean_emb) / magnitudes)

            if similarity > best_similarity:
                best_similarity = similarity
                label = name

        confidence = similarity_to_confidence(best_similarity, self.median_similarity)
        return label, round(confidence, 2)

    def init_landmark_detector(self) -> None:
        model = os.path.join(MODEL_CACHE_DIR, "facedet/facedet.onnx")

        if os.path.exists(model):
            self.landmark_detector = cv2.FaceDetectorYN.create(
                model,
                config="",
                input_size=(LIBRARY_DETECTION_SIZE, LIBRARY_DETECTION_SIZE),
                score_threshold=LIBRARY_DETECTION_THRESHOLD,
                nms_threshold=0.3,
            )

    def find_landmarks(self, face_image: np.ndarray) -> np.ndarray | None:
        """Find the eyes, nose and mouth corners in a close-up of a face."""
        if self.landmark_detector is None:
            raise ValueError("Landmark detector not initialized")

        # The detector misses faces that fill the whole image, so add a border
        height, width = face_image.shape[:2]
        border = max(height, width) // 2
        scale = LIBRARY_DETECTION_SIZE / (max(height, width) + 2 * border)
        bordered = cv2.copyMakeBorder(
            face_image, border, border, border, border, cv2.BORDER_CONSTANT
        )
        bordered = cv2.resize(bordered, None, fx=scale, fy=scale)

        with self.landmark_lock:
            self.landmark_detector.setInputSize((bordered.shape[1], bordered.shape[0]))
            faces = self.landmark_detector.detect(bordered)[1]

        if faces is None:
            return None  # type: ignore[unreachable]

        face = max(faces, key=lambda face: face[-1])
        return np.asarray(face[4:14].reshape(5, 2) / scale - border)

    def blur_weight(self, face_image: np.ndarray) -> float:
        """Return how much a look at a face counts, which is less when it is blurry."""
        if not self.config.face_recognition.blur_confidence_filter:
            return 1.0

        variance = cv2.Laplacian(face_image, cv2.CV_64F).var()
        logger.debug(f"face detected with blurriness {variance}")

        if variance < 160:  # image is blurry
            return 0.5
        elif variance < 250:  # image is slightly blurry
            return 0.8
        else:
            return 1.0


def build_class_mean(
    embs: list[np.ndarray],
    trim: float = 0.15,
    outlier_threshold: float = 0.30,
    min_keep_frac: float = 0.7,
    max_iters: int = 3,
) -> np.ndarray:
    """Build a class-mean embedding with two-layer outlier protection.

    Layer 1 (iterative, vector-wise): drop whole embeddings whose cosine
    similarity to the current class mean is below ``outlier_threshold``.
    Catches mislabeled or corrupted training samples (wrong face in the
    folder, full-frame screenshots, extreme crops) that per-dimension
    trimming cannot detect.

    Layer 2 (per-dimension): ``scipy.stats.trim_mean`` on the retained set
    to smooth per-component noise (lighting, expression, alignment jitter).

    Collections with fewer than 5 images bypass outlier rejection — too few
    samples to establish a reliable class center.
    """
    arr = np.stack(embs, axis=0)

    if len(arr) < 5:
        return np.asarray(stats.trim_mean(arr, trim, axis=0))

    keep = np.ones(len(arr), dtype=bool)
    floor = max(5, int(np.ceil(min_keep_frac * len(arr))))

    for _ in range(max_iters):
        mean = stats.trim_mean(arr[keep], trim, axis=0)
        m_norm = mean / (np.linalg.norm(mean) + 1e-9)
        e_norms = arr / (np.linalg.norm(arr, axis=1, keepdims=True) + 1e-9)
        cos = e_norms @ m_norm
        new_keep = cos >= outlier_threshold

        if new_keep.sum() < floor:
            top = np.argsort(-cos)[:floor]
            new_keep = np.zeros(len(arr), dtype=bool)
            new_keep[top] = True

        if np.array_equal(new_keep, keep):
            break
        keep = new_keep

    dropped = int((~keep).sum())

    if dropped:
        logger.debug(
            f"Vector-wise outlier filter dropped {dropped}/{len(arr)} embeddings"
        )

    return np.asarray(stats.trim_mean(arr[keep], trim, axis=0))


def similarity_to_confidence(
    cosine_similarity: float,
    median: float = 0.3,
    range_width: float = 0.6,
    slope_factor: float = 12,
) -> float:
    """
    Default sigmoid function to map cosine similarity to confidence.

    Args:
        cosine_similarity (float): The input cosine similarity.
        median (float): Assumed median of cosine similarity distribution.
        range_width (float): Assumed range of cosine similarity distribution (90th percentile - 10th percentile).
        slope_factor (float): Adjusts the steepness of the curve.

    Returns:
        float: The confidence score.
    """

    # Calculate slope and bias
    slope = slope_factor / range_width
    bias = median

    # Calculate confidence
    confidence: float = 1 / (1 + np.exp(-slope * (cosine_similarity - bias)))
    return confidence


class SFaceRecognizer(FaceRecognizer):
    """Small model, for any processor."""

    median_similarity = 0.34

    def __init__(self, config: FrigateConfig):
        super().__init__(config)
        self.face_embedder = SFaceEmbedding()

    def run_model(self, aligned_face: np.ndarray) -> np.ndarray:
        return np.asarray(self.face_embedder([aligned_face])[0].squeeze())  # type: ignore[arg-type]


class ArcFaceRecognizer(FaceRecognizer):
    """Large model, which recognizes small, dark and blurry faces far better."""

    median_similarity = 0.18

    def __init__(self, config: FrigateConfig):
        super().__init__(config)
        self.face_embedder = ArcfaceEmbedding(config.face_recognition)

    def run_model(self, aligned_face: np.ndarray) -> np.ndarray:
        return np.asarray(self.face_embedder([aligned_face])[0].squeeze())  # type: ignore[arg-type]
