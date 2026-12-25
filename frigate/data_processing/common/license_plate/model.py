from frigate.comms.inter_process import InterProcessRequestor
from frigate.config.classification import PlateReaderEnum
from frigate.embeddings.onnx.lpr_embedding import (
    PLATE_READERS,
    LicensePlateDetector,
    LicensePlateReader,
    PaddleOCRClassification,
    PaddleOCRDetection,
    PaddleOCRRecognition,
)

from ...types import DataProcessorModelRunner


class LicensePlateModelRunner(DataProcessorModelRunner):
    # Only loaded for the text reader
    detection_model: PaddleOCRDetection
    classification_model: PaddleOCRClassification
    recognition_model: PaddleOCRRecognition

    def __init__(
        self,
        requestor: InterProcessRequestor,
        device: str = "CPU",
        model_size: str = "small",
        reader: PlateReaderEnum = PlateReaderEnum.text,
    ):
        super().__init__(requestor, device, model_size)
        self.yolov9_detection_model = LicensePlateDetector(
            model_size=model_size, requestor=requestor, device=device
        )
        self.yolov9_detection_model._load_model_and_utils()

        self.plate_readers: list[LicensePlateReader] = []

        if reader == PlateReaderEnum.plate:
            self.plate_readers = [
                LicensePlateReader(model_file, requestor)
                for model_file in PLATE_READERS
            ]
            for plate_reader in self.plate_readers:
                plate_reader._load_model_and_utils()
            return

        self.detection_model = PaddleOCRDetection(
            model_size=model_size, requestor=requestor, device=device
        )
        self.classification_model = PaddleOCRClassification(
            model_size=model_size, requestor=requestor, device=device
        )
        self.recognition_model = PaddleOCRRecognition(
            model_size=model_size, requestor=requestor, device=device
        )

        # Load all models once
        self.detection_model._load_model_and_utils()
        self.classification_model._load_model_and_utils()
        self.recognition_model._load_model_and_utils()
