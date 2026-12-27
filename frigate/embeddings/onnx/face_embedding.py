"""Face embeddings."""

import logging
import os

import numpy as np

from frigate.const import MODEL_CACHE_DIR
from frigate.detectors.detection_runners import get_optimized_runner
from frigate.embeddings.types import EnrichmentModelTypeEnum
from frigate.util.downloader import ModelDownloader

from ...config import FaceRecognitionConfig
from .base_embedding import BaseEmbedding

logger = logging.getLogger(__name__)

# Both models take an aligned face of this width and height
FACE_INPUT_SIZE = 112

# Pinned, so that an update of the model can't change how sure the matches are
SFACE_URL = "https://media.githubusercontent.com/media/opencv/opencv_zoo/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_recognition_sface/face_recognition_sface_2021dec.onnx"


class SFaceEmbedding(BaseEmbedding):
    def __init__(self):
        super().__init__(
            model_name="facedet",
            model_file="sface.onnx",
            download_urls={"sface.onnx": SFACE_URL},
        )
        self.download_path = os.path.join(MODEL_CACHE_DIR, self.model_name)
        self.runner = None
        files_names = list(self.download_urls.keys())

        if not all(
            os.path.exists(os.path.join(self.download_path, n)) for n in files_names
        ):
            logger.debug(f"starting model download for {self.model_name}")
            self.downloader = ModelDownloader(
                model_name=self.model_name,
                download_path=self.download_path,
                file_names=files_names,
                download_func=self._download_model,
            )
            self.downloader.ensure_model_files()
        else:
            self.downloader = None
            self._load_model_and_utils()
            logger.debug(f"models are already downloaded for {self.model_name}")

    def _load_model_and_utils(self):
        if self.runner is None:
            if self.downloader:
                self.downloader.wait_for_download()

            # takes milliseconds, so moving it to another device gains nothing
            self.runner = get_optimized_runner(
                os.path.join(self.download_path, self.model_file),
                "CPU",
                model_type=EnrichmentModelTypeEnum.sface.value,
            )

    def _preprocess_inputs(self, raw_inputs):
        frame = self._bgr_to_rgb(raw_inputs[0]).astype(np.float32)
        return [{"data": np.transpose(frame, (2, 0, 1))[np.newaxis]}]


class ArcfaceEmbedding(BaseEmbedding):
    def __init__(self, config: FaceRecognitionConfig):
        GITHUB_ENDPOINT = os.environ.get("GITHUB_ENDPOINT", "https://github.com")
        super().__init__(
            model_name="facedet",
            model_file="arcface.onnx",
            download_urls={
                "arcface.onnx": f"{GITHUB_ENDPOINT}/NickM-27/facenet-onnx/releases/download/v1.0/arcface.onnx",
            },
        )
        self.config = config
        self.download_path = os.path.join(MODEL_CACHE_DIR, self.model_name)
        self.tokenizer = None
        self.feature_extractor = None
        self.runner = None
        files_names = list(self.download_urls.keys())

        if not all(
            os.path.exists(os.path.join(self.download_path, n)) for n in files_names
        ):
            logger.debug(f"starting model download for {self.model_name}")
            self.downloader = ModelDownloader(
                model_name=self.model_name,
                download_path=self.download_path,
                file_names=files_names,
                download_func=self._download_model,
            )
            self.downloader.ensure_model_files()
        else:
            self.downloader = None
            self._load_model_and_utils()
            logger.debug(f"models are already downloaded for {self.model_name}")

    def _load_model_and_utils(self):
        if self.runner is None:
            if self.downloader:
                self.downloader.wait_for_download()

            self.runner = get_optimized_runner(
                os.path.join(self.download_path, self.model_file),
                device=self.config.device or "GPU",
                model_type=EnrichmentModelTypeEnum.arcface.value,
            )

    def _preprocess_inputs(self, raw_inputs):
        frame = self._bgr_to_rgb(raw_inputs[0]).astype(np.float32) / 127.5 - 1.0
        return [{"data": np.transpose(frame, (2, 0, 1))[np.newaxis]}]
